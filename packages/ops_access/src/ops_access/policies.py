"""The rules an admin may set for a workspace, with each default in one place. Most defaults are open, agents'
changes to apps included (appChanges: no team asks; requesterMayDecide: the asker may decide); the ones that hold
something back are the AI uses (aiSteps, taskAssist, checkBeforeSend). A team changes any of them. Each value is
changed through `can()` on the policy's `changed_by` cell: most in the Security team; the team's approval rules
(`approvals.manage`) in the team, inside the floor the Security team sets (`approvalsFloor`). platform-service stores
the values per tenant and puts them on every token; services read them there with `policy(p, key)`."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, TypedDict, cast

from ops_identity import Principal
from ops_service_kit.http import Json
from ops_service_kit.narrow import json_object


@dataclass(frozen=True)
class Policy:
    key: str
    # The value a workspace has until an admin sets one.
    default: Any
    # One line, shown beside the switch.
    effect: str
    # "bool"; "floor": a number from 0 to 1, or None for no floor; "days": a whole number of days, or None for no limit;
    # "hours": a whole number of hours; "publish_modes": one team's {area: mode}, see PUBLISH_AREAS and PUBLISH_MODES.
    # "names": a list of names (appWritesNeedApproval: app ids). "choice": one of `choices`.
    # "app_changes": one team's {ask, answer, reviewerRole, testAccountsNeverAsk} (appChanges); "app_changes_by_app":
    # one team's {app id: {answer, reviewerRole}} (appChangesByApp). "by_area": one team's switch, true or false for
    # every area, or {area: true or false} (requesterMayDecide). "floor_rules": the Security team's floor under the
    # teams' approval rules (approvalsFloor, see FLOOR_RULES). "record_id": one team's id of a record another service
    # holds, 1 to 80 letters, digits, `_` or `-`.
    kind: str = "bool"
    # The grid cell a change needs; the security team holds it.
    changed_by: tuple[str, str] = ("settings", "manage")
    # A value per team ({team: value}): a change sets the acting team's part only, checked in that team.
    per_team: bool = False
    # Where `changed_by` is held: "security" (the Security team, for a Security cell) or "team" (the acting team, so a
    # team's Admin sets their own team's part).
    held_in: str = "security"
    # Read live from platform-service on each decision (GET /v1/policies/{key}), never carried in a token, so a change
    # applies at once rather than at the next token refresh.
    live: bool = False
    # A short name for the Policies page, so a new policy is drawn there with no console change.
    title: str = ""
    # A "choice" policy's options, in order: (value, title, what it means).
    choices: tuple[tuple[str, str, str], ...] = ()
    # A fact no value of the policy changes, said under it on the Policies page.
    note: str = ""
    # What a switch means for people while it is on, said under it on the Policies page only while On is chosen.
    on_note: str = ""
    # An "hours" policy's largest value, or a "names" policy's longest name; None takes the general limit (a year of
    # hours, 200 characters).
    maximum: int | None = None
    # How many names a "names" policy holds, per team for a per-team one; None takes the general 500.
    most: int | None = None
    # The console page that draws the policy: "policies" (the Policies page), "approvals" (the team's approval rules,
    # on the Approvals page) or "risk" (Settings, AI Risk; listed only while the install's risk_area is on).
    shown_on: str = "policies"
    # What the value decides (DECIDES): whether a step waits for a review or an approval ("waits"), how a person proves
    # who they are ("sign_in"), whether a feature is on ("on_off"), or a number a step may not pass ("limit"). It never
    # decides who may act: that is a cell of the roles matrix. "who" marks the settings that still do, until each moves
    # onto a cell; scripts/check_access_exceptions.py counts them and refuses a new one.
    decides: str = ""

    def __post_init__(self) -> None:
        if self.decides not in DECIDES:
            raise ValueError(f"policy {self.key} declares decides={self.decides!r}; one of {', '.join(DECIDES)}")


DECIDES = ("waits", "sign_in", "on_off", "limit", "who")


KINDS = (
    "bool", "floor", "days", "hours", "publish_modes", "names", "choice", "app_changes", "app_changes_by_app",
    "by_area", "floor_rules", "record_id",
)  # fmt: skip

# The team's approval rules: changed by `approvals.manage` in the team, under the Security team's floor.
APPROVALS = ("approvals", "manage")


# Which publishes wait for a second person's review (moved here), per team and area:
#   always  every publish opens a review, in dev too
#   major   a major change opens a review; a minor one publishes at once (the default)
#   never   a publish goes live at once, unless it is a security change
PUBLISH_AREAS = ("agents", "workflows", "guardrails", "skills", "widgets", "tools")
PUBLISH_MODES = ("always", "major", "never")
DEFAULT_PUBLISH_MODE = "major"


POLICIES: tuple[Policy, ...] = (
    Policy(
        "requesterMayDecide",
        # Retired in 1.2.0: who decides their own request is the Approvals · decide cell (`can`), and nothing reads
        # this value. It stays declared, off, so an older service reads Admin only and an older console's save gets
        # 409 policy_retired; the stored values (false since the reset revision) go in a later release.
        False,
        "Retired: whoever holds Approvals · decide in the roles matrix may approve their own requests.",
        kind="by_area",
        changed_by=APPROVALS,
        per_team=True,
        held_in="team",
        title="Requester may decide",
        shown_on="approvals",
        decides="who",
    ),
    Policy(
        "approvalsFloor",
        # No floor: each team sets its own approval rules.
        {},
        "The least every team's approval rules must ask, which no team can loosen: whoever asked never decides, or "
        "an agent's change to an app always waits for the person or a reviewer.",
        kind="floor_rules",
        title="Approval floor",
        shown_on="approvals",
        decides="who",
    ),
    Policy(
        "extractionFloor",
        # A quality threshold, not an access rule: its default is the engine's floor (ops_extract.checks.DEFAULT_FLOOR),
        # so moving it into settings changes no running workspace.
        0.8,
        "The lowest confidence an Extract from file step may accept; no step can ask for less.",
        kind="floor",
        title="Extraction confidence floor",
        decides="limit",
    ),
    Policy(
        "securityStepsAlways",
        # Off: a workspace with one person meets no security step (a Security review of a tool that asks less), since
        # nobody else could take it; the steps start when a second person joins. Read live by tools-service.
        False,
        "Security steps apply even while one person is in the workspace. Off: they start when a second person joins.",
        live=True,
        title="Security steps with one person",
        decides="waits",
    ),
    Policy(
        "stepUp",
        False,
        "Every approver confirms their sign-in again before deciding. Off: only operations that ask for it.",
        title="Step-up on every approval",
        decides="sign_in",
    ),
    Policy(
        "publishReview",
        # No team set: every area `major`, as before the setting moved here, so the move changes no workspace.
        {},
        "Which of a team's publishes wait for review: always, major changes only (the default), or never.",
        kind="publish_modes",
        changed_by=("reviews", "manage"),
        per_team=True,
        live=True,
        title="Publish reviews",
        decides="waits",
    ),
    Policy(
        "skillPublishStrict",
        # Off: a skill written as text publishes with a write behind a condition the agent decides, shown as a hint.
        {},
        "A skill publishes a tool that changes something only behind a condition checked on a tool's result, never "
        "one the agent decides from the conversation. Off: such a line is a hint and the skill still publishes.",
        changed_by=("reviews", "manage"),
        per_team=True,
        live=True,
        title="Strict skill publishing",
        decides="waits",
    ),
    Policy(
        "evalsRequired",
        # Off: an agent with no saved cases, or none run on the version, publishes; a failed blocking step stops it.
        {},
        "An agent publishes only when its saved cases have run on that version and every blocking step passed. Off: "
        "no cases or no run does not stop a publish, and a failed blocking step still does.",
        changed_by=("reviews", "manage"),
        per_team=True,
        live=True,
        title="Require passing evals to publish",
        decides="waits",
    ),
    Policy(
        "ownerRequired",
        # Off: an agent with no owner, or whose owner left the team, publishes.
        {},
        "Whether an agent needs an owner before it can be published.",
        changed_by=("reviews", "manage"),
        per_team=True,
        live=True,
        title="Require an owner to publish",
        on_note="Agents with no owner are refused at their next publish.",
        decides="waits",
    ),
    Policy(
        "companySignInRequired",
        # Off: a password follows the sign-in providers, as before company sign-in could be required.
        False,
        "People on the workspace's verified company domains sign in only through the company's provider; named "
        "break-glass Security admins keep a password. Off: passwords follow the sign-in providers.",
        title="Company sign-in required",
        decides="sign_in",
    ),
    Policy(
        "chatThreadsOwnerOnly",
        # People's chats stay private by default; off lets the team's admins read them.
        True,
        "Each chat thread is read only by the person who started it. Off: the team's admins read them too.",
        title="Private chat threads",
        decides="who",
    ),
    Policy(
        "memoryRetentionDays",
        None,
        "How long agents keep what they remember about each person. Unset: kept until the person removes it.",
        kind="days",
        # Any team admin sets it, not only the security team.
        changed_by=("chat", "manage"),
        title="Memory retention",
        decides="limit",
    ),
    Policy(
        "reviewSlaHours",
        8,
        "How long a publish review may wait, in wall-clock hours, before it shows as overdue.",
        kind="hours",
        # A team admin sets how fast reviews are expected (reviews.manage), not only the security team.
        changed_by=("reviews", "manage"),
        title="Review deadline",
        decides="limit",
    ),
    Policy(
        "appChanges",
        # No team set: nobody is asked before an agent changes an app. A team turns it on and picks who answers.
        {},
        "Ask before an agent changes anything in an app. Off: agents change apps without asking. On: the person in "
        "the chat confirms, or a reviewer of a chosen role approves.",
        kind="app_changes",
        # A team admin's by default: approvals.manage in the team.
        changed_by=APPROVALS,
        per_team=True,
        held_in="team",
        live=True,
        title="Ask before an agent changes anything in an app",
        shown_on="approvals",
        decides="waits",
    ),
    Policy(
        "appChangesByApp",
        # No app listed: every app follows the team's switch. An app's entry overrides the team for that app.
        {},
        "Per app: use the team setting, or change without asking, ask the person, or ask a reviewer.",
        kind="app_changes_by_app",
        changed_by=APPROVALS,
        per_team=True,
        held_in="team",
        live=True,
        title="Approval by app",
        shown_on="approvals",
        decides="waits",
    ),
    Policy(
        "toolWritesNeedApproval",
        # Derived from appChanges for one release (on when the team asks a reviewer); a write to it lands in appChanges.
        {},
        "Every tool write by the team waits for a person's approval, including the ones a tool lets run at once.",
        changed_by=APPROVALS,
        held_in="team",
        per_team=True,
        live=True,
        title="Approve every tool write",
        shown_on="approvals",
        decides="waits",
    ),
    Policy(
        "appWritesNeedApproval",
        # Derived from appChangesByApp for one release: the apps whose answer is a reviewer, by the id the Apps page
        # shows (plugin:<id>, a connection's id, or module:<id>); a write to it lands in appChangesByApp.
        {},
        "Writes from the listed apps wait for a person's approval. Other writes run unless their tool asks for one.",
        kind="names",
        changed_by=APPROVALS,
        held_in="team",
        per_team=True,
        live=True,
        title="Approve writes of these apps",
        shown_on="approvals",
        decides="waits",
    ),
    Policy(
        "appsChangeWithoutAsking",
        # Derived from appChangesByApp for one release: the apps whose answer is "none"; a write lands there.
        {},
        "Writes from the listed apps run in chat without asking the person first. Every other app asks before changes.",
        kind="names",
        # A write lands in appChangesByApp, so it is that key's cell: approvals.manage in the team.
        changed_by=APPROVALS,
        per_team=True,
        held_in="team",
        live=True,
        title="Apps that change without asking",
        shown_on="approvals",
        decides="waits",
    ),
    Policy(
        "aiSteps",
        # The one policy whose default holds something back: no team has AI steps until it turns them on.
        # No team set: off everywhere.
        {},
        "The team's workflows may use AI steps: Classify, Summarise, Extract from text, Draft. Off until turned on.",
        changed_by=("workflows", "manage"),
        per_team=True,
        live=True,
        title="AI steps in workflows",
        decides="on_off",
    ),
    Policy(
        "taskAssist",
        # Off until a team turns it on, as aiSteps.
        {},
        "A typed task opens with AI help: its question, a summary, doubtful fields and a suggestion. Off until on.",
        changed_by=("workflows", "manage"),
        per_team=True,
        live=True,
        title="Task assist",
        decides="on_off",
    ),
    Policy(
        "checkBeforeSend",
        # Off until a team turns it on, as aiSteps.
        {},
        "Every write the team sends is checked against its sending policy first; a failure waits for a person.",
        changed_by=("workflows", "manage"),
        per_team=True,
        live=True,
        title="Check before sending",
        decides="waits",
    ),
    Policy(
        "pageImages",
        # Off until a team turns it on, as aiSteps: the page image leaves for the model
        # provider, so the Security team decides which teams may send it, and a document type turns it on under that.
        {},
        "Document types in the team may show the model the page image of a scan or a doubtful field. Off until on.",
        per_team=True,
        live=True,
        title="Page images to the model",
        decides="on_off",
    ),
    Policy(
        "readingTier",
        # No team default until a team sets one: a read with no tier of its own reads accurate where pageImages allows
        # it, else fast. Accurate still needs pageImages; this only picks between the tiers a team may use.
        {},
        "How the team's documents are read when a read or document type does not say: fast (text and OCR) or accurate "
        "(a vision model reads the pages, where page images are on).",
        kind="choice",
        # The documents cell that turning on page images for a document type already needs; no new check.
        changed_by=("documents", "manage"),
        per_team=True,
        held_in="team",
        live=True,
        title="Reading tier",
        choices=(
            ("fast", "Fast", "The text layer and OCR words; no page leaves the service."),
            ("accurate", "Accurate", "A vision model reads the pages, where page images are on; costs more."),
        ),
        decides="on_off",
    ),
    Policy(
        "extractRetries",
        # No team default until a team sets one: documents-service asks the model once more (default 1). It is the
        # only owner of asks after a reply ends early; the workflow engine adds none.
        {},
        "How many more times a document read asks the model again when its reply was cut off or empty before it goes "
        "to a person. A reply the model declined or a filter stopped goes to a person without another ask. The default "
        "is once.",
        kind="choice",
        # The documents cell that already turns on page images and the reading tier; no new check.
        changed_by=("documents", "manage"),
        per_team=True,
        held_in="team",
        live=True,
        title="Asks again after a reply ends early",
        choices=(
            ("0", "Never", "A read whose reply is cut off or empty goes to a person at once."),
            ("1", "Once", "The model is asked once more with room for a longer reply."),
            ("2", "Twice", "The model is asked twice more; each ask costs the tokens of a read."),
        ),
        decides="limit",
    ),
    Policy(
        "extractAfterRetry",
        # No team default until a team sets one: a read that still has no answer goes to a person (default review).
        {},
        "What happens to a document read that has no answer after its asks: go to a person who types the fields "
        "(review), or fail the read (fail). The default is a person.",
        kind="choice",
        changed_by=("documents", "manage"),
        per_team=True,
        held_in="team",
        live=True,
        title="A read with no answer",
        choices=(
            ("review", "Send to a person", "The read waits for a person to type the required fields."),
            ("fail", "Fail the read", "The read fails with the reason the model's reply ended."),
        ),
        decides="waits",
    ),
    Policy(
        "confirmNeedsRequired",
        # No team default until a team sets one: Confirm and Approve wait for required fields only on a read the model
        # could not finish (default unfinished).
        {},
        "When Confirm and Approve of a document read wait for every required field to have a value: only for a read "
        "no model reply answered (unfinished), or for every read (every). The default is unfinished.",
        kind="choice",
        changed_by=("documents", "manage"),
        per_team=True,
        held_in="team",
        live=True,
        title="Required fields before Confirm",
        choices=(
            ("unfinished", "Unfinished reads", "Only a read no model reply answered waits for its required fields."),
            ("every", "Every read", "Any read with an empty required field waits for a value first."),
        ),
        decides="waits",
    ),
    Policy(
        "aiStepsMaskPersonalData",
        # Masks by default, as an agent's redactPii does; a team turns it off with false. It
        # covers what people see of document type examples and document reads too; services and API keys read
        # real values. The key stays; a generic name comes later.
        {},
        "People see SSNs, card and account numbers, emails and phones masked in AI steps' output, document type "
        "examples and document reads, and page Markdown is withheld. A team may turn it off.",
        changed_by=("workflows", "manage"),
        per_team=True,
        live=True,
        title="Mask personal data in AI steps",
        decides="on_off",
    ),
    Policy(
        "egressNewHosts",
        # Asking Security is the default: a new address waits for a person who manages the egress list, as before the
        # policy existed. A plugin's own hosts never need listing for its own calls.
        "ask_security",
        "What happens when an app or tool names an address the account has not allowed yet.",
        kind="choice",
        live=True,
        title="New app addresses",
        choices=(
            ("ask_security", "Ask Security", "A new address waits until someone on the Security team allows it."),
            (
                "builders",
                "Builders allow it",
                "Whoever builds the app or tool allows the address, recorded in their name.",
            ),
            ("any_public", "Any public address", "Apps and tools may call any public address without listing it."),
            (
                "block",
                "Only listed addresses",
                "A new address is refused; Security lists addresses on the Egress page.",
            ),
        ),
        note="Private, loopback, link-local and cloud metadata addresses are never reached unless Security lists a "
        "private range, and only https is called.",
        decides="waits",
    ),
    Policy(
        "mcpConnectionHours",
        8,
        "How long an assistant stays connected to a team's MCP address before the person signs in again.",
        kind="hours",
        title="Assistant connection length",
        maximum=30 * 24,
        decides="sign_in",
    ),
    Policy(
        "securityTeamAddsSecrets",
        False,
        "Only the security team adds secrets. Off: builders add and use their own team's secrets.",
        title="Only Security adds secrets",
        decides="who",
    ),
    Policy(
        "riskBusinessLines",
        # None until a team admin adds them: a project then names no business line. Once the list has any, a new risk
        # project's business line must be one of them. Each name fits the project's column (80 characters).
        {},
        "The business lines this team's AI Risk projects belong to. A new project names one of them.",
        kind="names",
        changed_by=("team", "manage"),
        per_team=True,
        held_in="team",
        live=True,
        title="Business lines",
        maximum=80,
        # The add route (ops_platform.risk_lines) and this policy write the same list, so both stop here.
        most=50,
        shown_on="risk",
        decides="on_off",
    ),
    Policy(
        "riskCorpusKbId",
        # {} until a team admin creates the corpus in Settings, AI Risk: the one writer is that create, which makes the
        # knowledge base itself, so the value is never an id someone typed (the generic write refuses the key).
        {},
        "The knowledge base AI Risk answers from beside each project's own documents. Created in Settings, AI Risk.",
        kind="record_id",
        changed_by=("team", "manage"),
        per_team=True,
        held_in="team",
        live=True,
        title="Team corpus",
        shown_on="risk",
        decides="on_off",
    ),
)

BY_KEY: dict[str, Policy] = {p.key: p for p in POLICIES}

RECORD_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


def check_value(key: str, value: Any) -> Any:
    """The value if the policy takes it; ValueError naming the key otherwise."""
    policy = BY_KEY.get(key)
    if policy is None:
        raise ValueError(f"{key} is not a policy")
    # Read before any check narrows `value`; used only once `value` is known to be an object.
    held = json_object(value)
    if policy.kind == "bool" and isinstance(value, bool):
        return value
    if (
        policy.kind == "floor"
        and (value is None or (isinstance(value, int | float) and not isinstance(value, bool)))
        and (value is None or 0 <= value <= 1)
    ):
        return value
    if policy.kind == "days" and (value is None or (type(value) is int and 1 <= value <= 36500)):
        return value
    if policy.kind == "hours" and type(value) is int and 1 <= value <= (policy.maximum or 8760):
        return value
    if (
        policy.kind == "names"
        and isinstance(value, list)
        and len(cast(list[Any], value)) <= (policy.most or 500)
        and all(isinstance(n, str) and 0 < len(n) <= (policy.maximum or 200) for n in cast(list[Any], value))
    ):
        return list(dict.fromkeys(cast(list[str], value)))
    if policy.kind == "choice" and isinstance(value, str) and value in {c[0] for c in policy.choices}:
        return value
    if policy.kind == "record_id" and isinstance(value, str) and RECORD_ID.fullmatch(value):
        return value
    if policy.kind == "app_changes" and isinstance(value, dict):
        answer = held.get("answer", "person")
        role = held.get("reviewerRole")
        if (
            isinstance(held.get("ask", False), bool)
            and answer in ANSWERS
            and (role is None or isinstance(role, str))
            and isinstance(held.get("testAccountsNeverAsk", True), bool)
            and isinstance(held.get("testRunsAsk", True), bool)
            and isinstance(held.get("makersAsk", True), bool)
        ):
            # makersAsk is kept only when given: off, a wait a plugin or seed declared is not the tool's answer.
            return {
                "ask": held.get("ask", False),
                "answer": answer,
                "reviewerRole": role,
                "testAccountsNeverAsk": held.get("testAccountsNeverAsk", True),
                "testRunsAsk": held.get("testRunsAsk", True),
                **({"makersAsk": held["makersAsk"]} if "makersAsk" in held else {}),
            }
    if policy.kind == "app_changes_by_app" and isinstance(value, dict):
        out: Json = {}
        for app, raw in cast(dict[Any, Any], value).items():
            entry = json_object(raw)
            role = entry.get("reviewerRole")
            if not (isinstance(app, str) and entry.get("answer") in ANSWERS):
                break
            out[app] = {"answer": entry["answer"], **({"reviewerRole": role} if isinstance(role, str) else {})}
        else:
            return out
    if policy.kind == "by_area" and isinstance(value, bool):
        return value
    if policy.kind == "by_area" and isinstance(value, dict):
        areas = cast(dict[Any, Any], value)
        # Only reviews for now: every caller asks `can()` about area reviews whatever the record's own area, so a
        # value for any other area would never be read. Widened once agents-service and tools-service pass the area.
        if set(areas) == set(BY_AREA_TAKES) and all(isinstance(on, bool) for on in areas.values()):
            return {str(a): bool(on) for a, on in areas.items()}
    if policy.kind == "floor_rules" and isinstance(value, dict):
        rules = cast(dict[Any, Any], value)
        # By type as well as value: 0 == False, so `in` alone took {requesterMayDecide: 0}, which every reader's
        # `is False` then read as unlocked.
        if all(
            k in FLOOR_RULES and any(type(v) is type(t) and v == t for t in FLOOR_RULES[k]) for k, v in rules.items()
        ):
            return {str(k): v for k, v in rules.items()}
    if policy.kind == "publish_modes" and isinstance(value, dict):
        modes = cast(dict[Any, Any], value)
        if all(a in PUBLISH_AREAS and m in PUBLISH_MODES for a, m in modes.items()):
            return {str(a): str(m) for a, m in modes.items()}
    takes = {
        "bool": "true or false",
        "floor": "a number from 0 to 1, or null",
        "days": "a whole number of days, or null",
        "hours": f"a whole number of hours from 1 to {policy.maximum or 8760}",
        "names": f"a list of up to {policy.most or 500} names, each 1 to {policy.maximum or 200} characters",
        "publish_modes": f"an object of area ({', '.join(PUBLISH_AREAS)}) to mode ({', '.join(PUBLISH_MODES)})",
        "choice": f"one of {', '.join(c[0] for c in policy.choices)}",
        "record_id": "an id of 1 to 80 letters, digits, underscores or hyphens",
        "app_changes": "{ask, answer (none, person or reviewer), reviewerRole, testAccountsNeverAsk, testRunsAsk, "
        "makersAsk}",
        "app_changes_by_app": "an object of app id to {answer (none, person or reviewer), reviewerRole}",
        "by_area": f"true or false, or {{{', '.join(BY_AREA_TAKES)}: true or false}}",
        "floor_rules": "an object with appChanges (person or reviewer)",
    }
    raise ValueError(f"{key} takes {takes[policy.kind]}")


def policy(p: Principal, key: str) -> Any:
    """The policy's value for the caller's tenant, from the token; its default when the token carries none.

    The one reader of a policy's value. Reading `p.policies` or `BY_KEY[key].default` anywhere else is a second copy
    of the default, which `scripts/check_access_exceptions.py` counts as a `policy-read`."""
    return p.policies.get(key, BY_KEY[key].default)


def team_on(values: object, team: str | None) -> bool:
    """Whether `team` turned a per-team switch on (toolWritesNeedApproval, aiSteps, taskAssist, checkBeforeSend,
    pageImages, skillPublishStrict, evalsRequired, ownerRequired), from the value GET /v1/policies/{key} returns (read
    live on each call); off for a team that set nothing."""
    return team is not None and json_object(values).get(team) is True


def team_off(values: object, team: str | None) -> bool:
    """Whether `team` turned a per-team switch that is on by default off (aiStepsMaskPersonalData): only an explicit
    false counts, so a team that set nothing keeps the protection."""
    return team is not None and json_object(values).get(team) is False


def team_writes_need_approval(values: object, team: str | None) -> bool:
    """Whether `team` set toolWritesNeedApproval on."""
    return team_on(values, team)


def team_names(values: object, team: str | None) -> list[str]:
    """The names `team` listed in a per-team list policy (appWritesNeedApproval), from the value GET /v1/policies/{key}
    returns; none for a team that set nothing."""
    if team is None:
        return []
    listed: object = json_object(values).get(team)
    return [str(n) for n in cast(list[Any], listed)] if isinstance(listed, list) else []


def publish_mode(modes: dict[str, Any], team: str, area: str) -> str:
    """The publish review mode of `area` in `team`, from `publishReview` as GET /v1/policies/publishReview returns it
    (read live on each decision); `major` where the team set none."""
    # `*` is the workspace's own value, which a new workspace writes so a team added later starts the same.
    of_team: dict[str, Any] = {**dict(modes.get("*") or {}), **dict(modes.get(team) or {})}
    return str(of_team.get(area, DEFAULT_PUBLISH_MODE))


ANSWERS = ("none", "person", "reviewer")
# The areas a `by_area` policy (requesterMayDecide) is saved for one at a time.
BY_AREA_TAKES = ("reviews",)

# What the Security team may lock under every team's approval rules (`approvalsFloor`), each with the values it takes:
# appChanges, the least answer an agent's change to an app waits for (the person, or a reviewer), at the team, app and
# tool level alike. Who approves their own requests is the Approvals · decide cell, never a floor.
FLOOR_RULES: dict[str, tuple[Any, ...]] = {"appChanges": ("person", "reviewer")}


def requester_may_decide(value: object, team: str | None, area: str, floor: object = None) -> bool:
    """Whether whoever asked for a decision in `area` of `team` may also take it, from `requesterMayDecide` as a token
    or GET /v1/policies carries it and the Security team's `approvalsFloor`. The one reader of the value's shape: true
    or false for every team (a value stored before it was per team, or a dev policy); else per team ({team or `*`:
    true, false or {area: true or false}}), the team's own part over the workspace's `*`. In an object with no part
    for the team and no `*`, the team reads the catalogue default (on); a per-area part that does not name the area is
    off, as the team chose areas one at a time. Anything else unreadable is off."""
    if json_object(floor).get("requesterMayDecide") is False:
        return False
    if isinstance(value, bool):
        return value
    held = json_object(value)
    if isinstance(value, dict) and team not in held and "*" not in held:
        return BY_KEY["requesterMayDecide"].default is True
    part = held.get(team) if team is not None and team in held else held.get("*")
    if isinstance(part, bool):
        return part
    return json_object(part).get(area) is True


def below_floor(key: str, value: object, floor: object) -> str | None:
    """Why one team's value of an approval rule is looser than the Security team's floor, or None when it is not.
    `value` is the team's part as `check_value` keeps it: appChanges {ask, answer}; appChangesByApp {app or tool:
    {answer}}."""
    rules = json_object(floor)
    least = rules.get("appChanges")
    if least not in ("person", "reviewer"):
        return None
    rank = {"none": 0, "person": 1, "reviewer": 2}
    asks = {"person": "the person or a reviewer", "reviewer": "a reviewer"}[str(least)]
    need = f"The Security team requires every change to an app to ask {asks}."
    if key == "appChanges":
        held = json_object(value)
        answer = held.get("answer", "person") if held.get("ask") else "none"
        return need if rank.get(str(answer), 0) < rank[str(least)] else None
    if key == "appChangesByApp":
        answers = [json_object(e).get("answer") for e in json_object(value).values()]
        return need if any(rank.get(str(a), 0) < rank[str(least)] for a in answers) else None
    return None


class EffectiveAnswer(TypedDict):
    """Whether a call waits and who answers it, as `effective_answer` decides: `answer` is "none", "person" or
    "reviewer"; `reviewerRole` is passed on as the tool or a level holds it."""

    waits: bool
    answer: str
    reviewerRole: str | None
    source: str


def _level(value: object) -> tuple[str | None, str | None]:
    """The (answer, reviewerRole) one level of the chain holds; answer None when the level says nothing (as a level
    that is not an object says nothing). A saved level's role is a string or null, as `check_value` keeps it."""
    held = json_object(value)
    answer = held.get("answer")
    if held.get("ask") is False:
        answer = "none"
    return (answer if answer in ANSWERS else None), cast(str | None, held.get("reviewerRole"))


