"""The team's apps, one card each, for the console's Apps grid, and the `/v1/apps` routes: a plugin the
install offers, a custom app a builder added, a built-in app, or a tool module with no app yet. Each card is joined here
(its details, how many tools use it, its account's state) so the console never joins the module, account and plugin
lists itself.

An app's accounts are its `connections` rows (`app_id`): a plugin's binding names its default account, and a custom
app's first account is the app. A module that uses an account is part of that app's card, and a plugin's accounts are
part of the plugin's card, so no app shows twice. Every read is the caller's team's."""

# No `from __future__ import annotations`: FastAPI resolves the `Depends(caller)` annotations at import.

import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypedDict, cast

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import Field

from ops_access import reader_of, tool_waits
from ops_identity import ActingPerson
from ops_identity.fastapi import Tx
from ops_plugin_sdk import Plugin
from ops_plugin_sdk.knowledge import loads_knowledge
from ops_plugin_sdk.manifest import Setting
from ops_plugin_sdk.versions import tools_of
from ops_service_kit.errors import Conflict, Forbidden, NotFound, ServiceUnavailable, ValidationFailed
from ops_service_kit.http import Envelope, In, Json, JsonValue, LabelledListResult, ListResult, Out, ok
from ops_service_kit.listing import ListParams, ListQuery
from ops_service_kit.names import Name
from ops_service_kit.narrow import an_object
from ops_store import isolation
from ops_store.listing import ListPage

from .app_rows import (
    AccountChoiceRow,
    AccountRowOnPage,
    AppCard,
    AppPageRow,
    AuthConfigBase,
    AuthConfigRow,
    CardCredentialRow,
    CardDraft,
    CardSetting,
    CardToolRow,
    ConfigFieldRow,
    ConfigPermissionRow,
    CredentialAccountRow,
    CredentialChangeRow,
    CredentialDetailRow,
    CredentialRow,
    CredentialStatus,
    MovedRow,
    NamesRow,
    SettingOffer,
    SkillRow,
    ToolRow,
)
from .app_states import AppGroup, AppState, app_group
from .auth.kinds import BY_ID, Kind, kind_of
from .auth.kinds import Field as KindField
from .callers import caller_in
from .connections.records import (
    CONNECTED,
    account_state,
    connection_base,
    person_state,
    shown_status,
    state_reason,
    team_test,
)
from .connections.schemas import (
    AccountDetail,
    AccountIn,
    AccountTest,
    AppPerson,
    ConnectionHealth,
    NewAppIn,
    SignIn,
)
from .connections.service import (
    OPS_AI_APP,
    AccountChanges,
    AccountView,
    ConnectionService,
    McpAppBody,
    NewAccountBody,
    own_key,
)
from .connectors import MyConnector, my_connectors
from .defaults import DEFAULTS_VERSION, ensure_defaults
from .held_hosts import HELD
from .modules.directory import Directory
from .modules.executions import CallRowJson
from .modules.policy import WriteApprovals, tool_mode
from .modules.routes import ERRORS
from .modules.schemas import ToolCallRow
from .modules.seed import BUILT_IN, TOOL_ORIGIN, BuiltInApp, name_in_words, template_of, tool_title
from .modules.service import Caller, ModuleService
from .modules.tool_users import ToolUsers
from .plugins.host import (
    TEMPLATE_PREFIX,
    PluginHost,
    account_identity,
    agent_tools,
    fixed_fields,
    missing_objects,
    module_id_of,
    offered,
    own_and_registration,
    per_account,
    plugin_id_of,
    plugin_on_for_team,
    points_at,
    same_place,
    shown_value,
    sign_in_values,
    tools_added,
)
from .plugins.routes import (
    KnowledgeSourceView,
    PluginAccounts,
    TeamPluginIn,
    knowledge_source_view,
    not_offered,
)
from .plugins.templates import view_of
from .store.app_cards import VIEWS, AppCards, CardRow
from .store.connections import (
    DEFAULT_VALUE,
    ENDED_BY_ADMIN,
    FIXED_VALUE,
    PERSON_ORIGIN,
    PLUGIN_APP,
    Account,
    AppCredentialRow,
    CredentialChange,
    OwnSignIn,
    TokenRow,
    name_key,
    plugin_app,
    plugin_of,
    split_config,
)
from .store.modules import CardModule, Module, ModuleStore
from .store.secrets import SecretMeta
from .store.team_defaults import TeamDefaults

AccountState = Literal["connected", "not_signed_in", "expired", "refused", "revoked"]


class SettingChoice(Out):
    """One value the setting takes, in the system's words; `test_account` starts the Test account switch on."""

    # As the manifest types it, so the value sent back is the one the check compares.
    value: bool | int | float | str
    label: str
    hint: str = ""
    test_account: bool = False


class SettingOther(Out):
    """A host typed in place of a choice: the value is `value` with `{host}` replaced, and the host must end in one of
    `hosts`; a host ending in one of `test_account_hosts` starts the Test account switch on."""

    label: str
    hint: str = ""
    placeholder: str = ""
    value: str
    hosts: list[str]
    test_account_hosts: list[str] = Field(default_factory=list[str])


class PluginSetting(Out):
    name: str
    label: str
    default: str | None = None
    secret: bool = False
    # Each account keeps its own value (a sandbox signs in elsewhere), so the dialog asks for it per account.
    per_account: bool = False
    # Fixed by the install for every team (plugin_locked); shown, never typed.
    locked: bool = False
    # The only values it takes, and a host typed in place of one; none for a setting that takes any value.
    choices: list[SettingChoice] | None = None
    other: SettingOther | None = None
    # Held by the app credential the account signs in with (the app registration's), not by the account.
    credential: bool = False
    # Where a person sets it: config (the auth config's windows), connect (Connect and Add account), settings (the
    # app's Settings tab); null for the default place.
    asked: Literal["config", "connect", "settings"] | None = None


class Permission(Out):
    """One permission an app asks for: its id, as the system names it and a credential holds it, and what it lets Ops AI
    do, in plain words. A required one is always asked for."""

    id: str
    label: str
    required: bool = False


class SystemPlugin(Out):
    team_on: bool
    # Whether the install has Ops AI's own app for the plugin, so a team may sign in with no app of its own.
    platform_app: bool
    # The sign-in kinds the plugin offers, the first the default; a team's account keeps the one it chose first.
    kinds: list[str]
    sign_in: list[str]
    scopes: list[Permission]
    # The settings a team types, in the manifest's order; those read from the token at sign-in are left out.
    settings: list[PluginSetting]
    # The team's settings as a person may read them: a secret one never, even as its reference.
    values: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    # The sign-in kinds' fields the plugin fixes itself (how its key is sent), so a team is never asked for them.
    fixed: list[str]
    # The plugin's own names for its sign-in kinds and their fields, by kind id or field name.
    labels: dict[str, str] = Field(default_factory=dict[str, str])
    # The plugin's tools the team's version has, by operation name.
    tools: list[str] = Field(default_factory=list[str])
    # The version this team runs (with plugin_updates on), and whether the installed one differs from it.
    team_version: str | None = None
    update_available: bool = False


# Plugins are installed by the operator on the system, never from a screen, so no person here can put it back.
REMOVED = "This app isn't installed. Ask the person who runs Ops AI at your company to install it."


class CardCredential(Out):
    # The team's app credential's id (its page under Credentials); none on Ops AI's app.
    id: str | None = None
    name: str
    type: Literal["ops_ai", "own"]


class SignInCounts(Out):
    connected: int = 0
    expired: int = 0
    refused: int = 0


class SystemCard(Out):
    id: str
    kind: Literal["plugin", "connection", "module", "builtin"]
    name: str
    logo: str | None = None
    category: str | None = None
    description: str | None = None
    docs_url: str | None = None
    # Its tools for agents; one that only loads knowledge is not counted.
    tools_count: int
    # How many of a plugin's tools the team added, the ones agents may pick; the rest wait on the app's Tools tab.
    # None for an app without a catalog to add from (its tools are all its own).
    tools_added: int | None = None
    # Whether loading knowledge is all it does: it offers a knowledge source and has no tools for agents.
    knowledge_only: bool = False
    # The team's accounts of the app (its team account, sandbox and named ones), counted here for the card.
    accounts_count: int = 0
    auth_kind: str | None = None
    kind_label: str | None = None
    # The app's default account: the one a live call signs in with unless it names another.
    connection_id: str | None = None
    plugin_id: str | None = None
    # The app's sandbox account, which test runs use; none when it has none.
    sandbox_id: str | None = None
    module_ids: list[str]
    status: str | None = None
    # The default account's state: connected, not_signed_in, expired, refused or revoked; none for an app the
    # team has not turned on and a module with no account.
    state: AccountState | None = None
    may_manage: bool
    # Whether the install's own OAuth client signs this app in, so a team types no client id or secret.
    managed_client: bool = False
    plugin: SystemPlugin | None = None
    # A built-in app's console page, where it is managed (its knowledge bases, its mailboxes).
    href: str | None = None
    # The card's one state for the caller (AppState), worked out here so no screen derives it; with why when not
    # connected.
    app_state: AppState
    app_state_reason: str | None = None
    # Who acts next on it (app_states.AppGroup), so no list works it out again from the state.
    app_group: AppGroup
    # Whose OAuth app the card's account signs in with; none for an app that signs in without one.
    credential: CardCredential | None = None
    # Who signs in on the card's account: the team's login or each person.
    sign_in: Literal["team", "person"] | None = None
    # The caller's own sign-in on an app each person signs in to; None where the team's account always signs in.
    own_sign_in: Literal["connected", "expired", "none"] | None = None
    # The sign-in health on the Apps list: people's own sign-ins on the app counted by state; None outside the list.
    sign_ins: SignInCounts | None = None


# An app credential's status, from the last Test with my account (connections.service check_credential).
CHECKED = "credential_checked"


class AppViewCounts(Out):
    """How many of the searched and filtered cards each Apps tab holds."""

    all: int
    connected: int
    available: int


class SystemCardList(ListResult[SystemCard]):
    """A page of the team's app cards, with each tab's count."""

    view_counts: AppViewCounts


class AppPeopleList(LabelledListResult[AppPerson]):
    """A page of Apps > People, with the name of each app the `app` facet counts."""


class AppCredential(Out):
    """One OAuth client the team's apps sign in with: one of the team's own (app_credentials, made under Credentials)
    or Ops AI's app for an app whose accounts use it. Never its secret."""

    # The team's credential's id; `ops-ai:<app>` for Ops AI's app of one app.
    id: str
    name: str
    app: str
    app_name: str
    type: Literal["ops_ai", "own"]
    # The client id; none for Ops AI's app, which the install keeps.
    client_id: str | None = None
    permissions: list[Permission]
    # The team's accounts signing in with it.
    accounts: int
    status: CredentialStatus
    created: str | None = None
    created_by: str | None = None
    # The team it belongs to: a link to it opens in that team.
    team_id: str
    # The client secret's last four characters, so a person can tell which one it holds; none while it holds none
    # (or a short one).
    secret_ends: str | None = None
    holds_secret: bool = False


class CredentialAccount(Out):
    """An account signing in with an app credential, as its page lists it."""

    id: str
    name: str
    sandbox: bool = False
    state: AccountState
    status: str
    state_reason: str | None = None
    # Who signs in on it: the team's login or each person.
    sign_in: Literal["team", "person"]
    # When the team account last signed in; none before it has.
    connected_at: str | None = None


class CredentialField(Out):
    """A setting an auth config holds, as its New and Edit windows draw and check it: a plugin's setting `asked:
    config` (or one of its credential_settings), or a custom app's client field. The console builds its form schema
    from these, and the API checks a saved value against the same."""

    name: str
    label: str
    help: str | None = None
    # PEM text: a multi-line box and a file to read it from.
    pem: bool = False
    required: bool = False
    default: str | None = None
    # The values it takes, and a host typed in place of one: the same check the API runs on save.
    choices: list[SettingChoice] | None = None
    other: SettingOther | None = None


ConfigMode = Literal["default", "fixed"]


class ConfigField(CredentialField):
    """One sign-in value an auth config holds (a plugin's `asked: config` setting, such as Salesforce's sign-in
    address), as its row and details show it."""

    # What it holds; null when it leaves the value to each account, so Connect asks.
    value: str | None = None
    # default: Connect starts from it and a person may pick another; fixed: every account on the config signs in with
    # it. Null while it holds no value.
    mode: ConfigMode | None = None
    # The value as a person reads it: a choice's label, or the company host typed for it.
    shown: str | None = None


class AppCredentialDetail(AppCredential):
    accounts_list: list[CredentialAccount]
    # The address to register with the app's sign-in.
    redirect_uri: str | None = None
    updated: str | None = None
    # The registration's settings the credential holds, and every one it may hold, with its label.
    settings: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    # Each setting's mode, by name (ConfigField.mode); a value with no mode is fixed.
    modes: dict[str, ConfigMode] = Field(default_factory=dict[str, ConfigMode])
    fields: list[CredentialField] = Field(default_factory=list[CredentialField])


class AppCredentialChange(AppCredentialDetail):
    # How many accounts were marked to sign in again, since the client id, permissions or settings changed.
    sign_in_again: int


class ToolsAddIn(In):
    # The tools to add, by operation name (salesforce_query).
    tools: list[str] = Field(min_length=1, max_length=200)


class AppKindIn(In):
    # The sign-in kind every account of the custom app moves to (GET /v1/connection-kinds lists them).
    kind: str = Field(min_length=1, max_length=64)


class AppKindChanged(Out):
    # The accounts that must be set up and signed in again, by name.
    accounts: list[str]


class AppDeleted(Out):
    # The accounts deleted with it, by name; their secrets went with them.
    accounts: list[str]


class CredentialDeleted(Out):
    # How many accounts were moved off it, each to sign in again.
    moved: int


class AppCredentialPatchIn(In):
    """An edit of the team's own app credential: any of its name, client id, permissions and settings. Its secret is
    replaced on its own route."""

    name: Name | None = None
    client_id: str | None = Field(default=None, min_length=1, max_length=500)
    scopes: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(default=None, max_length=100)
    # One of `fields` each; an empty or null value removes it.
    settings: dict[str, Annotated[str, Field(max_length=16_000)] | None] | None = Field(default=None, max_length=20)
    # Each setting's mode, by name: default (Connect starts from it) or fixed (every account's). Left out, a value keeps
    # its mode, and a new one is fixed.
    modes: dict[str, ConfigMode] | None = Field(default=None, max_length=20)


