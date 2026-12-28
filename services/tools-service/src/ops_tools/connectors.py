"""A person's connectors: one row per app that acts as them, for Connectors (Mine), the SDK and the CLI.

A row is an app, never an account: the person's own accounts of the app are a count with a primary, so two sign-ins to
the same app are one row. Each row says what the app can do as the person in one line, built from the tools the team
switched on (a write marked when it waits for a person's approval), who it signs in as, its state, and where it is used
as counts. Its state is the app card's own `appState` for the caller (apps.py), the one answer every screen reads. An
app the install no longer loads is left out, and an installed app the team has off is listed when it signs in as each
person, so the person can ask for it; an app that only ever signs in as the team does not act as anyone and is not
listed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal, cast

from pydantic import Field

from ops_service_kit.errors import ServiceUnavailable
from ops_service_kit.http import Json, JsonValue, Out

from .app_rows import AppCard, CardToolRow
from .app_states import AppGroup, AppState
from .connections.records import connection_base
from .connections.service import OWN, MyAccountRow, own_key
from .plugins.host import account_identity, own_and_registration
from .store.connections import PERSON_ORIGIN, Account
from .store.modules import IdentityRow

if TYPE_CHECKING:
    from .apps import Apps
    from .modules.service import Caller

# The order rows are listed in, by who acts next: what works, what needs the person, what needs an admin.
RANK: dict[str, int] = {"on": 0, "needs_you": 1, "needs_admin": 2}
PERSON_SIGN_INS = ("person", "person_or_team")
# The window "tool calls this week" counts.
WEEK = timedelta(days=7)
# How many tool titles the one line names before it counts the rest.
NAMED = 2


class ConnectorTool(Out):
    name: str
    title: str
    access: str
    # A write that waits for a person's approval before anything changes: its own flag or the team's policy.
    reviewed: bool = False


class ConnectorIdentity(Out):
    label: str
    value: str
    shown: str


class ConnectorAccount(Out):
    # The team's account (a connection) the person signed in to; Connect, Test and Disconnect act on it.
    connection_id: str
    name: str
    # Whom the system says signed in, from the sign-in itself; None until it named someone.
    account: str | None = None
    state: Literal["connected", "expired", "not_connected"]
    since: str | None = None
    # The person's default account of the app (their saved one, or their only one): calls naming no account use it.
    # With two connected and none saved, no account is the default and a call asks which.
    primary: bool = False
    # What tells it apart from the person's other accounts of the app (plugins.host.account_identity).
    identity: list[ConnectorIdentity] = Field(default_factory=list["ConnectorIdentity"])
    # One the person added for themselves (Add another account), as opposed to a team account they signed in to.
    own: bool = False


class ConnectorUse(Out):
    agents: int = 0
    workflows: int = 0
    # Calls made as this person through the app in the last seven days.
    calls_this_week: int = 0


class MyConnector(Out):
    """One app that acts as the caller, as Connectors (Mine) lists it."""

    app_id: str
    name: str
    logo: str | None = None
    # The app card's state for the caller and why, as GET /v1/apps answers it.
    app_state: AppState
    app_state_reason: str | None = None
    app_group: AppGroup
    # What it can do as the person, in one line, from the app's switched-on tools.
    can_do: str
    tools: list[ConnectorTool]
    # The primary account: the person's chosen default, else the team's default account, else the first.
    primary_account_id: str | None = None
    account: str | None = None
    since: str | None = None
    account_count: int = 0
    accounts: list[ConnectorAccount]
    # How the person signs in: the kind's label, and what they give for a key kind (empty for a sign-in).
    method: str | None = None
    auth_kind: str | None = None
    person_fields: list[str] = Field(default_factory=list[str])
    # Where the system says how to find a key, for a kind whose person gives their own.
    docs_url: str | None = None
    # The auth config the sign-in goes through, chosen by the team's admin.
    auth_config: str | None = None
    used: ConnectorUse
    # On in a new chat: every connected connector is (owner, 8 November); a chat narrows it in its picker.
    in_chat: bool = False
    # Loading knowledge is all the app does, so it has no tools for chat.
    knowledge_only: bool = False
    # The caller manages the team's apps, so the row offers the app's next team step (Turn on, an auth config) instead
    # of asking an admin.
    may_manage: bool = False


def listed(titles: list[str]) -> str:
    """Titles as one phrase: "A and B", or "A, B and 3 more"."""
    if len(titles) <= NAMED:
        return " and ".join(titles)
    return f"{', '.join(titles[:NAMED])} and {len(titles) - NAMED} more"


class ReviewedTool(CardToolRow):
    """A card tool with whether a call to it waits for approval (its own flag, or the team's policy)."""

    reviewed: bool


def can_do(tools: list[ReviewedTool]) -> str:
    """The row's one line: its reads, then its writes with the ones that wait for approval said so."""
    reads = [str(t["title"]) for t in tools if t["access"] == "read"]
    writes = [t for t in tools if t["access"] != "read"]
    parts: list[str] = []
    if reads:
        parts.append(f"Reads: {listed(reads)}")
    if writes:
        if all(t["reviewed"] for t in writes):
            parts.append(f"Writes, reviewed first: {listed([str(t['title']) for t in writes])}")
        else:
            shown = [f"{t['title']} (reviewed first)" if t["reviewed"] else str(t["title"]) for t in writes]
            parts.append(f"Writes: {listed(shown)}")
    return " · ".join(parts) or "No tools switched on yet"


async def _reviewed(
    apps: Apps, who: Caller, tools: Sequence[CardToolRow] | Sequence[Mapping[str, JsonValue]]
) -> list[ReviewedTool]:
    """Each tool with whether its write waits, from the gateway's rule: its own setting, its app, the team."""
    if apps.write_approvals is None:
        return [cast(ReviewedTool, {**t, "reviewed": t["access"] != "read" and bool(t["waits"])}) for t in tools]
    levels = await apps.write_approvals.levels(who.tenant_id, who.team.id)
    out: list[ReviewedTool] = []
    for t in tools:
        waits = False
        if t["access"] != "read":
            module = await apps.modules.get(who.tenant_id, str(t["moduleId"]))
            answer = await apps.write_approvals.answer(
                who.tenant_id,
                who.team.id,
                module,
                access=str(t["access"]),
                setting=cast(str | None, t.get("setting")),
                reviewer_role=cast(str | None, t.get("settingRole")),
                levels=levels,
                tool=str(t["name"]),
            )
            waits = bool(answer["waits"])
        out.append(cast(ReviewedTool, {**t, "reviewed": waits}))
    return out


async def _used(apps: Apps, who: Caller, tools: list[ReviewedTool], modules: list[str]) -> dict[str, int]:
    agents: set[str] = set()
    flows: set[str] = set()
    if apps.users is not None and tools:
        try:
            uses = await apps.users.of(who.tenant_id, who.team.id, [str(t["name"]) for t in tools])
        except ServiceUnavailable:
            uses = {}
        for found in uses.values():
            for u in found:
                (agents if u["kind"] == "agent" else flows).add(str(u["id"]))
    calls = 0
    email = who.principal.email if who.principal else None
    if apps.calls is not None and email:
        since = (datetime.now(UTC) - WEEK).isoformat()
        made = await apps.calls.calls.made_for(email, modules, since, tenant_id=who.tenant_id, team_id=who.team.id)
        calls = sum(made.values())
    return {"agents": len(agents), "workflows": len(flows), "callsThisWeek": calls}


def _primary(accounts: list[MyAccountRow], team_default: str | None, saved: set[str]) -> MyAccountRow | None:
    """The account the row's actions act on: the person's saved default, else the team's default, else the first."""
    connected = [a for a in accounts if a["state"] == "connected"] or accounts
    return (
        next((a for a in connected if a["connectionId"] in saved), None)
        or next((a for a in connected if a["connectionId"] == team_default), None)
        or (connected[0] if connected else None)
    )


async def my_connectors(apps: Apps, who: Caller, only: str | None = None) -> list[Json]:
    """The caller's connectors in their team, one row per app, joined here so the page makes one call; `only` keeps
    the one app, for its own page."""
    # The team's app rows under the own-sign-in rule (chat.run), so every person signed in reads their own page.
    cards = await apps.cards(who, listed=True, builtins=False, rights=OWN)
    mine = await apps.connections.mine(who, every=True)
    # Which account the person saved as their default, from their own sign-ins (the gateway reads the same).
    signed = await apps.connections.store.own_sign_ins(
        who.tenant_id, own_key(who), [str(m["connectionId"]) for m in mine]
    )
    by_app: dict[str, list[MyAccountRow]] = {}
    for m in mine:
        by_app.setdefault(str(m["appId"]), []).append(m)
    conns = await apps.connections.store.by_ids(who.tenant_id, [str(m["connectionId"]) for m in mine])
    may = apps.connections.may_manage(who)
    rows: list[Json] = []
    for card in cards:
        if only is not None and str(card["id"]) != only:
            continue
        plugin = card.get("plugin")
        if card["kind"] == "plugin" and plugin is None:
            continue  # the install no longer loads it, so nothing of it can run
        own = by_app.get(str(card["id"]), [])
        off = plugin is not None and not plugin["teamOn"]
        signs_in = set(plugin["signIn"]) if plugin else set[str]()
        if off and not signs_in & set(PERSON_SIGN_INS):
            continue
        if not off and not own:
            continue  # it signs in as the team only, so it never acts as the person
        tools = await apps_tools(apps, who, card)
        # Nothing is switched on while the app is off: say what it reads once turned on.
        tools = [t for t in tools if t["access"] == "read"] if off else [t for t in tools if t["added"]]
        tools = await _reviewed(apps, who, tools)
        accounts = [] if off else own
        saved = {t.connection_id for t in signed if t.pinned}
        live = [a for a in accounts if a["state"] == "connected"]
        # The default the gateway uses: the saved one, or the only one; two and none saved is no default (it asks).
        defaults = saved & {a["connectionId"] for a in live} or ({live[0]["connectionId"]} if len(live) == 1 else set())
        first = _primary(accounts, card.get("connectionId"), saved)
        state = cast(AppState, card["appState"])
        rows.append(
            MyConnector(
                app_id=str(card["id"]),
                name=str(card["name"]),
                logo=card.get("logo"),
                app_state=state,
                app_state_reason=card.get("appStateReason"),
                app_group=card["appGroup"],
                can_do=can_do(tools),
                tools=[
                    ConnectorTool(name=t["name"], title=t["title"], access=t["access"], reviewed=t["reviewed"])
                    for t in tools
                ],
                primary_account_id=first["connectionId"] if first else None,
                account=first.get("account") if first else None,
                since=first.get("since") if first and first["state"] == "connected" else None,
                account_count=sum(a["state"] == "connected" for a in accounts),
                accounts=[
                    ConnectorAccount(
                        connection_id=a["connectionId"],
                        name=a["connection"],
                        account=a.get("account"),
                        state=a["state"],
                        since=a.get("since"),
                        primary=a["connectionId"] in defaults,
                        identity=[
                            ConnectorIdentity(**e) for e in _identity(apps, card, conns.get(a["connectionId"]), a)
                        ],
                        own=(acct.origin if (acct := conns.get(a["connectionId"])) else None) == PERSON_ORIGIN,
                    )
                    for a in accounts
                ],
                method=first["method"] if first else card.get("kindLabel"),
                auth_kind=first["authKind"] if first else card.get("authKind"),
                person_fields=list(first["personFields"]) if first else [],
                docs_url=first.get("docsUrl") if first else None,
                # Which auth config the person signs in through is for whoever manages the team's apps.
                auth_config=first.get("authConfig") if first and may else None,
                used=ConnectorUse(**await _used(apps, who, tools, list(card["moduleIds"]))),
                in_chat=card["appGroup"] == "on" and not card.get("knowledgeOnly"),
                knowledge_only=bool(card.get("knowledgeOnly")),
                may_manage=may,
            ).model_dump(by_alias=True)
        )
    return sorted(rows, key=lambda r: (RANK.get(cast(str, r["appGroup"]), 3), str(r["name"]).lower()))


def _identity(apps: Apps, card: AppCard, conn: Account | None, row: MyAccountRow) -> list[IdentityRow]:
    """What tells one of the person's accounts apart, as every account row reads it."""
    if conn is None:
        return []
    plugin = apps.plugins.plugins.get(str(card.get("pluginId"))) if apps.plugins and card.get("pluginId") else None
    signed = str(row["account"]) if row.get("account") else None
    base = "" if plugin else connection_base(conn)
    return account_identity(plugin.manifest if plugin else None, own_and_registration(conn), signed, base)


async def apps_tools(apps: Apps, who: Caller, card: AppCard) -> list[CardToolRow]:
    from .apps import app_tools  # noqa: PLC0415 - apps imports this module's route

    return await app_tools(apps, who, card)
