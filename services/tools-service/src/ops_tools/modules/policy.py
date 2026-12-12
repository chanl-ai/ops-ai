"""The team's publish-review mode for tool modules: the tenant's `publishReview` policy, read live from
platform-service on each decision, so a team admin's change applies at once. Read with this service's
token for the tenant (`settings:view`), never cached and never taken from a caller's token. A policy that cannot be
read counts as "always", so a failed read never lets a version go live unreviewed."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, cast

from ops_access import BY_KEY, Access, EffectiveAnswer, effective_answer, publish_mode, requester_may_decide, team_on
from ops_identity import ActingForPerson, Principal, ServiceCallError, ServiceClient, ServiceUnreachable, principal_of
from ops_service_kit.errors import Forbidden
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_object

from ..store.modules import Module, ModuleColumns, Operation

# The area a per-team requesterMayDecide names for a tool access request or write approval: every decision here is a
# review, as `can()` asks it (`BY_AREA_TAKES`).
REVIEWS = "reviews"

Mode = Literal["always", "major", "never"]
MODES: tuple[Mode, ...] = ("always", "major", "never")
# The identity headers a caller sent; agents-service resolves them exactly as tools-service did.
FORWARDED = ("authorization", "x-api-key", "x-dev-user")


@dataclass(frozen=True)
class ToolsMode:
    mode: Mode
    # Set when the policy could not be read and the mode fell back to "always".
    unreadable: bool = False


class PublishPolicy:
    def __init__(self, platform: ServiceClient) -> None:
        """`platform` calls platform-service as this service with `settings:view`, naming the tenant on each call."""
        self.platform = platform

    async def mode(self, tenant_id: str, team_id: str) -> ToolsMode:
        try:
            data = await self.platform.get("/v1/policies/publishReview", tenant=tenant_id)
            modes: Json = dict(data.get("value") or {})
            mode = publish_mode(modes, team_id, "tools")
            if mode not in MODES:
                raise ValueError(mode)
            return ToolsMode(mode)
        except (ServiceCallError, ServiceUnreachable, KeyError, TypeError, ValueError, AttributeError):
            return ToolsMode("always", unreadable=True)


# Where `levels` keeps the Security team's floor (approvalsFloor) in the team level; no appChanges field has this name.
FLOOR = "_approvalsFloor"
# appChanges switches whose off value lets a write run that would otherwise wait.
LOOSENING = frozenset({"makersAsk", "testRunsAsk"})


class WriteApprovals:
    def __init__(self, platform: ServiceClient | None = None) -> None:
        """The team's approval settings for agent changes (`appChanges`, `appChangesByApp`), read live from
        platform-service on each call with this service's `settings:view` token for the tenant, as PublishPolicy
        reads publishReview. Without `platform` the settings cannot be read, which is answered as a failed read."""
        self.platform = platform

    async def levels(self, tenant_id: str, team_id: str | None) -> tuple[Any, Json]:
        """(team level, per-app levels) for `team_id`. The team level is None when the policy cannot be read: the
        gateway then refuses the write (approval_rules_unavailable) and `effective_answer` shows it as waiting."""
        if self.platform is None:
            return None, {}
        try:
            team = await self.platform.get("/v1/policies/appChanges", tenant=tenant_id)
            by_app = await self.platform.get("/v1/policies/appChangesByApp", tenant=tenant_id)
            held = dict(team.get("value") or {})
            # `*` is the workspace's own value (a new workspace's makersAsk off); a team's saved part wins over it.
            workspace = dict(held.get("*") or {})
            if team_id:
                of_team = {**workspace, **dict(held.get(team_id) or {})}
            else:
                # A caller naming no team waits where the workspace asks, and keeps every wait it had: the switches
                # that only let writes through (makers' asks off, test runs not asking) are not taken from `*`.
                of_team = {k: v for k, v in workspace.items() if not (k in LOOSENING and v is False)}
            apps = dict(by_app.get("value") or {}).get(team_id) if team_id else None
        except (ServiceCallError, ServiceUnreachable, KeyError, TypeError, ValueError, AttributeError):
            return None, {}
        # The Security team's floor rides in the team level under FLOOR, only when it locks something, so `answer`
        # hands it to `effective_answer`. A floor that cannot be read counts as the strictest one: every write waits
        # for a reviewer rather than running past a lock it could not see.
        try:
            floor = json_object((await self.platform.get("/v1/policies/approvalsFloor", tenant=tenant_id)).get("value"))
        except (ServiceCallError, ServiceUnreachable, KeyError, TypeError, ValueError, AttributeError):
            floor = {"appChanges": "reviewer"}
        return ({**(of_team or {}), FLOOR: floor} if floor else (of_team or {})), dict(apps or {})

    async def answer(
        self,
        tenant_id: str,
        team_id: str | None,
        module: Module | None,
        *,
        access: str,
        setting: str | bool | None,
        reviewer_role: str | None = None,
        approvers: int = 1,
        channel: str = "chat",
        test_account: bool = False,
        levels: tuple[Any, Json] | None = None,
        tool: str | None = None,
        draft: bool = False,
    ) -> EffectiveAnswer:
        """The one answer to "does this call wait, and who answers": the tool's own setting, its app's entry and the
        team's, through `effective_answer`. Everything that shows or enforces a wait calls here.

        `tool` is the tool's name. An admin's answer for that tool, kept in the team's `appChangesByApp` under
        `tool:<name>`, replaces the tool's own setting, so a plugin tool whose manifest asks first (its module row
        cannot be edited) is still changed by a team admin."""
        team, by_app = levels or await self.levels(tenant_id, team_id)
        floor: Any = None
        if isinstance(team, dict) and FLOOR in team:
            team = dict(cast(Json, team))
            floor = team.pop(FLOOR)
        app = next((by_app[i] for i in sorted(app_ids(module) if module else ()) if i in by_app), None)
        # `setting` is the tool's own mode (see `tool_mode`). A bare True or False is a stored requires_approval, which
        # cannot be told from the old default, so it is no override: the app and the team decide.
        mode = setting if isinstance(setting, str) else None
        # A new workspace turns makers' asks off (appChanges makersAsk false): a wait the manifest or seed declared
        # stops being the tool's answer, so the app and team decide; an answer a person set on a tool still holds.
        if isinstance(team, dict) and cast(Json, team).get("makersAsk") is False and maker_asks(module, tool):
            mode = None
        admin: Any = by_app.get(tool_key(tool)) if tool else None
        if isinstance(admin, dict):
            held = cast(Json, admin)
            if held.get("answer") in ("none", "person", "reviewer"):
                mode, reviewer_role = str(held["answer"]), cast(str | None, held.get("reviewerRole")) or reviewer_role
        own: Json = {
            "access": access,
            "approvalMode": mode,
            "reviewerRole": reviewer_role,
            "approvers": approvers,
            "draft": draft,
        }
        return effective_answer(tool=own, app=app, team=team, channel=channel, test_account=test_account, floor=floor)


def maker_asks(module: Module | None, tool: str | None) -> bool:
    """Whether the tool's reviewer answer is its maker's: a plugin's operation (its row has no editor, so the answer is
    the manifest's) or a seeded one that declared the wait (requires_approval true beside it)."""
    if not module or not tool:
        return False
    operations = module["operations"]
    op = next((o for o in operations if o.get("name") == tool), None)
    if op is None or op.get("approval_mode") != "reviewer":
        return False
    return str(module.get("template_id") or "").startswith("plugin:") or op.get("requires_approval") is True