class AppCredentialIn(In):
    """The team's own OAuth app for one of its apps (the New app credential window); no account needed."""

    # The app as the Apps page names it: `plugin:<id>` for an app from a plugin, the account's id for a custom app.
    app: str = Field(min_length=1, max_length=200)
    # What the auth configs list it as; left out, "<team> app", so it never reads as one of the app's accounts.
    name: Name | None = None
    client_id: str = Field(min_length=1, max_length=500)
    # Left out for a public client, or one that proves itself with a signed assertion (each account's signing pair).
    client_secret: str | None = Field(default=None, min_length=1, max_length=2000)
    # The permissions to ask for, among the app's own; left out, all of them. A plugin's required ones are always asked.
    scopes: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(default=None, max_length=100)
    # The settings its app registration holds (`fields` on its page): a Microsoft tenant, a custom app's addresses.
    settings: dict[str, Annotated[str, Field(max_length=16_000)] | None] | None = Field(default=None, max_length=20)
    # Each setting's mode, by name: default (Connect starts from it) or fixed (every account's), fixed when left out.
    modes: dict[str, ConfigMode] | None = Field(default=None, max_length=20)


class CredentialSecretIn(In):
    client_secret: str = Field(min_length=1, max_length=2000)


class ToolUser(Out):
    id: str
    name: str


class ToolUsedBy(Out):
    agents: list[ToolUser]
    workflows: list[ToolUser]


class AppTool(Out):
    name: str
    title: str
    access: str
    # Added to the team from the app's catalog: agents and workflows may pick it and the gateway runs it. Not added,
    # it is offered nowhere and its calls are refused.
    added: bool = True
    # Added, and needing a permission the team account has not granted yet: it is asked at the account's next sign-in.
    asked_at_sign_in: bool = False
    # The team's agents granted it and workflows with a step that calls it, from agents-service; none when this
    # service cannot ask (no agents-service wired) or agents-service did not answer.
    used_by: ToolUsedBy | None = None


class AppSkill(Out):
    kind: str
    id: str
    title: str


class AppMe(Out):
    """The caller's own sign-in on the app's account: Connect my account, or Connected as."""

    connected: bool
    account: str | None = None
    # How many of the app's accounts the caller signed in to themselves; a member's Accounts tab links them to Mine.
    sign_ins: int = 0


class AccountOwner(Out):
    """Whose sign-in a row is: the team's (`name` the team), an account each person signs in to (`each`, `name` the
    caller), or one person's own sign-in on a team account (`person`, `name` that person)."""

    kind: Literal["team", "each", "person"]
    name: str


# What the caller may do to an account on the app page, decided here so the console offers only these. make_default
# makes it the caller's own default among their sign-ins to the app's accounts; make_team_default the team's.
AccountAction = Literal[
    "rename",
    "sign_in",
    "reconnect",
    "make_default",
    "make_team_default",
    "disconnect",
    "delete",
    "move",
    "connect_mine",
]


class SignInValue(Out):
    """Where an account signs in and what its sign-in found, in the plugin's words: its sign-in address (`place`) and
    each value filled at sign-in (`found`), such as Salesforce's org address."""

    name: str
    label: str
    kind: Literal["place", "found"]
    value: str
    # As a person reads it: a choice's label, or the host of an address.
    shown: str


class IdentityEntry(Out):
    """One thing that tells an account apart from the app's others (an org's address, a server, who signed in), as
    plugins.host.account_identity builds it."""

    label: str
    value: str
    # As a person reads it: a choice's label, or the host of an address.
    shown: str


class AccountChoice(Out):
    """One account a step, an agent or a chat may name for an app's calls, with what tells it apart."""

    id: str
    name: str
    identity: list[IdentityEntry] = Field(default_factory=list[IdentityEntry])
    # The team's default: calls naming no account use it.
    default: bool = False
    sandbox: bool = False
    # One of the caller's own accounts (only with `mine`), which only their own chats use.
    own: bool = False
    # The app whose accounts these are, the key a step's or agent's `accounts` names it under: the app itself, or for
    # a package app the app it runs on. Optional so older readers keep parsing.
    app_id: str | None = None
    # For a package app, the objects of the package this account's last Test found missing; a picker shows the
    # account unavailable while any are, and the call is refused (PACKAGE_MISSING).
    missing_objects: list[str] = Field(default_factory=list[str])
    # Where it points, who signed in left out (plugins/host.py points_at); null when it names no place.
    points_at: str | None = None


class AppAccount(Out):
    """One row of the app's Accounts list: one of the team's accounts (the default is the one live calls use unless
    they name another, and a sandbox one is what test runs use), or one person's own sign-in on it (`kind` person)."""

    # The row's own key: the account id, and for a person's own sign-in the account and the person.
    row_id: str
    kind: Literal["team", "person"] = "team"
    # The account; a person's own sign-in is on this account.
    id: str
    name: str
    # The revision a rename or a move to another auth config is sent with.
    revision: int
    default: bool
    sandbox: bool
    status: str
    status_detail: str | None = None
    # The account's one state: its team sign-in's, or on an account only its owner signs in to, the caller's own.
    state: AccountState
    # Why it is refused or expired: the system's words, or the day the sign-in ended.
    state_reason: str | None = None
    owner: AccountOwner
    # Whose login its calls use: the team's (`team`) or each person's (`person`). Optional so older readers keep
    # parsing.
    sign_in: SignIn | None = None
    # How many people hold their own sign-in on this account: the "3 of 12" under "Each person signs in". Optional so
    # older readers keep parsing.
    people_signed_in: int | None = None
    # The auth config it signs in with (`AuthConfig.id`) and its name; null for a kind with no OAuth client.
    config_id: str | None = None
    config_name: str | None = None
    actions: list[AccountAction] = Field(default_factory=list[AccountAction])
    # Whether the caller has signed in to this account themselves; `account` is who signed in: the caller's own
    # sign-in on it, else the team's.
    mine: bool = False
    account: str | None = None
    # Among the caller's own sign-ins to the app's accounts, whether calls naming none use this one; null while they
    # hold one or none they could use, or on a sandbox account, since nothing is chosen.
    my_default: bool | None = None
    # The last test, run right after each sign-in: the caller's own on an account each person signs in to, else the
    # team account's. A failed one warns on the row; the account stays connected.
    test: AccountTest | None = None
    health: ConnectionHealth | None = None
    # Where it signs in and the org its sign-in landed in; empty for an app whose plugin names neither.
    sign_in_values: list[SignInValue] = Field(default_factory=list[SignInValue])
    # What tells it apart from the app's other accounts, shown under its name; optional so older readers keep parsing.
    identity: list[IdentityEntry] = Field(default_factory=list[IdentityEntry])
    # An earlier account of the app that points at the same place, by name: a warning, never a refusal, since a team
    # may keep a read-only and a write login to one org.
    same_place_as: str | None = None
    # Where it points, as shown: the first identity entry that is not who signed in; null when it names no place. Text
    # sent to a model reads this, never `identity`, so a person's email stays out of it.
    points_at: str | None = None


class ConfigPermission(Out):
    id: str
    label: str
    # Asked at the next sign-in: an added tool needs it and the team account has not granted it yet.
    asked_at_sign_in: bool = False


class AuthConfig(Out):
    """How the app's accounts sign in: Ops AI's own OAuth app, one the team made (an app credential), or, for a kind
    with no OAuth client, each account's own key; with the accounts signing in through it. Only the team's own is
    edited or deleted."""

    id: str
    name: str
    # ops_ai: Ops AI's own OAuth app; own: the team's app credential; account: each account holds its own key or token.
    type: Literal["ops_ai", "own", "account"]
    # The client id, to a person who manages the team's apps: on Ops AI's app the install's, which only the install
    # changes.
    client_id: str | None = None
    # A team admin reads the client secret's last four characters, never the secret.
    secret_ends: str | None = None
    # The config of the app's default account, which Connect opens on.
    default: bool
    # On Ops AI's app, only its sign-in values are edited; its client is the install's.
    can_edit: bool
    can_delete: bool
    # How many rows of the Accounts list sign in through it; the list itself is the page's `accounts`.
    account_count: int = 0
    # The sign-in values it holds (a plugin's `asked: config` settings): each with its value and mode, or none when it
    # leaves the value to Connect. On Ops AI's app, the team's own values.
    fields: list[ConfigField] = Field(default_factory=list[ConfigField])
    # Where its accounts sign in, when it holds that (the first of `fields` with a value); null when Connect asks.
    sign_in_place: str | None = None
    # What it asks for at sign-in: a plugin's permissions follow the tools the team added.
    permissions: list[ConfigPermission] = Field(default_factory=list[ConfigPermission])


class AppPage(Out):
    """One app's page, joined here: its card, its default account, the caller's own sign-in, how many people
    signed in, its auth configs with their accounts, its tools, the plugin's skills and the latest runs
    of its tools."""

    card: SystemCard
    connection: AccountDetail | None = None
    me: AppMe
    people_count: int
    # Every account of the app and each person's own sign-in on one: the one list of them.
    accounts: list[AppAccount] = Field(default_factory=list[AppAccount])
    # The app's auth configs, each with how many accounts sign in through it.
    auth_configs: list[AuthConfig] = Field(default_factory=list[AuthConfig])
    tools: list[AppTool]
    skills: list[AppSkill]
    usage: list[ToolCallRow]


def setting_offer(s: Setting) -> SettingOffer:
    """A setting's choices and typed host as the Connect window draws them; empty for one that takes any value."""
    out: SettingOffer = {}
    if s.choices:
        out["choices"] = [
            {"value": c.value, "label": c.label, "hint": c.hint, "testAccount": c.test_account} for c in s.choices
        ]
    if s.other is not None:
        o = s.other
        out["other"] = {
            "label": o.label, "hint": o.hint, "placeholder": o.placeholder, "value": o.value, "hosts": list(o.hosts),
            "testAccountHosts": list(o.test_account_hosts),
        }  # fmt: skip
    return out


def _built_in(app: BuiltInApp, module: Module | CardModule) -> list[str]:
    """The app's operations the module holds: all of them, or the ones the app names."""
    held = [o["name"] for o in module["operations"]]
    wanted = app["operations"]
    return [n for n in held if n in wanted]


# The card rows' shape (store/app_cards.py), in the stamp: rows built before a column was added are rebuilt.
CARD_ROWS = 3


class CardFacts(TypedDict):
    """What a card row holds of a card's state beyond its name (store/app_cards.py), the same for every caller."""

    state: str
    sign_in: str | None
    own_account: str | None
    connection_id: str | None
    due_at: datetime | None