def effective_answer(
    *, tool: dict[str, Any], app: Any, team: Any, channel: str, test_account: bool, floor: object = None
) -> EffectiveAnswer:
    """Whether a call waits, and who answers, for one tool: the single rule every service reads.

    The most specific level wins: the tool's `approvalMode`, then the app's entry of `appChangesByApp`, then the team's
    `appChanges`. A read never waits; a write over MCP always does (nobody is in the chat), except one that only makes a
    draft (`draft`), which still needs its own publish review before it does anything; a tool with two approvers
    always asks a reviewer. A test run (channel "test") of a write on a live account asks the person while `testRunsAsk`
    is on. A team's checkbox `testAccountsNeverAsk` (on unless saved off) lets a test account through.
    "Ask the person" with nobody in the chat (a workflow) goes to the reviewer role. An unreadable team policy (None)
    fails closed: the write waits for a reviewer. `floor` is the Security team's `approvalsFloor`: its `appChanges`
    is the least answer the tool, app and team levels may give, so a looser value saved before the floor was locked
    still waits for it.

    Returns:
        {waits, answer ("none" | "person" | "reviewer"), reviewerRole, source ("tool" | "app" | "team" |
        "floor" | "mcp" | "test-account")}.
    """
    if tool.get("access") != "write":
        return {"waits": False, "answer": "none", "reviewerRole": None, "source": "tool"}
    team_role = None
    if team is None:
        return {"waits": True, "answer": "reviewer", "reviewerRole": None, "source": "team"}
    if channel == "mcp" and tool.get("draft"):
        return {"waits": False, "answer": "none", "reviewerRole": None, "source": "draft"}
    if channel == "mcp":
        return {"waits": True, "answer": "reviewer", "reviewerRole": tool.get("reviewerRole"), "source": "mcp"}
    if tool.get("approvers") == 2:
        role = tool.get("reviewerRole") or _level(team)[1]
        return {"waits": True, "answer": "reviewer", "reviewerRole": role, "source": "tool"}
    team_answer, team_role = _level(team)
    answer, role, source = team_answer or "none", team_role, "team"
    app_answer, app_role = _level(app)
    if app_answer is not None:
        answer, role, source = app_answer, app_role or team_role, "app"
    mode = tool.get("approvalMode")
    if mode in ANSWERS:
        answer, role, source = mode, tool.get("reviewerRole") or role, "tool"
    least = json_object(floor).get("appChanges")
    if least in ("person", "reviewer") and ANSWERS.index(answer) < ANSWERS.index(least):
        answer, source = str(least), "floor"
    if answer == "person" and channel == "workflow":
        answer = "reviewer"
    # A test run of a write on a live account pauses for the person's yes unless the team turned `testRunsAsk` off
    # (on unless saved off); chats and workflows keep the answer above.
    if answer == "none" and channel == "test" and not test_account and json_object(team).get("testRunsAsk", True):
        answer, role, source = "person", None, "test-run"
    if answer == "none":
        return {"waits": False, "answer": "none", "reviewerRole": None, "source": source}
    if test_account and json_object(team).get("testAccountsNeverAsk", True):
        return {"waits": False, "answer": "none", "reviewerRole": None, "source": "test-account"}
    return {"waits": True, "answer": answer, "reviewerRole": None if answer == "person" else role, "source": source}


def tool_waits(access: str, mode: str | None = None) -> bool:
    """Whether a call of a tool waits on its own setting alone, for a place with no team to ask (a seeded or plugin
    tool's row, the agents' catalogue): `effective_answer` for a team that saved nothing. `mode` is the tool's own
    answer (none, person or reviewer), None when it has none. The team's and app's levels are applied where the team
    is known (the gateway's `WriteApprovals.answer`)."""
    return bool(
        effective_answer(
            tool={"access": access, "approvalMode": mode}, app=None, team={}, channel="chat", test_account=False
        )["waits"]
    )