def tool_key(tool: str) -> str:
    """Where a team admin's answer for one tool lives in `appChangesByApp`; no app id starts with `tool:`."""
    return f"tool:{tool}"


def tool_mode(op: Operation) -> str | None:
    """The tool's own answer (none, person or reviewer) from its operation row: its approval_mode only. The older
    requires_approval flag is not read: a stored true cannot be told from the old default, so it follows the tool's
    app, then the team."""
    mode = op.get("approval_mode")
    if mode in ("none", "person", "reviewer"):
        return str(mode)
    return None


def asks_less(before_answer: str | None, after_answer: str | None) -> bool:
    """Whether moving a tool's own answer (none, person, reviewer, or None to follow its app) from `before_answer` to
    `after_answer` lets any call run with less asking, so Security reviews it. "reviewer" here is a value of the
    approval answer, not a role. Read from the row alone, never a team's answer: the row applies in every team, and a
    team's own entry for the tool would hide a loosening elsewhere. Only asking a reviewer, or leaving "runs without
    asking", is stricter everywhere; following the app and asking the person are each looser than the other, since the
    app may ask a reviewer in one team and nobody in another."""
    return after_answer not in (before_answer, "reviewer") and before_answer != "none"


def stricter_answer(kept: str | None, new: str | None) -> str | None:
    """The answer calls keep while a loosening waits for Security and a tightening arrives: the new one unless moving
    to it from the kept one asks less, so the published answer never loosens before a review."""
    return kept if asks_less(kept, new) else new