class Apps:
    def __init__(
        self,
        connections: ConnectionService,
        modules: ModuleStore,
        plugins: PluginHost | None = None,
        calls: ModuleService | None = None,
        users: ToolUsers | None = None,
    ) -> None:
        self.connections = connections
        # Who uses each of an app's tools (agents-service), for the app page's Tools tab.
        self.users = users
        connections.account_users = users.accounts if users is not None else None
        self.modules = modules
        # The team's cards as rows, which GET /v1/apps pages (store/app_cards.py).
        self.app_cards = AppCards(modules.engine)
        self.plugins = plugins
        # A plugin's turn-on and accounts, when the install has plugins.
        self.plugin_accounts = PluginAccounts(plugins, connections) if plugins is not None else None
        if self.plugin_accounts is not None:
            connections.own_place = self.plugin_accounts.own_place
        # The call log, for an app's Usage tab; without it the page lists no runs.
        self.calls = calls
        # The team's write approval policies, for whether a connector's write is reviewed first; without them each
        # write follows its own flag.
        self.write_approvals: WriteApprovals | None = None

    async def states(self, tenant_id: str, conns: list[Account]) -> dict[str, tuple[str, str, str | None]]:
        """Each account's (state, status, why) from its team account's token, read in one query."""
        tokens = await self.connections.store.team_tokens(tenant_id, [str(c.id) for c in conns])
        now = self.connections.clock()
        out: dict[str, tuple[str, str, str | None]] = {}
        for c in conns:
            token = tokens.get(str(c.id))
            state = account_state(c, token, now)
            out[str(c.id)] = (state, shown_status(c, state, now), state_reason(c, token, state))
        return out

    async def cards(
        self,
        who: Caller,
        *,
        listed: bool = False,
        builtins: bool = True,
        person: str | None = None,
        only: set[str] | None = None,
        ensured: bool = False,
        facts: dict[str, CardFacts] | None = None,
        rights: str = "view",
    ) -> list[AppCard]:
        """Every app the team has; `listed`: only the Apps grid's (owner, 2026-11-01), the plugins and the apps a person
        added. A built-in app has its own menu, and an account made to hold a custom tool's address (origin "tool") or
        a module with none is reached from its tool, so neither is listed; their pages still answer. `builtins` keeps
        the built-in apps in a listed answer, for a picker where they belong (approvals: a mailbox reply). `only` keeps
        the cards it names, and reads just the accounts of the apps it names and the modules their cards count, so a
        page of the grid costs the same at any size. `ensured`: the caller wrote the team's defaults and the plugins'
        modules already. `facts` is filled with each card's team-level state facts, for its card row. `rights`
        `OWN` reads them for the person's own connectors, under the rule their own sign-ins take."""
        if self.plugins is not None and not ensured:
            # Before the defaults: it saves in its own transaction and would wait for the rows they write in this one.
            await self.plugins.ensure(who.tenant_id, self.connections.clock())
        if (builtins or not listed) and not ensured:
            # A team made before team.created reached this service has no defaults row, so the start-up catch-up never
            # finds it: listing its built-in apps provisions them, as a first tool lookup does.
            await ensure_defaults(
                self.modules, TeamDefaults(self.modules.engine), tenant_id=who.tenant_id, team_id=who.team.id,
                at=datetime.now(UTC),
            )  # fmt: skip
        team = who.team.id
        if only is None:
            conns = await self.connections.team_rows(who, action=rights)
            modules = await self.modules.card_modules(who.tenant_id, team)
        else:
            conns = await self.connections.team_rows(
                who, sorted(i for i in only if not i.startswith(("builtin:", "module:"))), action=rights
            )
            apps = [a for a in BUILT_IN if f"builtin:{a['id']}" in only]
            used = {u.id for c in conns for u in c.used_by or []}
            # A plugin's module counts only on the card of a plugin the install no longer holds, found by its
            # template slot.
            plugins = [i.removeprefix(PLUGIN_APP) for i in only if i.startswith(PLUGIN_APP)]
            chosen = (
                sorted(used),
                sorted([template_of(a) for a in apps] + [f"{TEMPLATE_PREFIX}{p}" for p in plugins]),
                sorted(str(a["module"]) for a in apps),
            )
            modules = await self.modules.card_modules(who.tenant_id, team, chosen=chosen)
        may = self.connections.may_manage(who)
        by_id = {str(c.id): c for c in conns}
        sandboxes: dict[str, str] = {}
        accounts = Counter(str(c.app_id) for c in conns)
        for c in conns:
            if c.sandbox:
                sandboxes.setdefault(str(c.app_id), str(c.id))
        states = await self.states(who.tenant_id, conns)
        ops = {str(m["id"]): len(m.get("operations") or []) for m in modules}
        cards: list[CardDraft] = []
        if self.plugins is not None:
            bindings = await self.plugins.bindings.of_team(who.tenant_id, team)
            for pid, plugin in sorted(self.plugins.plugins.items()):
                m = plugin.manifest
                b = bindings.get(pid)
                conn = by_id.get(str((b.connection_id if b else None) or ""))
                platform = self.connections.store.install_client(pid) is not None
                locked = self.plugins.locked_settings(pid)
                own = per_account(m)
                settings: list[CardSetting] = [
                    {
                        "name": k,
                        "label": s.title or k,
                        "default": None if s.default is None else str(s.default),
                        "secret": s.secret,
                        "perAccount": k in own,
                        "locked": k in locked,
                        **setting_offer(s),
                        "credential": k in m.config_settings,
                        "asked": s.asked,
                    }
                    for k, s in m.settings.items()
                    if not s.at_sign_in
                ]
                decl = (b.declarations if b else None) if self.plugins.versions else None
                tools, on = agent_tools(m), tools_added(m, b)
                cards.append(
                    {
                        "id": plugin_app(pid),
                        "kind": "plugin",
                        "name": m.title,
                        "logo": m.display.logo,
                        "category": m.display.category,
                        "description": m.display.description,
                        "docsUrl": m.display.docs_url,
                        "toolsCount": len(tools),
                        "toolsAdded": len(tools) if on is None else sum(t in on for t in tools),
                        "knowledgeOnly": bool(m.knowledge_sources) and not tools,
                        "accountsCount": accounts[plugin_app(pid)],
                        "authKind": m.connection.kinds[0],
                        "kindLabel": BY_ID[m.connection.kinds[0]].label if m.connection.kinds[0] in BY_ID else None,
                        "connectionId": conn.id if conn else None,
                        "pluginId": pid,
                        "sandboxId": sandboxes.get(plugin_app(pid)),
                        "moduleIds": [module_id_of(m)],
                        "status": states[str(conn.id)][1] if conn else None,
                        "state": states[str(conn.id)][0] if conn else None,
                        "mayManage": may,
                        "managedClient": platform,
                        "plugin": {
                            "teamOn": plugin_on_for_team(b),
                            "platformApp": platform,
                            "kinds": list(m.connection.kinds),
                            "signIn": list(m.connection.sign_in),
                            "scopes": [
                                {"id": sc.id, "label": sc.label or sc.id, "required": sc.required}
                                for sc in m.connection.scopes
                            ],
                            "settings": settings,
                            "values": self.plugin_accounts.team_values(
                                plugin, b, dict((conn.plugin_settings if conn else None) or {})
                            )
                            if self.plugin_accounts
                            else {},
                            "fixed": fixed_fields(m),
                            "labels": dict(m.connection.labels),
                            "tools": [m.operation(t) for t in tools_of(decl)]
                            if decl
                            else [m.operation(t.name) for t in m.tools],
                            "teamVersion": (b.version if b else None) if self.plugins.versions else None,
                            "updateAvailable": self.plugins.versions
                            and bool(b and b.digest)
                            and (b.digest if b else None) != self.plugins.installed_digest(plugin),
                        },
                    }
                )
            # A plugin the team turned on that the install no longer holds keeps its card, so the team sees why its
            # tools stopped instead of finding its account listed as a custom app.
            for pid, b in sorted(bindings.items()):
                if pid in self.plugins.plugins or not plugin_on_for_team(b):
                    continue
                conn = by_id.get(str(b.connection_id or ""))
                row = next((md for md in modules if plugin_id_of(md) == pid), None)
                cards.append(
                    {
                        "id": plugin_app(pid),
                        "kind": "plugin",
                        # The account the plugin made carries its title, which outlives the manifest.
                        "name": str(row["display_name"]) if row else str(conn.name) if conn else pid,
                        # The tools it listed, so the card and the Tools tab count the same ones.
                        "toolsCount": ops.get(str(row["id"]), 0) if row else 0,
                        "connectionId": conn.id if conn else None,
                        "pluginId": pid,
                        "moduleIds": [str(row["id"])] if row else [],
                        "mayManage": may,
                    }
                )
        for conn in conns:
            # A custom app is its first account; its other accounts and every plugin's are part of their app's card.
            if conn.app_id != conn.id or (listed and conn.origin == TOOL_ORIGIN):
                continue
            used = [u.id for u in conn.used_by or []]
            kind = BY_ID.get(str(conn.auth_kind))
            cards.append(
                {
                    "id": str(conn.id),
                    "kind": "connection",
                    "name": conn.name,
                    "category": conn.category,
                    "description": conn.description,
                    "docsUrl": conn.docs_url,
                    "toolsCount": sum(ops.get(u, 0) for u in used),
                    "accountsCount": accounts[str(conn.id)],
                    "authKind": conn.auth_kind,
                    "kindLabel": kind.label if kind else None,
                    "connectionId": conn.id,
                    "sandboxId": sandboxes.get(str(conn.id)),
                    "moduleIds": used,
                    "status": states[str(conn.id)][1],
                    "state": states[str(conn.id)][0],
                    "mayManage": may,
                    "managedClient": False,
                }
            )
        built: set[str] = set()
        for app in BUILT_IN:
            # The team's provisioned copy when it has one; else the module of the app's older name. A module
            # bound to an account is that app's: it is served by the system, not by the platform.
            own_modules = [m for m in modules if m.get("template_id") == template_of(app)]
            named = own_modules or [m for m in modules if m["name"] == app["module"] and not m.get("connection_id")]
            held = [(m, _built_in(app, m)) for m in named]
            held = [(m, names) for m, names in held if names]
            if not held:
                continue
            built |= {str(m["id"]) for m, _ in held}
            if listed and not builtins:
                continue
            cards.append(
                {
                    "id": f"builtin:{app['id']}",
                    "kind": "builtin",
                    "name": app["name"],
                    "category": "Built in",
                    "description": app["description"],
                    "toolsCount": sum(len(names) for _, names in held),
                    "kindLabel": "No sign-in",
                    "moduleIds": [str(m["id"]) for m, _ in held],
                    "status": "connected",
                    "state": CONNECTED,
                    "mayManage": may,
                    "managedClient": False,
                    "href": app["href"],
                }
            )
        for m in modules:
            if m.get("connection_id") or str(m.get("template_id") or "").startswith("plugin:") or str(m["id"]) in built:
                continue
            if listed:
                continue
            cards.append(
                {
                    "id": f"module:{m['id']}",
                    "kind": "module",
                    "name": m["display_name"],
                    "description": m.get("description") or None,
                    "toolsCount": ops.get(str(m["id"]), 0),
                    "moduleIds": [str(m["id"])],
                    "mayManage": may,
                    "managedClient": False,
                }
            )
        if only is not None:
            cards = [c for c in cards if c["id"] in only]
        if listed:
            # A content pack (templates only) has no tools and no sign-in, so it is no app a person connects: the Apps
            # list leaves it out, and its templates are reached where templates are. Website reading is part of the
            # product, so it is no app either.
            cards = [c for c in cards if not self._is_pack(c) and not self._always_on(c)]
        stated = await self._app_states(who, cards, by_id, person, facts)
        return sorted(stated, key=lambda c: str(c["name"]).lower())

    def _offering_knowledge(self) -> list[str]:
        """The card ids of the installed apps a knowledge base can read."""
        installed = self.plugins.plugins.values() if self.plugins is not None else ()
        return [plugin_app(p.manifest.id) for p in installed if p.manifest.knowledge_sources]

    def cards_stamp(self) -> str:
        """What the team's card rows depend on beyond its own writes: the installed plugins' names and categories, the
        built-in apps, the defaults version, Ops AI's OAuth clients and the rows' shape. A new install or release with
        another set rebuilds every team's rows."""
        plugins = (
            [
                # Whether it is a pack or always on decides whether the list holds it at all.
                (
                    pid,
                    p.manifest.title,
                    p.manifest.display.category,
                    not p.manifest.endpoint,
                    self.plugins.always_on(p),
                )
                for pid, p in sorted(self.plugins.plugins.items())
            ]
            if self.plugins is not None
            else []
        )
        built = [(a["id"], a["name"]) for a in BUILT_IN]
        # Ops AI's own OAuth clients decide whether a plugin's app has an auth config (`_configured`), so a new set
        # changes states. CARD_ROWS names the rows' shape: a release that adds to it rebuilds every team's rows.
        clients = sorted(self.connections.store.install_clients)
        held = json.dumps([plugins, built, DEFAULTS_VERSION, clients, CARD_ROWS], sort_keys=True, default=str)
        return hashlib.sha256(held.encode()).hexdigest()

    async def page(
        self, who: Caller, q: ListQuery, *, builtins: bool, person: str | None
    ) -> tuple[ListPage, dict[str, int]]:
        """One page of the team's cards, chosen, searched, filtered and counted in SQL over its card rows (rebuilt
        first when stale), then each card on the page built in full; and each tab's count (`viewCounts`)."""
        view = (q.filters.get("view") or ["all"])[-1]
        if view not in VIEWS:
            raise ValidationFailed(f"There is no view {view!r}: ask for one of {', '.join(VIEWS)}.")
        if self.plugins is not None:
            # Before the defaults, as in `cards`.
            await self.plugins.ensure(who.tenant_id, self.connections.clock())
        await ensure_defaults(
            self.modules, TeamDefaults(self.modules.engine), tenant_id=who.tenant_id, team_id=who.team.id,
            at=datetime.now(UTC),
        )  # fmt: skip
        stamp = self.cards_stamp()
        among = self._offering_knowledge() if q.filters.get("offers") else None
        tenant, team = who.tenant_id, who.team.id
        now = self.connections.clock()
        # The page reads each card's state for the caller: their own sign-in where each person signs in (_app_states).
        mine = person or own_key(who)
        is_person = person is not None or who.principal is None or who.principal.kind == "person"
        # Stale rows are rebuilt in the request's transaction (the route takes Tx), under the lock `claim` holds until
        # it commits: the rows must be written from sources read under that lock, and a write that clears the stamp
        # meanwhile waits for it. A steady-state list takes no lock and writes nothing. A page naming a card that is
        # gone (a source changed by a write that does not clear the stamp) is rebuilt and read again, so the page's
        # rows and its total always agree.
        stale = not await self.app_cards.current(tenant, team, stamp, now) and await self.app_cards.claim(
            tenant, team, stamp, now
        )
        while True:
            # Built in full once when stale: the rows are written from it and the page's cards are taken from it.
            facts: dict[str, CardFacts] = {}
            every = (
                await self.cards(who, listed=True, builtins=True, person=person, ensured=True, facts=facts)
                if stale
                else []
            )
            if stale:
                rows = [
                    CardRow(
                        id=str(c["id"]), kind=str(c["kind"]), name=str(c["name"]), category=c.get("category"),
                        **facts[str(c["id"])],
                    )
                    for c in every
                ]  # fmt: skip
                await self.app_cards.rebuild(tenant, team, rows, stamp=stamp)
            page, counts = await self.app_cards.page(
                tenant, team, q, builtins=builtins, person=mine, is_person=is_person, among=among
            )
            ids = [str(r["id"]) for r in page["data"]]
            if not stale:
                every = await self.cards(
                    who, listed=True, builtins=builtins, person=person, only=set(ids), ensured=True
                )
            built = {c["id"]: c for c in every}
            if stale or all(i in built for i in ids):
                break
            await self.app_cards.claim(tenant, team, stamp, now)
            stale = True
        health = await self.connections.store.sign_in_counts(tenant, team, ids, now)
        states = ("connected", "expired", "refused")
        data = [
            SystemCard.model_validate(
                {**built[i], "signIns": dict(zip(states, health.get(i, (0, 0, 0)), strict=True))}
            ).model_dump(by_alias=True)
            for i in ids
        ]
        return {**page, "data": data}, counts

    async def _app_states(
        self,
        who: Caller,
        cards: list[CardDraft],
        by_id: dict[str, Account],
        person: str | None,
        facts: dict[str, CardFacts] | None = None,
    ) -> list[AppCard]:
        """Each card's appState, appStateReason and credential, from the default account's team token and the own
        sign-ins of the caller, or of `person` when a service asks for one (acting for them), read once for every
        card."""
        ids = [str(i) for c in cards if (i := c.get("connectionId"))]
        store = self.connections.store
        team_tokens = await store.team_tokens(who.tenant_id, ids)
        # The team's auth configs, each with whether its client secret is held, read once and only when a card signs
        # in through an OAuth client: an account signs in only through one of these or Ops AI's app where the install
        # has one.
        wanted = any(
            c["kind"] == "plugin"
            and c.get("plugin")
            and c.get("pluginId")
            and _oauth_kind(
                (acct.auth_kind if (acct := by_id.get(str(c.get("connectionId") or ""))) else None) or c.get("authKind")
            )
            for c in cards
        )
        held = (
            {r.name for r in await self.connections.secrets.store.listed(who.tenant_id, who.team.id)}
            if wanted
            else set[str]()
        )
        creds = [
            (c, bool(c.secret_name) and str(c.secret_name) in held)
            for c in (await store.team_credentials(who.tenant_id, who.team.id) if wanted else [])
        ]
        now = self.connections.clock()
        mine = person or own_key(who)
        # A person's card is their own state; a service asking for nobody reads the team's.
        is_person = person is not None or who.principal is None or who.principal.kind == "person"
        may = self.connections.may_manage(who)
        own: dict[str, OwnSignIn] = {}
        # Only an account each person signs in to has own sign-ins to read.
        personal = [i for i in ids if ((i in by_id and by_id[i].sign_in) or "team") != "team"]
        for t in await store.own_sign_ins(who.tenant_id, mine, personal):
            own.setdefault(str(t.connection_id), t)
        stated: list[AppCard] = []
        for c in cards:
            conn = by_id.get(str(c.get("connectionId") or ""))
            token = team_tokens.get(str(conn.id)) if conn else None
            mine_row = own.get(str(conn.id)) if conn else None
            configured = self._configured(c, conn, creds)
            pack = self._is_pack(c)
            state, reason = app_state(c, conn, token, mine_row, configured=configured, person=is_person, pack=pack)
            if facts is not None:
                # The state as the team sees it, and the account whose own sign-in decides it for a person: the one
                # app_state waits on for a person with none (store/app_cards.py reads theirs in the page's query).
                waits = app_state(c, conn, token, None, configured=configured, person=True, pack=pack)
                ends = token.expires_at if token is not None else None
                # A team token that ends with no refresh token turns the state to expired then, with no write.
                lapses = token is not None and token.refused_at is None and not token.renews
                facts[str(c["id"])] = CardFacts(
                    state=app_state(c, conn, token, None, configured=configured, pack=pack)[0],
                    sign_in=(conn.sign_in or "team") if conn else None,
                    own_account=str(conn.id) if conn and waits == ("needs_sign_in", CONNECT_OWN) else None,
                    connection_id=str(default_account) if (default_account := c.get("connectionId")) else None,
                    due_at=ends if lapses and ends is not None and ends > now else None,
                )
            sign_in = (conn.sign_in or "team") if conn else "team"
            theirs = sign_in == "person" or (sign_in == "person_or_team" and is_person)
            stated.append(
                {
                    **c,
                    "appState": state,
                    "appStateReason": reason,
                    "appGroup": app_group(state, own_sign_in=theirs),
                    # Which auth config the account signs in through is for whoever manages the team's apps.
                    "credential": card_credential(conn, with_id=may),
                    "signIn": (conn.sign_in or "team") if conn else None,
                    # The caller's (or `person`'s) own sign-in on an app each person signs in to: connected, expired
                    # or none.
                    "ownSignIn": (
                        None
                        if not conn or (conn.sign_in or "team") == "team"
                        else "none"
                        if mine_row is None
                        else "expired"
                        if mine_row.refused_at is not None
                        else "connected"
                    ),
                }
            )
        return stated

    def _always_on(self, card: CardDraft) -> bool:
        held = self.plugins.plugins.get(str(card.get("pluginId"))) if self.plugins is not None else None
        return self.plugins is not None and held is not None and self.plugins.always_on(held)

    def _is_pack(self, card: CardDraft) -> bool:
        """Whether a plugin card is a template pack: no endpoint and no app it runs on, so it reaches no system and
        turning it on makes no account (PluginAccounts.switch)."""
        if self.plugins is None or card["kind"] != "plugin":
            return False
        held = self.plugins.plugins.get(str(card.get("pluginId")))
        return held is not None and not held.manifest.endpoint and held.manifest.connection.runs_on is None

    def _configured(self, card: CardDraft, conn: Account | None, creds: list[tuple[AppCredentialRow, bool]]) -> str:
        """Whether a plugin's app has an auth config to sign in with: ok, other (on, and the one its default account
        signs in with is gone or lost its secret, while the team has another to sign in again through) or none. Ops
        AI's app counts where the install has one. A sign-in through the browser exchanges a code with the client
        secret, so there a config without its secret does not count; a client-credentials config may sign an
        assertion instead. An app whose sign-in takes no OAuth client, and a custom app (its account holds its own),
        is always ok."""
        pid = card.get("pluginId")
        offered_plugin = card.get("plugin")
        if card["kind"] != "plugin" or not offered_plugin or not pid:
            return "ok"
        kind = _oauth_kind(conn.auth_kind if conn else card.get("authKind"))
        if kind is None:
            return "ok"
        usable = [c for c, holds in creds if c.app_id == card["id"] and (holds or not kind.signs_in)]
        installed = self.connections.store.install_client(str(pid)) is not None
        any_usable = installed or bool(usable)
        offered_on = bool(offered_plugin["teamOn"])
        if conn is None or not offered_on:
            return "ok" if any_usable else "none"
        held = any(c.id == str(conn.credential_id) for c in usable) if conn.credential_id else installed
        return "ok" if held else "other" if any_usable else "none"

    async def card(self, who: Caller, app_id: str) -> AppCard:
        found = next((c for c in await self.cards(who) if c["id"] == app_id), None)
        if found is None:
            raise NotFound(f"App {app_id}")
        return found

    async def page_card(self, who: Caller, app_id: str) -> AppCard:
        """The card an app's page reads: the team's, or for a plugin the install does not hold, which this team never
        had on, one that says so, as a removed plugin's does, rather than answering as if the address were wrong. Only
        the page reads it; every other route answers 404 for an app the team does not have."""
        try:
            return await self.card(who, app_id)
        except NotFound:
            pid = plugin_of(app_id)
            if not pid or self.plugins is None or pid in self.plugins.plugins:
                raise
        return {
            "id": app_id,
            "kind": "plugin",
            "name": pid,
            "toolsCount": 0,
            "connectionId": None,
            "pluginId": pid,
            "moduleIds": [],
            "mayManage": self.connections.may_manage(who),
            "managedClient": False,
            "appState": "not_installed",
            "appStateReason": REMOVED,
            "appGroup": "gone",
            "credential": None,
            "signIn": None,
            "ownSignIn": None,
        }

    async def add_custom(self, who: Caller, i: NewAppIn) -> AccountView:
        """A custom app, as its first account: by name, or an MCP server by its address."""
        if i.server_url is not None:
            return await self.connections.connect_mcp(who, cast(McpAppBody, i.model_dump()))
        return await self.connections.create(who, cast(NewAccountBody, i.model_dump()))

    async def delete_app(self, who: Caller, app_id: str) -> NamesRow:
        """Deletes an app from the team: every account of it and their secrets, and a plugin's app is turned off (the
        plugin stays installed for other teams). While a tool points at any of its accounts the delete is refused,
        naming the tools (with their ids, so each is linked) and the accounts it would take, since the tool's next call
        would fail; nothing is deleted."""
        self.connections.check(who, "manage")
        accounts = await self.connections.store.accounts(who.tenant_id, who.team.id, app_id)
        if not accounts:
            raise NotFound(f"App {app_id}")
        names = [str(a.account_name or a.name) for a in accounts]
        users = [u for a in accounts for u in a.used_by or []]
        tools = list({u.id: u for u in users}.values())
        if tools:
            listed = ", ".join(t.name for t in tools)
            raise Conflict(
                f"{names[0]} is used by {listed}. Remove those tools first, then delete the app.",
                code="app_in_use",
                details={"tools": [{"id": t.id, "name": t.name} for t in tools], "accounts": names},
            )
        # The first account is the app's own row: it goes last, so a failure part way leaves the app listed.
        for a in reversed(accounts):
            await self.connections.delete(who, str(a.id))
        if plugin_of(app_id) is not None and self.plugin_accounts is not None:
            await self.plugin_accounts.switch(who, app_id, TeamPluginIn(enabled=False))
        return {"accounts": names}

    async def add_tools(self, who: Caller, app_id: str, tools: list[str]) -> list[ToolRow]:
        """Adds some of a plugin app's tools to the team: someone who manages the team's apps. Added tools are the
        ones agents may pick and the gateway runs; the answer is each added tool, saying when its permission is asked
        at the next sign-in."""
        return await self._change_tools(who, app_id, tools, add=True)

    async def remove_tool(self, who: Caller, app_id: str, tool: str) -> ToolRow:
        """Removes one of a plugin app's tools from the team: agents are no longer offered it and calls are refused."""
        return (await self._change_tools(who, app_id, [tool], add=False))[0]

    async def _change_tools(self, who: Caller, app_id: str, tools: list[str], *, add: bool) -> list[ToolRow]:
        pid = plugin_of(app_id)
        plugin = self.plugins.plugins.get(pid) if self.plugins is not None and pid else None
        if plugin is None or self.plugins is None:
            raise ValidationFailed("Only a plugin's app has a catalog of tools; a custom app's tools are its own.")
        self.connections.check(who, "manage")
        m = plugin.manifest
        named = [next((t for t in m.tools if m.operation(t.name) == x), None) for x in tools]
        missing = [x for x, t in zip(tools, named, strict=True) if t is None]
        if missing:
            raise NotFound(f"Tool {missing[0]}")
        if not add and (loading := next((t for t in named if t and loads_knowledge(m, t.name)), None)):
            raise ValidationFailed(
                f"{loading.title or name_in_words(loading.name)} loads knowledge from {m.title}. No agent is offered "
                f"it, so there is nothing to take out; turn {m.title} off to stop it.",
                code="loads_knowledge",
            )
        b = await self.plugins.bindings.get(who.tenant_id, who.team.id, m.id)
        if b is None:
            raise ValidationFailed(f"Turn {m.title} on for the team first.", code="app_off")
        held = b.tools_on
        now = {t.name for t in m.tools} if held is None else set(held)
        picked = {t.name for t in named if t is not None}
        now = now | picked if add else now - picked
        await self.plugins.bindings.set_tools(who.tenant_id, who.team.id, m.id, sorted(now))
        granted = await self.granted(who, b.connection_id)
        return [
            {
                "name": m.operation(t.name),
                "title": t.title or name_in_words(t.name),
                "access": t.access,
                "added": add,
                "askedAtSignIn": add and not set(t.scopes) <= granted,
            }
            for t in named
            if t is not None
        ]

    async def granted(self, who: Caller, account: Any) -> set[str]:
        """The permissions the app's default account's team sign-in holds; none while it has not signed in."""
        if not account:
            return set()
        held = (await self.connections.store.team_tokens(who.tenant_id, [str(account)])).get(str(account))
        return set(cast(list[str], (held.scopes if held is not None else None) or []))

    async def change_kind(self, who: Caller, app_id: str, kind: str) -> NamesRow:
        """Moves every account of a custom app to another sign-in kind (`ConnectionService.change_kind`), naming the
        accounts that must be set up and signed in again."""
        if plugin_of(app_id) is not None:
            raise ValidationFailed("A plugin's app signs in the way its plugin says.", code="kind_fixed")
        self.connections.check(who, "manage")
        accounts = await self.connections.store.accounts(who.tenant_id, who.team.id, app_id)
        if not accounts:
            raise NotFound(f"App {app_id}")
        moved = [a for a in accounts if await self.connections.change_kind(who, str(a.id), kind)]
        return {"accounts": [str(a.account_name or a.name) for a in moved]}

    async def make_team_default(self, who: Caller, app_id: str, account_id: str) -> AccountView:
        """Makes an account the team's default of a plugin's app; a custom app's default is its first account."""
        if plugin_of(app_id) is None or self.plugin_accounts is None:
            raise NotFound(f"App {app_id}")
        await self.plugin_accounts.make_team_default(who, app_id, account_id)
        return await self.connections.detail(who, account_id)

    async def add_account(self, who: Caller, app_id: str, i: AccountIn) -> AccountView:
        """Another account of one of the team's apps: a plugin's from its definition, a custom app's with the app's
        sign-in kind and the kind's fields as given."""
        if plugin_of(app_id) is not None:
            if self.plugin_accounts is None:
                raise NotFound(f"App {app_id}")
            made = await self.plugin_accounts.add_account(who, app_id, i)
            return await self.connections.detail(who, made)
        app = await self.connections.account_of(who, app_id, app_id)
        kind = kind_of(str(app.auth_kind))
        plain = {k: v for k, v in i.credentials.items() if (f := kind.field(k)) is not None and not f.secret}
        secret = {k: v for k, v in i.credentials.items() if k not in plain}
        new: NewAccountBody = {
            "name": i.name,
            "app_id": app_id,
            "account_name": i.name,
            "sandbox": i.sandbox,
            "auth_kind": app.auth_kind,
            "sign_in": i.sign_in or app.sign_in or "team",
            "category": app.category,
            "description": app.description,
            "docs_url": app.docs_url,
        }
        made = await self.connections.create(who, new)
        if not plain and not secret:
            return made
        # The app's address is the account's unless the sandbox names its own.
        keys = {"baseUrl": dict(app.settings or {}).get("baseUrl"), **plain}
        changes: AccountChanges = {
            "revision": made["revision"],
            "settings": {k: v for k, v in keys.items() if v},
            "secret_values": secret,
        }
        return await self.connections.change(who, str(made["id"]), changes)


def _oauth_kind(name: object) -> Kind | None:
    """The sign-in kind `name` when it takes an OAuth client; None for any other."""
    kind = kind_of(str(name)) if name else None
    return None if kind is None or kind.field("clientId") is None else kind


# The reason a card gives when the caller's own sign-in is all it waits for: nothing before it stops the app.
CONNECT_OWN = "Connect your own account."


# What a person's card says once an admin ended their sign-in on Apps > People; they connect again to go on.
ENDED_BY_AN_ADMIN = "Ended by an admin"


def app_state(
    card: CardDraft,
    conn: Account | None,
    team_token: TokenRow | None,
    own: OwnSignIn | None,
    *,
    configured: str = "ok",
    person: bool = False,
    pack: bool = False,
) -> tuple[str, str | None]:
    """One card's state for the caller: signing in is what connects an account, and a failed test after it warns
    without disconnecting. On an app each person signs in to, it is the caller's own sign-in that counts; on one where
    each person signs in with the team's account for runs nobody started, a person's own sign-in counts too, since the
    calls they make never use the team's. `configured` (`Apps._configured`): ok, other (the account's auth config is
    gone or lost its secret, and the team has another) or none; `person`: whether the caller is a person (or a service
    acting for one); `pack`: a template pack, which has no account, so being on for the team is all it needs."""
    if card["kind"] in ("builtin", "module"):
        return "connected", None
    plugin = card.get("plugin")
    if pack and plugin is not None:
        return ("connected", None) if plugin["teamOn"] else ("off", None)
    # Only a plugin card the install no longer loads is drawn without its manifest's details.
    if card["kind"] == "plugin" and plugin is None:
        return "removed", REMOVED
    if conn is None or (plugin is not None and not plugin["teamOn"]) or not conn.settings:
        if configured != "none":
            return "off", None
        return "needs_auth_config", f"Add an auth config for {card['name']} first."
    if configured == "none":
        return "auth_config_broken", f"The auth config {card['name']} signs in with is gone or has no client secret."
    if configured == "other":
        return "needs_sign_in", "Its auth config is gone or has no client secret. Sign in again through another."
    sign_in = conn.sign_in or "team"
    if sign_in == "person" or (sign_in == "person_or_team" and person):
        if own is None:
            return "needs_sign_in", CONNECT_OWN
        if own.refused_at is not None and own.refused_reason == ENDED_BY_ADMIN:
            return "needs_sign_in", ENDED_BY_AN_ADMIN
        if own.refused_at is not None:
            return "needs_sign_in", "Your sign-in ended. Sign in again."
        test = an_object(t, "the sign-in's test") if (t := own.test) is not None else None
    else:
        if card.get("state") != CONNECTED:
            return "needs_sign_in", state_reason(conn, team_token, str(card.get("state"))) or "Sign in the team login."
        test = team_test(conn, team_token)
    if test is not None and test.get("status") == "failed":
        return "test_failed", str(test.get("message") or "The test after the sign-in failed.")
    return "connected", None


def card_credential(conn: Account | None, *, with_id: bool = True) -> CardCredentialRow | None:
    """Whose OAuth app the card's account signs in with, as the Credentials page names it; the config's id only
    `with_id` (to whoever manages the team's apps)."""
    if conn is None or kind_of(str(conn.auth_kind)).field("clientId") is None:
        return None
    name = str(conn.account_name or conn.name)
    own = not conn.platform_app
    held = conn.credential_id if own and with_id else None
    return {"id": held, "name": name, "type": "own" if own else "ops_ai"}


OPS_AI = "ops-ai:"
# A custom app credential's own fields beside its settings: the client id and permissions are edited as such.
CREDENTIAL_OWN = ("clientId", "scopes")


def credential_secret(credential_id: str) -> str:
    """The team secret's name holding an app credential's client secret."""
    return f"APP_{credential_id.upper()}_CLIENT_SECRET"


def _status(checks: list[tuple[datetime, JsonValue]]) -> CredentialStatus:
    """The last Test with my account of any account on the credential: working, failing, or not tested."""
    detail = max(checks, key=lambda c: c[0])[1] if checks else None
    said = str(detail.get("status") or "") if isinstance(detail, dict) else ""
    return "working" if said == "ok" else "failing" if said == "failed" else "not_tested"