def approves_own_writes(access: Access, p: Principal) -> bool:
    """Whether the caller is their own approver: a person holding reviews.decide in the team they
    act in, as one who decides the team's reviews, while the requesterMayDecide policy lets an asker decide (off, the
    four-eyes rule, someone else decides). A service or an API key never is."""
    return p.kind == "person" and access.may(p, "reviews", "decide", requested_by=(p.email,))


def asker_refusal(
    access: Access, asker: ActingForPerson, tenant_id: str, approvers: list[str], *, may_decide: bool
) -> Forbidden | None:
    """The refusal `can` gives when an approval names the person the call acts for and requesterMayDecide, read at the
    call (`may_decide`), does not let an asker decide; None when someone else approved or the policy allows it. Only
    the separation-of-duties part counts here: the approver's role was checked when the approval was given. The asker
    holds the roles their acting-for token carries, so an Admin of the team passes as `can` lets them."""
    return own_request_refusal(
        access,
        tenant_id,
        asker.email,
        approvers,
        may_decide=may_decide,
        team_id=asker.team_id,
        what="this write",
        person=principal_of(asker, tenant_id),
    )


def own_request_refusal(
    access: Access,
    tenant_id: str,
    asker: str,
    deciders: Iterable[str | None],
    *,
    may_decide: bool,
    sub: str | None = None,
    name: str = "",
    team_id: str | None = None,
    what: str = "this",
    person: Principal | None = None,
) -> Forbidden | None:
    """`can(requested_by=)`'s own_request refusal when one of `deciders` is `asker` (an email) and requesterMayDecide,
    read live by the caller (`may_decide`), does not let an asker decide; None otherwise. The decider's role is checked
    where the decision is made, so any other refusal `can` gives here does not count. `person` is the asker with the
    roles a token says they hold (an Admin of the team decides their own request); without it they hold none."""
    if not asker or asker.casefold() not in {str(d).casefold() for d in deciders if d}:
        return None
    held = person or Principal(
        kind="person",
        sub=sub or asker,
        email=asker,
        name=name or asker,
        tenant_id=tenant_id,
        team_id=team_id,
        team_ids=[team_id] if team_id else [],
        roles={},
        scopes=[],
        auth_method="session",
    )
    person = held.model_copy(update={"policies": {**held.policies, "requesterMayDecide": may_decide}})
    try:
        access.can(person, "reviews", "decide", team=team_id, requested_by=[asker], what=what)
    except Forbidden as refused:
        return refused if refused.code == "own_request" else None
    return None


def app_ids(module: ModuleColumns) -> set[str]:
    """The ids a module's app goes by on the Apps page: its plugin's card, its connection, or the module itself."""
    template = str(module.get("template_id") or "")
    ids = {f"module:{module['id']}"}
    if template.startswith("plugin:"):
        # A plugin's module holds its plugin in the template slot, `plugin:<id>`, the same id as its app card.
        ids.add(template)
    if module.get("connection_id"):
        ids.add(str(module["connection_id"]))
    return ids