# A credential (None for Ops AI's app), its app's card and the accounts signing in with it.
Held = tuple[AppCredentialRow | None, AppCard, list[Account]]


@dataclass
class _Reads:
    """What the credential rows of one answer read once, not once a row: each account's last Test with my account, and
    each team's listed secrets as they are first asked for. A list then costs the same statements at 5 credentials as
    at 50."""

    checks: dict[str, tuple[datetime, JsonValue]]
    # By team: its secrets as listed, with the ends read for the client secrets named in this answer.
    listed: dict[str, list[SecretMeta]] = field(default_factory=dict[str, list[SecretMeta]])


async def _reads(apps: Apps, who: Caller, held: list[Held]) -> _Reads:
    rows = await apps.connections.store.newest(who.tenant_id, [str(a.id) for _, _, xs in held for a in xs], CHECKED)
    reads = _Reads({account: (at, detail) for account, at, detail in rows})
    named: dict[str, set[str]] = {}
    for cred, _, _ in held:
        if cred is not None and cred.secret_name:
            named.setdefault(cred.team_id, set()).add(cred.secret_name)
    resolver = apps.connections.secrets
    for team, names in named.items():
        listed = await resolver.store.listed(who.tenant_id, team)
        unread = sorted(r.name for r in listed if r.name in names and r.ends is None)
        ends = await resolver.ends_named(who.tenant_id, team, unread)
        reads.listed[team] = [r.model_copy(update={"ends": ends[r.name]}) if r.name in ends else r for r in listed]
    return reads


async def _row(
    apps: Apps,
    who: Caller,
    cred: AppCredentialRow | None,
    card: AppCard,
    accounts: list[Account],
    *,
    reads: _Reads,
) -> CredentialRow:
    """One credential's row: the team's own (`cred`) or, with none, Ops AI's app of `card`'s app."""
    plugin = _plugin(apps, card)
    scopes = str((cred.scopes if cred else None) or "").split()
    if not scopes and plugin is not None:
        scopes = [sc.id for sc in plugin.manifest.connection.scopes]
    checks = [reads.checks[str(a.id)] for a in accounts if str(a.id) in reads.checks]
    own = cred is not None
    offered = {sc.id: sc for sc in plugin.manifest.connection.scopes} if plugin is not None else {}
    secret = await _secret_row(apps, who, cred, reads)
    return {
        "teamId": cred.team_id if cred else who.team.id,
        "secretEnds": secret.ends if secret else None,
        "holdsSecret": secret is not None,
        "id": cred.id if cred else f"{OPS_AI}{card['id']}",
        "name": cred.name if cred else "Ops AI's app",
        "app": str(card["id"]),
        "appName": str(card["name"]),
        "type": "own" if own else "ops_ai",
        "clientId": cred.client_id if cred else _install_client(apps, card),
        "permissions": [
            {
                "id": sc,
                "label": offered[sc].label if sc in offered else sc,
                "required": sc in offered and offered[sc].required,
            }
            for sc in scopes
        ],
        "accounts": len(accounts),
        "status": _status(checks),
        "created": cred.created_at.isoformat() if cred else None,
        "createdBy": cred.created_by if cred else None,
    }


async def _secret_row(
    apps: Apps, who: Caller, cred: AppCredentialRow | None, reads: _Reads | None = None
) -> SecretMeta | None:
    """The team secret holding a credential's client secret, as listed (never its value); None while it holds none.
    With `reads`, each team's secrets are listed once for the whole answer."""
    if cred is None or not cred.secret_name:
        return None
    name, team = cred.secret_name, cred.team_id
    if reads is not None and team in reads.listed:
        return next((r for r in reads.listed[team] if r.name == name), None)
    rows = await apps.connections.secrets.store.listed(who.tenant_id, team)
    row = next((r for r in rows if r.name == name), None)
    if row is not None and row.ends is None:
        row = row.model_copy(update={"ends": await apps.connections.secrets.ends_of(who.tenant_id, team, name)})
    return row


def _install_client(apps: Apps, card: AppCard) -> str | None:
    """The client id of Ops AI's own app for a plugin's app, as the install set it; None for any other app."""
    pid = card.get("pluginId")
    found = apps.connections.store.install_client(str(pid)) if pid else None
    return found.id if found else None


def config_fields(apps: Apps, card: AppCard, values: Json | None, modes: Json | None) -> list[ConfigFieldRow]:
    """Each sign-in value a plugin's auth config may hold, with what this config holds: its value and mode, and how a
    person reads it. Empty for an app no plugin serves."""
    plugin = _plugin(apps, card)
    if plugin is None:
        return []
    m = plugin.manifest
    fixed, defaults = split_config(values, modes)
    out: list[ConfigFieldRow] = []
    for k in m.config_settings:
        s = m.settings[k]
        value = fixed.get(k, defaults.get(k))
        held = value not in (None, "")
        out.append(
            {
                **config_field(s, k),
                "value": str(value) if held else None,
                "mode": (FIXED_VALUE if k in fixed else DEFAULT_VALUE) if held else None,
                "shown": shown_value(s, value) if held else None,
            }
        )
    return out


def _plugin(apps: Apps, card: AppCard) -> Plugin | None:
    return apps.plugins.plugins.get(str(card.get("pluginId"))) if apps.plugins and card.get("pluginId") else None


def _signs_in_with_client(conn: Account) -> bool:
    return kind_of(str(conn.auth_kind)).field("clientId") is not None


async def add_app_credential(apps: Apps, who: Caller, i: AppCredentialIn) -> CredentialDetailRow:
    """The team's own OAuth client for one of its apps, with no account: its secret is sealed as the team's, marked
    as the credential's, and an account picks the credential when it is connected (credentialId)."""
    apps.connections.check(who, "manage", what="auth configs")
    card = await apps.card(who, i.app)
    if card["kind"] not in ("plugin", "connection"):
        raise ValidationFailed(f"{card['name']} signs in with no OAuth app.", code="no_app_credential")
    plugin = _plugin(apps, card)
    scopes = i.scopes
    app: Account | None = None
    if plugin is not None:
        kinds = [kind_of(k) for k in plugin.manifest.connection.kinds]
        if not any(k.field("clientId") is not None for k in kinds):
            raise ValidationFailed(f"{card['name']} signs in with no OAuth app.", code="no_app_credential")
        # Left out, every permission the plugin offers.
        scopes = _offered_scopes(
            card, plugin, scopes if scopes is not None else [sc.id for sc in plugin.manifest.connection.scopes]
        )
    else:
        app = await apps.connections.account_of(who, str(card["id"]), str(card.get("connectionId")))
        if not _signs_in_with_client(app):
            raise ValidationFailed(f"{card['name']} signs in with no OAuth app.", code="no_app_credential")
    given = _checked_registration(apps, card, credential_fields(apps, card, app), dict(i.settings or {}))
    registration = {k: v for k, v in given.items() if v not in (None, "")}
    modes = _checked_modes(card, registration, dict(i.modes or {}))
    now = apps.connections.clock()
    made = f"cred_{uuid.uuid4().hex[:12]}"
    secret = credential_secret(made) if i.client_secret else None
    if secret and not await apps.connections.secrets.create(
        who.tenant_id, who.team.id, secret, str(i.client_secret), actor=who.name, at=now, credential_id=made
    ):
        raise Conflict("Try again; that credential id was just taken.")
    await apps.connections.store.add_credential(
        {
            "tenant_id": who.tenant_id,
            "id": made,
            "team_id": who.team.id,
            "app_id": str(card["id"]),
            "name": (i.name or "").strip() or f"{who.team.name} app",
            "client_id": i.client_id.strip(),
            "scopes": " ".join(scopes) if scopes is not None else None,
            "secret_name": secret,
            "settings": {**registration} or None,
            "setting_modes": {**modes} or None,
            "created_by": who.name,
            "created_at": now,
            "updated_by": who.name,
            "updated_at": now,
        }
    )
    return await app_credential(apps, who, made)


def config_field(s: Setting, name: str) -> ConfigFieldRow:
    """One auth config setting of a plugin's as its windows draw and check it."""
    default = None if s.default is None else str(s.default)
    return {"name": name, "label": s.title or name, "required": default is None, "default": default, **setting_offer(s)}


def credential_fields(apps: Apps, card: AppCard, app: Account | None) -> list[ConfigFieldRow]:
    """The settings an app's credential may hold: a plugin's credential_settings, with their titles, or, for a custom
    app, its sign-in kind's own client fields (`app` is its first account), never a secret, the client id or the
    permissions, which have their own places."""
    plugin = _plugin(apps, card)
    if plugin is not None:
        m = plugin.manifest
        return [config_field(m.settings[k], k) for k in m.config_settings]
    if app is None:
        return []
    kind = kind_of(str(app.auth_kind))
    return [_client_field(f) for f in kind.fields if not f.secret and f.name not in CREDENTIAL_OWN]


def _client_field(f: KindField) -> ConfigFieldRow:
    """A sign-in kind's own client field as the credential windows draw it: its name and label, and its help and PEM
    flag where it has them."""
    row: ConfigFieldRow = {"name": f.name, "label": f.label}
    if f.help:
        row["help"] = f.help
    if f.pem:
        row["pem"] = True
    return row


async def _custom_app(apps: Apps, who: Caller, card: AppCard) -> Account | None:
    connection_id = card.get("connectionId")
    if card["kind"] != "connection" or not connection_id:
        return None
    return await apps.connections.account_of(who, str(card["id"]), str(connection_id))


def _checked_registration(
    apps: Apps, card: AppCard, fields: list[ConfigFieldRow], given: dict[str, str | None]
) -> dict[str, str | None]:
    """A credential's settings as given, each one it may hold; a plugin's setting with choices takes only those."""
    names = {f["name"] for f in fields}
    plugin = _plugin(apps, card)
    for k, v in given.items():
        if k not in names:
            allowed = ", ".join(sorted(names)) or "none"
            raise ValidationFailed(
                f"{k} is not a setting {card['name']}'s app credential holds ({allowed}).",
                code="credential_setting_unknown",
                details={"field": f"settings.{k}"},
            )
        setting = plugin.manifest.settings.get(k) if plugin is not None else None
        if setting is not None and v not in (None, "") and not offered(setting, v):
            raise ValidationFailed(
                not_offered(str(card["name"]), setting, v),
                code="setting_not_offered",
                details={"field": f"settings.{k}"},
            )
    return given


def _checked_modes(card: AppCard, values: Mapping[str, JsonValue], modes: Mapping[str, JsonValue]) -> dict[str, str]:
    """A config's modes after a save, one for each value it holds; a mode for a value it does not hold is refused."""
    unset = sorted(set(modes) - set(values))
    if unset:
        raise ValidationFailed(
            f"{unset[0]} has no value on this auth config, so it cannot be a default or fixed.",
            code="mode_without_value",
            details={"field": f"modes.{unset[0]}"},
        )
    return {k: str(v) for k, v in modes.items()}


def _offered_scopes(card: AppCard, plugin: Plugin | None, scopes: list[str]) -> list[str]:
    """The permissions to ask for, among a plugin's own with its required ones always in; a custom app's as given."""
    if plugin is None:
        return list(dict.fromkeys(scopes))
    offered = plugin.manifest.connection.scopes
    unknown = sorted(set(scopes) - {sc.id for sc in offered})
    if unknown:
        raise ValidationFailed(f"{card['name']} asks for no {', '.join(unknown)}.", details={"field": "scopes"})
    return [sc.id for sc in offered if sc.required or sc.id in scopes]


async def edit_app_credential(
    apps: Apps, who: Caller, credential_id: str, i: AppCredentialPatchIn
) -> CredentialChangeRow:
    """Edits the team's own app credential. A new client id, other permissions or other settings make every account
    signing in with it sign in again (their sign-ins were issued to the registration as it was): each is marked so,
    and the answer says how many. A plugin account's sign-in addresses are written again from the new settings."""
    apps.connections.check(who, "manage", what="auth configs")
    if credential_id.startswith(OPS_AI):
        return await _edit_ops_ai_config(apps, who, credential_id, i)
    store = apps.connections.store
    cred = await store.credential(who.tenant_id, credential_id)
    if cred is None or cred.team_id != who.team.id:
        raise NotFound(f"App credential {credential_id}")
    card = await apps.card(who, cred.app_id)
    plugin = _plugin(apps, card)
    values: CredentialChange = {}
    before = (dict(cred.settings or {}), dict(cred.setting_modes or {}))
    if i.name is not None:
        if not i.name.strip():
            raise ValidationFailed("Name the app credential.", details={"field": "name"})
        values["name"] = i.name.strip()
    if i.client_id is not None and i.client_id.strip() != cred.client_id:
        values["client_id"] = i.client_id.strip()
    if i.scopes is not None:
        scopes = " ".join(_offered_scopes(card, plugin, i.scopes))
        if scopes != str(cred.scopes or ""):
            values["scopes"] = scopes
    if i.settings is not None or i.modes is not None:
        fields = credential_fields(apps, card, await _custom_app(apps, who, card))
        after = _config_after(apps, card, fields, before, i)
        if after[0] != before[0]:
            values["settings"] = after[0] or None
        if after[1] != before[1]:
            values["setting_modes"] = {**after[1]} or None
    if values:
        await store.change_credential(who.tenant_id, credential_id, values, actor=who.name, at=apps.connections.clock())
    # A new client or permissions, or another fixed value, was not what the accounts' sign-ins were issued for; a
    # default changes only where the next account starts.
    was, now = (
        split_config(*before)[0],
        split_config(values.get("settings", before[0]), values.get("setting_modes", before[1]))[0],
    )
    changed = bool({"client_id", "scopes"} & values.keys()) or was != now
    accounts = await store.credential_accounts(who.tenant_id, [credential_id]) if changed or values else []
    for account in accounts:
        # A value that stops being fixed stays where the account signs in until the account picks another.
        kept = {k: v for k, v in was.items() if k not in now and k not in dict(account.plugin_settings or {})}
        if kept:
            await store.set_plugin_settings(who.tenant_id, str(account.id), kept)
    accounts = accounts if changed else []
    why = f"{values.get('name') or cred.name} changed, so this account signs in again."
    for account in accounts:
        if plugin is not None and was != now and apps.plugin_accounts is not None:
            await apps.plugin_accounts.rewrite_addresses(who, plugin, str(account.id))
        await apps.connections.sign_in_again(who, str(account.id), why)
    return {**await app_credential(apps, who, credential_id), "signInAgain": len(accounts)}


def _config_after(
    apps: Apps,
    card: AppCard,
    fields: list[ConfigFieldRow],
    held: tuple[Mapping[str, JsonValue], Mapping[str, JsonValue]],
    i: AppCredentialPatchIn,
) -> tuple[Json, dict[str, str]]:
    """A config's values and modes after an edit: the given values over those held (an empty one removes it), and the
    given modes over those held, for the values it still holds."""
    values, modes = held
    given = _checked_registration(apps, card, fields, i.settings or {})
    after: Json = {k: v for k, v in {**values, **given}.items() if v not in (None, "")}
    names = {f["name"] for f in fields}
    unknown = sorted(set(i.modes or {}) - names)
    if unknown:
        raise ValidationFailed(
            f"{unknown[0]} is not a setting {card['name']}'s auth config holds.",
            code="credential_setting_unknown",
            details={"field": f"modes.{unknown[0]}"},
        )
    wanted = {k: v for k, v in {**modes, **(i.modes or {})}.items() if k in after}
    _checked_modes(card, after, dict(i.modes or {}))
    return after, {k: str(v) for k, v in wanted.items()}


async def _edit_ops_ai_config(
    apps: Apps, who: Caller, credential_id: str, i: AppCredentialPatchIn
) -> CredentialChangeRow:
    """Saves the team's sign-in values on Ops AI's app of a plugin (its `asked: config` settings) and their modes, on
    the team's binding of the plugin. The client, its secret and permissions are the install's and never change here.
    Every account of the team on Ops AI's app takes a new fixed value and signs in again; a default changes only where
    the next Connect starts."""
    card = await apps.card(who, credential_id.removeprefix(OPS_AI))
    plugin = _plugin(apps, card)
    if plugin is None or apps.plugin_accounts is None or not _install_client(apps, card):
        raise NotFound(f"App credential {credential_id}")
    if i.name is not None or i.client_id is not None or i.scopes is not None:
        raise ValidationFailed(
            "Ops AI's app is the install's: its name, client and permissions are not changed here, only where it signs "
            "in.",
            code="ops_ai_app",
        )
    b = await apps.plugin_accounts.start_binding(who, plugin)
    before = (dict((b.config_settings if b else None) or {}), dict((b.setting_modes if b else None) or {}))
    after = _config_after(apps, card, credential_fields(apps, card, None), before, i)
    if after != before:
        await apps.plugin_accounts.host.bindings.set_config(
            who.tenant_id, who.team.id, plugin.manifest.id, after[0], after[1], by=who.name
        )
    was, now = split_config(*before)[0], split_config(*after)[0]
    accounts = (
        [a for a in await apps.connections.team_rows(who) if a.app_id == card["id"] and a.platform_app]
        if was != now
        else []
    )
    why = f"Where {OPS_AI_APP} signs in to {card['name']} changed, so this account signs in again."
    for account in accounts:
        await apps.plugin_accounts.rewrite_addresses(who, plugin, str(account.id))
        await apps.connections.sign_in_again(who, str(account.id), why)
    return {**await app_credential(apps, who, credential_id), "signInAgain": len(accounts)}


async def remove_app_credential(
    apps: Apps, who: Caller, credential_id: str, move_to: str | None, *, move: bool
) -> MovedRow:
    """Deletes the team's own app credential with its client secret. While accounts sign in with it, the delete is
    refused naming them, unless `move` says where they go: another of the team's credentials of the same app
    (`move_to`), or Ops AI's app (`move_to` none, where the install has one). Moved accounts sign in again."""
    apps.connections.check(who, "manage", what="auth configs")
    if credential_id.startswith(OPS_AI):
        raise ValidationFailed("Ops AI's app is the install's; it is not deleted here.", code="ops_ai_app")
    store = apps.connections.store
    cred = await store.credential(who.tenant_id, credential_id)
    if cred is None or cred.team_id != who.team.id:
        raise NotFound(f"App credential {credential_id}")
    accounts = await store.credential_accounts(who.tenant_id, [credential_id])
    names = [str(a.account_name or a.name) for a in accounts]
    if accounts and not move:
        raise Conflict(
            f"{plural_accounts(len(accounts))} sign in with {cred.name}: {', '.join(names)}. Move them to another "
            "app credential first, then delete it.",
            code="credential_in_use",
            details={"accounts": [{"id": str(a.id), "name": n} for a, n in zip(accounts, names, strict=True)]},
        )
    if move_to == credential_id:
        raise ValidationFailed("Move the accounts to another app credential.", details={"field": "moveTo"})
    card = await apps.card(who, cred.app_id)
    plugin = _plugin(apps, card)
    why = f"{cred.name} was deleted, so this account signs in again."
    for account in accounts:
        if plugin is not None and apps.plugin_accounts is not None:
            await apps.plugin_accounts.move_to_credential(who, plugin, str(account.id), move_to)
        else:
            if move_to is None:
                raise ValidationFailed(
                    f"{card['name']} has no app of Ops AI's; move its accounts to another app credential.",
                    code="client_missing",
                    details={"field": "moveTo"},
                )
            fresh = await apps.connections.detail(who, str(account.id))
            await apps.connections.change(
                who, str(account.id), {"revision": fresh["revision"], "credential_id": move_to}
            )
        await apps.connections.sign_in_again(who, str(account.id), why)
    if cred.secret_name:
        now = apps.connections.clock()
        await apps.connections.secrets.delete(who.tenant_id, who.team.id, cred.secret_name, actor=who.name, at=now)
    await store.delete_credential(who.tenant_id, credential_id)
    return {"moved": len(accounts)}


def plural_accounts(n: int) -> str:
    return "1 account" if n == 1 else f"{n} accounts"


async def replace_credential_secret(apps: Apps, who: Caller, credential_id: str, secret: str) -> CredentialDetailRow:
    """A new client secret for the team's own app credential, sealed as the team's; the client id, permissions and
    every account on it stay, and the next sign-in of each uses it. Ops AI's app is the install's, never changed
    here."""
    apps.connections.check(who, "manage", what="auth configs")
    store = apps.connections.store
    cred = await store.credential(who.tenant_id, credential_id)
    if cred is None or cred.team_id != who.team.id:
        raise NotFound(f"App credential {credential_id}")
    now = apps.connections.clock()
    if apps.plugins is not None:
        # Before the secret is written: the answer's card would call it after, and it would wait for this request.
        await apps.plugins.ensure(who.tenant_id, now)
    name = str(cred.secret_name or credential_secret(credential_id))
    resolver = apps.connections.secrets
    if await resolver.rotate(who.tenant_id, who.team.id, name, secret, actor=who.name, at=now) is None:
        await resolver.create(
            who.tenant_id, who.team.id, name, secret, actor=who.name, at=now, credential_id=credential_id
        )
    await store.touch_credential(who.tenant_id, credential_id, actor=who.name, at=now, secret_name=name)
    return await app_credential(apps, who, credential_id)


async def _credentials(apps: Apps, who: Caller) -> list[Held]:
    """Each of the team's credentials with its app's card and its accounts, then Ops AI's app of each app whose
    accounts sign in with it; an app no longer listed is left out."""
    apps.connections.check(who, "manage", what="auth configs")
    store = apps.connections.store
    cards = {str(c["id"]): c for c in await apps.cards(who)}
    creds = await store.team_credentials(who.tenant_id, who.team.id)
    on = await store.credential_accounts(who.tenant_id, [c.id for c in creds])
    out: list[Held] = []
    for cred in creds:
        card = cards.get(cred.app_id)
        if card is not None:
            out.append((cred, card, [a for a in on if a.credential_id == cred.id]))
    platform: dict[str, list[Account]] = {}
    for conn in await apps.connections.team_rows(who):
        if conn.platform_app and _signs_in_with_client(conn):
            platform.setdefault(str(conn.app_id), []).append(conn)
    out += [(None, cards[app], accounts) for app, accounts in platform.items() if app in cards]
    return out


async def app_credentials(apps: Apps, who: Caller, app: str | None = None) -> list[CredentialRow]:
    """The team's app credentials and Ops AI's app of each app using it, of one app when `app` is given: only a person
    who manages the team's apps reads them, and no secret is read."""
    held = [x for x in await _credentials(apps, who) if app is None or x[1]["id"] == app]
    reads = await _reads(apps, who, held)
    return [await _row(apps, who, cred, card, accounts, reads=reads) for cred, card, accounts in held]


async def app_credential(apps: Apps, who: Caller, credential_id: str) -> CredentialDetailRow:
    """One credential's page: its row, and each account signing in with it with its state, joined here."""
    found = next(
        (x for x in await _credentials(apps, who) if (x[0].id if x[0] else f"{OPS_AI}{x[1]['id']}") == credential_id),
        None,
    )
    if found is None and credential_id.startswith(OPS_AI):
        # Ops AI's app of a plugin no account signs in with yet: the team may still set where it signs in.
        card = await apps.card(who, credential_id.removeprefix(OPS_AI))
        if _install_client(apps, card):
            found = (None, card, list[Account]())
    if found is None:
        raise NotFound(f"App credential {credential_id}")
    cred, card, accounts = found
    states = await apps.states(who.tenant_id, accounts)
    tokens = await apps.connections.store.team_tokens(who.tenant_id, [str(a.id) for a in accounts])
    listed: list[CredentialAccountRow] = []
    for a in accounts:
        state, status, why = states[str(a.id)]
        held = tokens.get(str(a.id))
        at = held.refreshed_at if held is not None else None
        listed.append(
            {
                "id": str(a.id),
                "name": str(a.account_name or a.name),
                "sandbox": bool(a.sandbox),
                "state": state,
                "status": status,
                "stateReason": why,
                "signIn": a.sign_in or "team",
                "connectedAt": at.isoformat() if at else None,
            }
        )
    kinds = apps.connections.kinds()
    fields = credential_fields(apps, card, await _custom_app(apps, who, card))
    values, modes = await _config_of(apps, who, card, cred)
    return {
        **await _row(apps, who, cred, card, accounts, reads=await _reads(apps, who, [found])),
        "accountsList": listed,
        "redirectUri": cast(str | None, kinds.get("redirectUri")),
        "updated": cred.updated_at.isoformat() if cred else None,
        "settings": values,
        "modes": _modes_of(values, modes),
        "fields": fields,
    }


async def _config_of(apps: Apps, who: Caller, card: AppCard, cred: AppCredentialRow | None) -> tuple[Json, Json]:
    """A config's values and modes as held: the team credential's, or the team's on Ops AI's app (its binding)."""
    if cred is not None:
        return dict(cred.settings or {}), dict(cred.setting_modes or {})
    plugin = _plugin(apps, card)
    if plugin is None or apps.plugins is None:
        return {}, {}
    b = await apps.plugins.bindings.get(who.tenant_id, who.team.id, plugin.manifest.id)
    return dict((b.config_settings if b else None) or {}), dict((b.setting_modes if b else None) or {})


def _modes_of(values: Mapping[str, JsonValue], modes: Mapping[str, JsonValue]) -> dict[str, str]:
    """Each held value's mode; a value with none is fixed."""
    fixed, defaults = split_config(values, modes)
    return {**dict.fromkeys(fixed, FIXED_VALUE), **dict.fromkeys(defaults, DEFAULT_VALUE)}


async def app_tools(apps: Apps, who: Caller, card: AppCard) -> list[CardToolRow]:
    """An app's tools for agents as the team holds them (none that only loads knowledge): name, title, access, whether
    the team added it, whether its permission is still to be asked at the next sign-in, and whether a call waits for
    approval by its own flag (`waits`; a team policy may make more writes wait)."""
    tools: list[CardToolRow] = []
    app = next((a for a in BUILT_IN if f"builtin:{a['id']}" == card["id"]), None)
    # The tools the team added, for a plugin's app; every tool of any other app is the team's.
    switched = _plugin(apps, card)
    on_ops = (
        tools_added(
            switched.manifest, await apps.plugins.bindings.get(who.tenant_id, who.team.id, switched.manifest.id)
        )
        if switched is not None and apps.plugins is not None
        else None
    )
    granted = await apps.granted(who, card.get("connectionId")) if on_ops is not None else set[str]()
    for module_id in card["moduleIds"]:
        module = await apps.modules.get(who.tenant_id, module_id)
        if module is None:
            continue
        mine_ops = set(_built_in(app, module)) if app else None
        for op in module["operations"]:
            name = op["name"]
            if mine_ops is not None and name not in mine_ops:
                continue
            if apps.plugins is not None and apps.plugins.loads_knowledge(module, name):
                continue
            title = tool_title(module, name, apps.plugins.title_of if apps.plugins else None)
            added = on_ops is None or name in on_ops
            needs = set(op["scopes"])
            asked = on_ops is not None and added and not needs <= granted
            tools.append(
                {
                    "name": name,
                    "title": title or name_in_words(name),
                    "access": str(op["access"]),
                    "added": added,
                    "askedAtSignIn": asked,
                    "waits": tool_waits(str(op["access"]), tool_mode(op)),
                    "setting": tool_mode(op),
                    "settingRole": op.get("reviewer_role"),
                    "moduleId": module_id,
                }
            )
    return tools


async def app_page(apps: Apps, who: Caller, app_id: str) -> AppPageRow:
    """An app's page as one answer: a card of the caller's team only, so another team's app is not found. Every read
    is one transaction; who uses each tool is asked of agents-service after it ends, so no connection is held while it
    answers."""
    async with isolation.request_transaction():
        card = await apps.page_card(who, app_id)
        connection_id = card.get("connectionId")
        detail = await apps.connections.detail(who, str(connection_id)) if connection_id else None
        mine = own_key(who)
        signed = [p for p in (detail["people"] if detail else []) if p["personId"] == mine]
        people = (
            {p.person_id for p in await apps.connections.store.people(who.tenant_id, str(connection_id))}
            if connection_id
            else set[str]()
        )
        # The page's Tools tab shows neither a tool's own approval flag nor its module.
        tools: list[ToolRow] = [
            {"name": t["name"], "title": t["title"], "access": t["access"], "added": t["added"],
             "askedAtSignIn": t["askedAtSignIn"]}
            for t in await app_tools(apps, who, card)
        ]  # fmt: skip
        usage: list[CallRowJson] = []
        if apps.calls is not None and card["moduleIds"]:
            # The latest calls name their callers, so they come only to whoever reads the call log (activity.view);
            # anyone else gets the page without them.
            try:
                ran = await apps.calls.executions(
                    who,
                    ListParams(page_size=20),
                    counted=False,
                    tool=None,
                    module_ids=list(card["moduleIds"]),
                    thread_id=None,
                    decision=None,
                )
                usage = list(ran["data"])
            except Forbidden:
                usage = []
        skills: list[SkillRow] = []
        plugin = _plugin(apps, card)
        if plugin is not None:
            skills = [
                {"kind": t.kind, "id": t.id, "title": cast(str, view_of(plugin, t)["title"])}
                for t in plugin.manifest.templates
            ]
        accounts = await _accounts(apps, who, card)
        page: AppPageRow = {
            "card": card,
            "connection": detail,
            "me": {
                "connected": bool(signed),
                "account": signed[0].get("account") if signed else None,
                "signIns": len(signed),
            },
            "peopleCount": len(people),
            "accounts": accounts,
            # Auth configs are for whoever manages the team's apps (builders and admins): anyone else gets none.
            "authConfigs": await _auth_configs(apps, who, card, accounts) if apps.connections.may_manage(who) else [],
            "tools": tools,
            "skills": skills,
            "usage": usage,
        }
    if apps.users is not None and tools:
        try:
            uses = await apps.users.of(who.tenant_id, who.team.id, [t["name"] for t in tools])
        except ServiceUnavailable:
            # The page still answers; each tool's Used by then reads as not known, never as nobody.
            uses = None
        if uses is not None:
            for t in tools:
                found = uses.get(t["name"], [])
                t["usedBy"] = {
                    "agents": [{"id": u["id"], "name": u["name"]} for u in found if u["kind"] == "agent"],
                    "workflows": [{"id": u["id"], "name": u["name"]} for u in found if u["kind"] == "workflow"],
                }
    return page