class CheckBeforeSend:
    def __init__(self, platform: ServiceClient) -> None:
        """The team's `checkBeforeSend`, read live from platform-service on each write with this service's
        `settings:view` token for the tenant, as WriteApprovals reads toolWritesNeedApproval."""
        self.platform = platform

    async def on(self, tenant_id: str, team_id: str | None) -> bool:
        """Whether `team_id`'s writes are checked before they go out. A policy that cannot be read counts as on, so a
        failed read never lets a write skip its check."""
        try:
            data = await self.platform.get("/v1/policies/checkBeforeSend", tenant=tenant_id)
            return team_on(data.get("value"), team_id)
        except (ServiceCallError, ServiceUnreachable, KeyError, TypeError, ValueError, AttributeError):
            return True


# Where platform-service answers how many people the workspace has, and the admin opt-in (a policy, off by default)
# that keeps security steps on for a one-person workspace. A read that fails counts two people, opted in.
PEOPLE_COUNT_PATH = "/v1/workspace/people-count"
OPT_IN_KEY = "securityStepsAlways"


class WorkspacePeople:
    def __init__(self, platform: ServiceClient | None) -> None:
        """Whether a workspace meets security steps (a Security review of a looser tool, a second approver): only once
        a second person joins or an admin opts in, so a lone first user never does (R-ACCESS-4). Read live from
        platform-service with this service's `settings:view` token for the tenant. Without `platform`, or when either
        read fails, it counts two people: a failed read never drops a review."""
        self.platform = platform

    async def count(self, tenant_id: str) -> int:
        """How many people the workspace has; 2 when it cannot be read. Only a whole number of at least one is a count:
        a workspace has its first person, so a 0, a negative, a fraction or a flag is an answer nobody can trust, and
        reading it as one person would drop the review."""
        if self.platform is None:
            return 2
        try:
            data = await self.platform.get(PEOPLE_COUNT_PATH, tenant=tenant_id)
            count = data["count"]
        except (ServiceCallError, ServiceUnreachable, KeyError, TypeError, ValueError, AttributeError):
            return 2
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            return 2
        return count

    async def opted_in(self, tenant_id: str) -> bool:
        """Whether an admin keeps security steps on with one person; true when it cannot be read."""
        if self.platform is None:
            return True
        try:
            data = await self.platform.get(f"/v1/policies/{OPT_IN_KEY}", tenant=tenant_id)
            return data.get("value") is not False
        except (ServiceCallError, ServiceUnreachable, KeyError, TypeError, ValueError, AttributeError):
            return True

    async def security_steps(self, tenant_id: str) -> bool:
        """Whether a looser change in this workspace waits for Security: two or more people, or an admin opt-in."""
        return await self.count(tenant_id) >= 2 or await self.opted_in(tenant_id)


class RequesterMayDecide:
    def __init__(self, platform: ServiceClient | None, *, dev: Json | None = None) -> None:
        """The tenant's `requesterMayDecide`, read live from platform-service, for decisions this service
        applies on a workflow's behalf (a tool access request), where the deciding person's token is not here.
        With no platform-service (dev sign-in) it is the dev policies (OPS_DEV_POLICIES) at their open default, the
        value a dev caller's own identity carries to every other decision."""
        self.platform = platform
        self.dev = dev or {}

    async def allowed(self, tenant_id: str, team_id: str | None = None) -> bool:
        """Whether whoever asked in `team_id` may also decide, read by `requester_may_decide`, the one reader of the
        value's shape: the team's own part over the workspace's `*`, off while the Security team's floor
        (`approvalsFloor`) locks it. A policy or floor that cannot be read counts as off: a person never decides their
        own request because a read failed."""
        if self.platform is None:
            value = self.dev.get("requesterMayDecide", BY_KEY["requesterMayDecide"].default)
            return requester_may_decide(value, team_id, REVIEWS, self.dev.get("approvalsFloor"))
        try:
            data = await self.platform.get("/v1/policies/requesterMayDecide", tenant=tenant_id)
            floor = await self.platform.get("/v1/policies/approvalsFloor", tenant=tenant_id)
            return requester_may_decide(data.get("value"), team_id, REVIEWS, floor.get("value"))
        except (ServiceCallError, ServiceUnreachable, KeyError, TypeError, ValueError, AttributeError):
            return False