async def account_choices(
    apps: Apps, who: Caller, app_id: str, *, usable: bool, name: str | None, mine: bool
) -> list[AccountChoiceRow]:
    """The accounts of an app a call may name, read by the step and agent pickers, a chat's picker and the publish
    check (agents-service asks here rather than matching names itself). `usable`: the team's live accounts only, the
    ones a workflow step or an agent may name (a step's run may act for nobody, and a test run takes the test account
    by itself). `mine` adds the caller's own accounts, which their own chats may name. `name` keeps the one so named,
    compared as calls compare it (trimmed, case-folded)."""
    store = apps.connections.store
    pid = plugin_of(app_id)
    plugin = apps.plugins.plugins.get(pid) if apps.plugins and pid else None
    package: str | None = None
    if plugin is not None and plugin.manifest.connection.runs_on:
        # A package app has no accounts: it lists those of the app it runs on, each marked where it is missing.
        package, pid = plugin.manifest.id, plugin.manifest.connection.runs_on
        plugin = apps.plugins.plugins.get(pid) if apps.plugins else None
        app_id = plugin_app(pid)
    found = await store.accounts(who.tenant_id, who.team.id, app_id)
    # A plugin app exists by its plugin, whether or not the team signed in to it yet: it lists no accounts. Any other
    # app id is a connection's, and names nothing when the team holds none.
    if (pid is None and not found) or (pid is not None and plugin is None):
        raise NotFound(f"App {app_id}")
    b = await apps.plugins.bindings.get(who.tenant_id, who.team.id, pid) if apps.plugins and pid else None
    default = str((b.connection_id if b else None) or "") if pid else app_id
    own_ids = {
        str(t.connection_id) for t in await store.own_sign_ins(who.tenant_id, own_key(who), [str(a.id) for a in found])
    }
    tokens = await store.team_tokens(who.tenant_id, [str(a.id) for a in found])
    wanted = name_key(name) if name else None
    out: list[AccountChoiceRow] = []
    for a in found:
        aid, own = str(a.id), a.origin == PERSON_ORIGIN
        if (own and not (mine and aid in own_ids)) or (usable and a.sandbox):
            continue
        if wanted is not None and name_key(a.account_name) != wanted:
            continue
        signed = held.account if (held := tokens.get(aid)) is not None else None
        manifest = plugin.manifest if plugin else None
        identity = account_identity(manifest, own_and_registration(a), signed, "" if plugin else connection_base(a))
        out.append(
            {
                "id": aid,
                "name": str(a.account_name or a.name),
                "identity": identity,
                "default": aid == default,
                "sandbox": bool(a.sandbox),
                "own": own,
                "app_id": app_id,
                "missing_objects": missing_objects(a, package) if package else [],
            }
        )
    return out


async def _accounts(apps: Apps, who: Caller, card: AppCard) -> list[AccountRowOnPage]:
    """The app's accounts for the page, the default (the binding's, or a custom app's first) first, each with its one
    state, whose sign-in it is, its auth config and what the caller may do to it."""
    connection_id = card.get("connectionId")
    if card["kind"] not in ("plugin", "connection") or not connection_id:
        return []
    default = str(connection_id)
    store = apps.connections.store
    found = await store.accounts(who.tenant_id, who.team.id, str(card["id"]))
    stored = sorted(found, key=lambda a: str(a.id) != default)
    states = await apps.states(who.tenant_id, stored)
    team_tokens = await store.team_tokens(who.tenant_id, [str(a.id) for a in stored])
    mine = own_key(who)
    ids = [str(a.id) for a in stored]
    signed = {str(t.connection_id): t for t in await store.own_sign_ins(who.tenant_id, mine, ids)}
    people_rows = await store.sign_ins(who.tenant_id, ids)
    people_on: dict[str, set[str]] = {}
    for t in people_rows:
        people_on.setdefault(t.connection_id, set()).add(t.person_id)
    may = apps.connections.may_manage(who)
    now = apps.connections.clock()
    sandboxes = {str(a.id) for a in stored if a.sandbox}
    # The caller's default among their own sign-ins, as the call-time pick reads them.
    own_rows = sorted(
        (t for t in signed.values() if str(t.connection_id) not in sandboxes), key=lambda t: str(t.connection_id)
    )
    own_rows.sort(key=lambda t: t.refreshed_at, reverse=True)
    # With two or more, a call asks which until the caller saves one, so only a saved default is named here.
    several = len([t for t in own_rows if t.refused_at is None]) > 1
    pick = next((t for t in own_rows if t.pinned and t.refused_at is None), None) if several else None
    card_plugin = card.get("plugin")
    platform = bool(card_plugin["platformApp"]) if card_plugin else False
    creds = await store.team_credentials(who.tenant_id, who.team.id, str(card["id"]))
    configs = len(creds) + int(platform)
    plugin = _plugin(apps, card)
    config_names = {c.id: c.name for c in creds} | {f"{OPS_AI}{card['id']}": OPS_AI_APP}
    # An app the install no longer loads keeps its accounts for the record only: nothing signs in or changes them.
    removed = card["kind"] == "plugin" and card.get("plugin") is None
    out: list[AccountRowOnPage] = []
    places: dict[tuple[str, ...], str] = {}
    for a in stored:
        aid = str(a.id)
        if not may and a.origin == PERSON_ORIGIN:
            # One person's own second account is theirs to see on Connectors > Mine, never a row of the team's list.
            continue
        state, status, why = states[aid]
        sign_in = a.sign_in or "team"
        own = signed.get(aid)
        alone = sign_in == "person"
        if alone and own is not None:
            # Only its owner signs in to it, so its state is that sign-in's, never a team token it has none of. The
            # own_sign_ins read carries no expiry, refresh token or refusal reason, so this reads refused or
            # connected, with no reason.
            state, why = person_state(own.refused_at, None, False, now), None
        is_default = aid == default
        connected = state == "connected"
        mine_alone = alone and own is not None
        actions: list[str] = []
        if may or mine_alone:
            actions += ["rename"] if may else []
            actions.append("reconnect" if state != "not_signed_in" else "sign_in")
            if connected:
                actions.append("disconnect")
            if may:
                actions += ["delete"] + (["move"] if configs > 1 else [])
        if may and not is_default and not a.sandbox and card["kind"] == "plugin":
            actions.append("make_team_default")
        # Offered on any of the caller's own sign-ins that is not already their saved default, including before
        # they have saved one: that is the moment a call asks which account to use.
        if aid not in sandboxes and (pick is None or str(pick.connection_id) != aid) and own is not None:
            actions.append("make_default")
        # A person signs in with their own account only where the account lets each person do so beside the team's.
        if sign_in == "person_or_team" and own is None:
            actions.append("connect_mine")
        config = str(a.credential_id) if a.credential_id else (f"{OPS_AI}{card['id']}" if a.platform_app else None)
        out.append(
            {
                "rowId": aid,
                "kind": "team",
                "id": aid,
                "name": a.account_name or a.name,
                "revision": int(a.revision),
                "default": is_default,
                "sandbox": bool(a.sandbox),
                "state": state,
                "status": status,
                "statusDetail": a.status_detail,
                "stateReason": why,
                # Each person signs in to it with their own account, so it is no one person's, whoever made it.
                "owner": {"kind": "each", "name": who.name} if alone else {"kind": "team", "name": who.team.name},
                "signIn": sign_in,
                "peopleSignedIn": len(people_on.get(aid, set[str]())),
                # Which auth config an account signs in through is shown only to whoever manages the team's apps.
                "configId": config if may else None,
                "configName": config_names.get(config) if config and may else None,
                "actions": actions,
                "mine": own is not None,
                # Who signed in: the team's sign-in; on an account each person signs in to, the caller's own. A
                # person's own sign-in on a team account is its own row below.
                "account": (own.account if own else None)
                if alone
                else (team.account if (team := team_tokens.get(aid)) is not None else None),
                "myDefault": None
                if not several or aid in sandboxes
                else pick is not None and str(pick.connection_id) == aid,
                # On an account each person signs in to, the caller's own sign-in's test; else the team account's.
                "test": own.test if own is not None and alone else team_test(a, team_tokens.get(aid)),
                "health": a.health,
                "signInValues": sign_in_values(plugin.manifest, own_and_registration(a)) if plugin else [],
            }
        )
        row = out[-1]
        row["identity"] = account_identity(
            plugin.manifest if plugin else None,
            own_and_registration(a),
            str(row["account"]) if row.get("account") else None,
            "" if plugin else connection_base(a),
        )
        place = same_place(row["identity"])
        row["samePlaceAs"] = places.get(place) if place else None
        row["pointsAt"] = points_at(row["identity"])
        if place:
            places.setdefault(place, str(row["name"]))
    # Each person's own sign-in on a team account is a row of its own, under that account's auth config. A person who
    # may not manage the team's apps sees only their own; the team's account row stays above for everyone.
    teams = {str(r["id"]): r for r in out}
    for t in people_rows:
        aid, pid = t.connection_id, t.person_id
        if aid not in teams or teams[aid].get("owner", {}).get("kind") != "team":
            continue
        if not may:
            # A member's own sign-ins are on Connectors > Mine; the team's list shows the team's accounts (the page's
            # `me.signIns` counts theirs).
            continue
        row = teams[aid]
        state = person_state(t.refused_at, t.expires_at, t.renews, now)
        actions = (["reconnect"] + (["disconnect"] if state == "connected" else [])) if pid == mine else []
        out.append(
            {
                **row,
                "rowId": f"{aid}:{pid}",
                "kind": "person",
                "name": str(t.person_name or t.account or "A person"),
                "default": False,
                "state": state,
                "stateReason": None,
                "owner": {"kind": "person", "name": str(t.person_name or t.account or "a person")},
                "actions": actions,
                "mine": pid == mine,
                "account": t.account,
                "myDefault": None,
                "test": t.test,
            }
        )
    if removed:
        # Read-only, with one state: no action, and no test result from when the app was installed.
        return [{**r, "actions": [], "test": None, "health": None, "stateReason": None} for r in out]
    return out


async def _auth_configs(
    apps: Apps, who: Caller, card: AppCard, accounts: list[AccountRowOnPage]
) -> list[AuthConfigRow]:
    """The app's auth configs, each with the accounts signing in through it: Ops AI's own app where the install has
    one, then the team's own, oldest first. Only a team admin edits or deletes the team's own; a kind that signs in
    with no OAuth client has none."""
    card_plugin = card.get("plugin")
    store = apps.connections.store
    may = apps.connections.may_manage(who)
    configs: list[AuthConfigBase] = []
    if card_plugin and card_plugin["platformApp"]:
        values, modes = await _config_of(apps, who, card, None)
        fields = config_fields(apps, card, values, modes)
        configs.append(
            {
                "id": f"{OPS_AI}{card['id']}",
                "name": OPS_AI_APP,
                "type": "ops_ai",
                "clientId": _install_client(apps, card) if may else None,
                # Only its sign-in values are the team's to change.
                "canEdit": may and bool(fields),
                "canDelete": False,
                "fields": fields,
            }
        )
    for cred in await store.team_credentials(who.tenant_id, who.team.id, str(card["id"])):
        secret = await _secret_row(apps, who, cred) if may else None
        configs.append(
            {
                "id": cred.id,
                "name": cred.name,
                "type": "own",
                "clientId": cred.client_id if may else None,
                "secretEnds": secret.ends if secret else None,
                "canEdit": may,
                "canDelete": may,
                "fields": config_fields(apps, card, cred.settings, cred.setting_modes),
            }
        )
    if any(not a.get("configId") for a in accounts):
        # Each account holds its own key or token, so the accounts sit under the kind they sign in with.
        configs.append(
            {
                "id": "",
                "name": str(card.get("kindLabel") or "Keys"),
                "type": "account",
                "canEdit": False,
                "canDelete": False,
            }
        )
    default = next((a.get("configId") or "" for a in accounts if a["default"]), None)
    if default is None:
        default = configs[0]["id"] if configs else None
    asked = await _permissions(apps, who, card)
    return [
        {
            **c,
            "default": c["id"] == default,
            "accountCount": sum(1 for a in accounts if (a.get("configId") or "") == c["id"]),
            "signInPlace": _place_of(c),
            "permissions": asked if c["type"] != "account" else [],
        }
        for c in configs
    ]


def _place_of(config: AuthConfigBase) -> str | None:
    """Where a config's accounts sign in: its first sign-in value, or None when it leaves that to Connect."""
    return next((str(v) for f in config.get("fields") or [] if (v := f.get("value"))), None)


async def _permissions(apps: Apps, who: Caller, card: AppCard) -> list[ConfigPermissionRow]:
    """What a plugin app's sign-in asks for: its required permissions and those of the tools its team added,
    each marked when the team account has not granted it yet. Empty for a custom app."""
    plugin = _plugin(apps, card)
    if plugin is None or apps.plugins is None:
        return []
    m = plugin.manifest
    on = tools_added(m, await apps.plugins.bindings.get(who.tenant_id, who.team.id, m.id))
    wanted = [s.id for s in m.connection.scopes if s.required or on is None]
    if on is not None:
        wanted += [x for t in m.tools if m.operation(t.name) in on for x in t.scopes]
    labels = {s.id: s.label for s in m.connection.scopes}
    granted = await apps.granted(who, card.get("connectionId"))
    signed = bool(granted)
    return [
        {"id": x, "label": labels.get(x, x), "askedAtSignIn": signed and x not in granted}
        for x in dict.fromkeys(wanted)
    ]


async def off_knowledge_sources(apps: Apps, who: Caller) -> list[Json]:
    """The knowledge sources of the team's apps that are off, each with its app card's appState, so Add source can
    name an app that has to be turned on or set up first. None of them can be read until then."""
    host = apps.plugins
    if host is None:
        return []
    off = [
        p
        for p in host.plugins.values()
        if p.manifest.knowledge_sources and await host.off_reason(who.tenant_id, who.team.id, p) is not None
    ]
    if not off:
        return []
    states = {c["id"]: c.get("appState") for c in await apps.cards(who)}
    return [
        knowledge_source_view(
            p.manifest, s, None, None, app_state=states.get(plugin_app(p.manifest.id)) or "off"
        ).model_dump(by_alias=True)
        for p in off
        for s in p.manifest.knowledge_sources
    ]


def apps_router(apps: Apps, directory: Directory) -> APIRouter:
    caller = caller_in(directory)
    r = APIRouter(tags=["apps"], responses=ERRORS)

    @r.get(
        "/v1/knowledge-sources/off",
        name="off_knowledge_sources",
        response_model=Envelope[list[KnowledgeSourceView]],
        dependencies=[Depends(reader_of("connections"))],
    )
    async def list_off_knowledge_sources(who: Annotated[Caller, Depends(caller)], _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The knowledge sources of the team's apps that are off, as `GET /v1/knowledge-sources` shapes them, each
        with its app's appState."""
        return ok(await off_knowledge_sources(apps, who))

    @r.get("/v1/apps", name="list", response_model=Envelope[SystemCardList])
    async def list_apps(  # pyright: ignore[reportUnusedFunction]
        *,
        who: Annotated[Caller, Depends(caller)],
        acting: ActingPerson,
        _: Tx,
        q: ListQuery,
        include: Annotated[Literal["builtin"] | None, Query()] = None,
        view: Annotated[str, Query(description="all, connected or available: the Apps page's tabs")] = "all",
        app_state: Annotated[list[str] | None, Query(alias="appState", description="the cards' appState")] = None,
        category: Annotated[list[str] | None, Query()] = None,
        kind: Annotated[list[str] | None, Query(description="plugin, connection or builtin")] = None,
        account_id: Annotated[
            list[str] | None, Query(alias="accountId", description="the card each named account belongs to")
        ] = None,
        has_account: Annotated[
            list[Literal["true", "false"]] | None,
            Query(alias="hasAccount", description="true keeps the cards with a default account, false those without"),
        ] = None,
        offers: Annotated[
            Literal["knowledge"] | None, Query(description="knowledge keeps the apps a knowledge base can read")
        ] = None,
    ) -> JSONResponse:
        """One page of the team's apps for the Apps grid on the shared list contract, by name ignoring case, then id:
        its plugins and the apps a person added. `search` matches the name and category, `ids` names cards exactly.
        `view` picks a tab (connected: appState connected, test_failed or removed; available: the rest), `appState`,
        `category` and `kind` filter, each repeatable; `facets` counts each, and `viewCounts` each tab, over the
        searched and filtered cards; `accountId` (repeatable) keeps the cards those accounts belong to; `hasAccount`
        keeps the cards with (true) or without (false) a default account; `offers=knowledge` keeps the apps a
        knowledge base can read, on or off.
        `sortBy=connected` puts the connected cards first, then by name. The view and filters are read from the shared
        list query; they are named here for the document.
        `include=builtin` adds the built-in apps, for the approval policy's app picker. A service asking for a person
        (X-Acting-For) reads each card's state as that person's. The page and its count are queried, not sliced."""
        del view, app_state, category, kind, account_id, has_account, offers
        person = acting.sub if acting else None
        page, counts = await apps.page(who, q, builtins=include == "builtin", person=person)
        return ok({**page, "viewCounts": counts})

    # Before GET /v1/apps/{app_id}, which would otherwise read "people" as an app id.
    @r.get("/v1/apps/people", name="list_people", response_model=Envelope[AppPeopleList])
    async def list_app_people(  # pyright: ignore[reportUnusedFunction]
        *,
        who: Annotated[Caller, Depends(caller)],
        _: Tx,
        q: ListQuery,
        app: Annotated[list[str] | None, Query(description="an app id: their sign-ins to these apps")] = None,
        state: Annotated[
            list[Literal["connected", "expired", "refused"]] | None,
            Query(description="the people with a sign-in in any of these states"),
        ] = None,
    ) -> JSONResponse:
        """Apps > People: one page of the people holding their own sign-ins on the team's apps, by name, each with the
        apps they signed in to, their sign-ins counted by state (connected, expired, refused), the last call any of
        them signed, and every sign-in. `search` matches the name; `app` and `state` repeat; `facets` counts people per
        app (`labels` names each app) and per state. Needs connections.manage. The filters are read from the shared
        list query; they are named here for the document."""
        del app, state
        return ok(await apps.connections.people(who, q))

    @r.get("/v1/me/connections", response_model=Envelope[list[MyConnector]])
    async def my_connections(  # pyright: ignore[reportUnusedFunction]
        who: Annotated[Caller, Depends(caller)], app: Annotated[str | None, Query(max_length=200)] = None
    ) -> JSONResponse:
        """The caller's connectors, My connections: one row per app that acts as them, with what it can do, who it
        signs in as, its appState and appGroup, and where it is used; an app the team has off is listed when each
        person signs in to it. `app` keeps that one app, for its page. No request transaction: the team's write
        approval policies and who uses each tool are asked of the platform and agents-service."""
        return ok(await my_connectors(apps, who, app))

    @r.post("/v1/apps", name="add", response_model=Envelope[AccountDetail], status_code=201, responses=HELD)
    async def add_app(body: NewAppIn, who: Annotated[Caller, Depends(caller)]) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """A custom app, as its first account, which the answer is (its id is the app's): by name with a sign-in kind,
        or an MCP server by its address, whose sign-in is found from the server. No request transaction: the server is
        asked how it signs in."""
        return ok(await apps.add_custom(who, body), 201)

    @r.get("/v1/app-credentials", name="list_credentials", response_model=Envelope[list[AppCredential]])
    async def list_app_credentials(  # pyright: ignore[reportUnusedFunction]
        who: Annotated[Caller, Depends(caller)], _: Tx, app: Annotated[str | None, Query(max_length=200)] = None
    ) -> JSONResponse:
        """The team's app credentials and Ops AI's app of each app using it, for the Credentials page and the pickers
        that name one (`app` keeps one app's): type, client id, permissions, accounts on it and the last Test with my
        account. Team admins only; no secret."""
        return ok(
            [AppCredential.model_validate(c).model_dump(by_alias=True) for c in await app_credentials(apps, who, app)]
        )

    @r.post(
        "/v1/app-credentials", name="create_credential", response_model=Envelope[AppCredentialDetail], status_code=201
    )
    async def create_app_credential(  # pyright: ignore[reportUnusedFunction]
        body: AppCredentialIn, who: Annotated[Caller, Depends(caller)], _: Tx
    ) -> JSONResponse:
        """Adds the team's own OAuth app for one of its apps: name, client id, secret and permissions, with no account
        needed; an account picks it by credentialId when connected. Team admins only; the answer has no secret."""
        return ok(
            AppCredentialDetail.model_validate(await add_app_credential(apps, who, body)).model_dump(by_alias=True), 201
        )

    @r.get("/v1/app-credentials/{credential_id}", name="get_credential", response_model=Envelope[AppCredentialDetail])
    async def get_app_credential(credential_id: str, who: Annotated[Caller, Depends(caller)], _: Tx) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """One app credential's page: its app, client id, permissions, who made it and the accounts signing in with it,
        each with its state. `ops-ai:<app>` is Ops AI's app of one app. Team admins only; no secret."""
        return ok(
            AppCredentialDetail.model_validate(await app_credential(apps, who, credential_id)).model_dump(by_alias=True)
        )

    @r.patch(
        "/v1/app-credentials/{credential_id}", name="change_credential", response_model=Envelope[AppCredentialChange]
    )
    async def change_app_credential(  # pyright: ignore[reportUnusedFunction]
        credential_id: str, body: AppCredentialPatchIn, who: Annotated[Caller, Depends(caller)], _: Tx
    ) -> JSONResponse:
        """Edits the team's own app credential: its name, client id, permissions and the settings its app
        registration holds (`fields` on its page). A new client id, other permissions or settings mark every account
        signing in with it to sign in again; `signInAgain` says how many. Team admins only; the secret has its own
        route."""
        row = await edit_app_credential(apps, who, credential_id, body)
        return ok(AppCredentialChange.model_validate(row).model_dump(by_alias=True))

    @r.delete(
        "/v1/app-credentials/{credential_id}", name="delete_credential", response_model=Envelope[CredentialDeleted]
    )
    async def delete_app_credential(  # pyright: ignore[reportUnusedFunction]
        credential_id: str,
        who: Annotated[Caller, Depends(caller)],
        _: Tx,
        move_to: Annotated[str | None, Query(alias="moveTo", max_length=64)] = None,
        move: bool = False,
    ) -> JSONResponse:
        """Deletes the team's own app credential and its client secret. While accounts sign in with it the answer is
        409 credential_in_use naming them; `move=true` moves them first, to `moveTo` (another of the team's credentials
        of the app) or, with none, to Ops AI's app, and each signs in again. Team admins only."""
        return ok(
            CredentialDeleted.model_validate(
                await remove_app_credential(apps, who, credential_id, move_to, move=move)
            ).model_dump(by_alias=True)
        )

    @r.put(
        "/v1/app-credentials/{credential_id}/secret",
        name="set_credential_secret",
        response_model=Envelope[AppCredentialDetail],
    )
    async def set_app_credential_secret(  # pyright: ignore[reportUnusedFunction]
        credential_id: str, body: CredentialSecretIn, who: Annotated[Caller, Depends(caller)], _: Tx
    ) -> JSONResponse:
        """Replaces the client secret of the team's own app credential. Team admins only; the answer has no secret."""
        row = await replace_credential_secret(apps, who, credential_id, body.client_secret)
        return ok(AppCredentialDetail.model_validate(row).model_dump(by_alias=True))

    @r.get("/v1/apps/{app_id}", name="get", response_model=Envelope[AppPage])
    async def get_app(app_id: str, who: Annotated[Caller, Depends(caller)]) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """One app's page: its card, accounts, the caller's own sign-in, tools, skills and latest runs. No request
        transaction: the page is read in one, then agents-service is asked who uses each tool with none open."""
        return ok(AppPage.model_validate(await app_page(apps, who, app_id)).model_dump(by_alias=True))

    @r.post("/v1/apps/{app_id}/tools", response_model=Envelope[list[AppTool]])
    async def add_tools(  # pyright: ignore[reportUnusedFunction]
        app_id: str, body: ToolsAddIn, who: Annotated[Caller, Depends(caller)], _: Tx
    ) -> JSONResponse:
        """Adds tools from an app's catalog to the team: agents may then pick them and the gateway runs them."""
        added = await apps.add_tools(who, app_id, body.tools)
        return ok([AppTool.model_validate(t).model_dump(by_alias=True) for t in added])

    @r.delete("/v1/apps/{app_id}/tools/{tool}", response_model=Envelope[AppTool])
    async def remove_tool(  # pyright: ignore[reportUnusedFunction]
        app_id: str, tool: str, who: Annotated[Caller, Depends(caller)], _: Tx
    ) -> JSONResponse:
        """Removes a tool from the team: agents are no longer offered it and its calls are refused."""
        return ok(AppTool.model_validate(await apps.remove_tool(who, app_id, tool)).model_dump(by_alias=True))

    @r.patch("/v1/apps/{app_id}", name="change_kind", response_model=Envelope[AppKindChanged])
    async def change_app_kind(  # pyright: ignore[reportUnusedFunction]
        app_id: str, body: AppKindIn, who: Annotated[Caller, Depends(caller)], _: Tx
    ) -> JSONResponse:
        """A custom app's sign-in kind: every account moves to it, drops what it held for the old one, and is named
        in the answer as needing its new sign-in."""
        return ok(
            AppKindChanged.model_validate(await apps.change_kind(who, app_id, body.kind)).model_dump(by_alias=True)
        )

    @r.delete("/v1/apps/{app_id}", name="delete", response_model=Envelope[AppDeleted])
    async def delete_app(  # pyright: ignore[reportUnusedFunction]
        app_id: str, who: Annotated[Caller, Depends(caller)]
    ) -> JSONResponse:
        """Deletes a custom app with its accounts and their secrets; 409 app_in_use naming the tools and accounts
        while a tool still uses it. No request transaction: agents-service is asked whether a workflow or agent names
        each account."""
        return ok(AppDeleted.model_validate(await apps.delete_app(who, app_id)).model_dump(by_alias=True))

    @r.put("/v1/apps/{app_id}/team", name="set_team", response_model=Envelope[SystemCard])
    async def set_team_app(  # pyright: ignore[reportUnusedFunction]
        app_id: str, body: TeamPluginIn, who: Annotated[Caller, Depends(caller)], _: Tx
    ) -> JSONResponse:
        """Turns a plugin's app on or off for the team and saves the team's settings: a team admin's alone. The first
        turn-on makes the team's default account."""
        if apps.plugin_accounts is None:
            raise NotFound(f"App {app_id}")
        if apps.plugins is not None:
            # Before the binding is written: the answer's card would call it after, and it would wait for this request.
            await apps.plugins.ensure(who.tenant_id, apps.connections.clock())
        await apps.plugin_accounts.switch(who, app_id, body)
        return ok(SystemCard.model_validate(await apps.card(who, app_id)).model_dump(by_alias=True))

    @r.put("/v1/apps/{app_id}/accounts/{account_id}/team-default", response_model=Envelope[AccountDetail])
    async def make_team_default(  # pyright: ignore[reportUnusedFunction]
        app_id: str, account_id: str, who: Annotated[Caller, Depends(caller)], _: Tx
    ) -> JSONResponse:
        """Makes the account the one the team's calls use when they name none. Team admins only; a sandbox is
        refused, as only test runs use it."""
        return ok(await apps.make_team_default(who, app_id, account_id))

    @r.get("/v1/apps/{app_id}/accounts", response_model=Envelope[list[AccountChoice]])
    async def list_account_choices(  # pyright: ignore[reportUnusedFunction]
        app_id: str,
        who: Annotated[Caller, Depends(caller)],
        _: Tx,
        usable: bool = False,
        name: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        mine: bool = False,
    ) -> JSONResponse:
        """The app's accounts a call may name, each with what tells it apart: with `usable`, the team's live accounts
        only, which a workflow step or an agent names; with `mine`, also the caller's own, which their chats name;
        with `name`, the one so named (an empty list when none is), which the publish check reads."""
        rows = await account_choices(apps, who, app_id, usable=usable, name=name, mine=mine)
        out = [
            AccountChoice.model_validate(r).model_copy(update={"points_at": points_at(r.get("identity") or [])})
            for r in rows
        ]
        return ok([c.model_dump(by_alias=True) for c in out])

    @r.post("/v1/apps/{app_id}/accounts", response_model=Envelope[AccountDetail], status_code=201)
    async def add_account(  # pyright: ignore[reportUnusedFunction]
        app_id: str, body: AccountIn, who: Annotated[Caller, Depends(caller)], _: Tx
    ) -> JSONResponse:
        """Another account of one of the team's apps: a sandbox, which test runs use, or another named account
        (a second org of the same system). The first stays the default unless `makeDefault` is set. 409
        account_name_taken for a name another account of the app in the team holds."""
        return ok(await apps.add_account(who, app_id, body), 201)

    return r
