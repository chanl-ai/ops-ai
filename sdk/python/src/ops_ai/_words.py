"""The Apps area in the words people see on screen: `apps`, `credentials`, `accounts`, `tools`, `resources`,
`usage` and `me.connectors` (Connectors (Mine)), each a few methods over the generated operations, which call the
services' routes as they are.

An app is named by its id on the Apps page: `plugin:<plugin id>` for an app a plugin brings, `builtin:<name>` for one
of ours, or a custom app's id. An app's accounts are the team account and any other named one, a sandbox among them (the
account a test run uses); an account method left without `account` acts on the app's default account."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from typing import Any, cast

from ._tools import publish as publish_function
from ._tools import publish_async as publish_function_async
from ._transport import every_page as _every
from ._transport import every_page_async as _every_async

PLUGIN = "plugin:"
# Where a resource's copy is made: document types in documents-service, everything else (agents, skills, workflows)
# in agents-service.
DOCUMENT_TYPE = "document_type"


def plugin_of(app: str) -> str:
    """The plugin behind an app; only an app a plugin brings is turned on and off."""
    if not app.startswith(PLUGIN):
        raise ValueError(f"{app} is not an app a plugin brings; only those are turned on for a team")
    return app[len(PLUGIN) :]


def _connected(card: dict[str, Any]) -> bool:
    # Connected is the card's appGroup `on`: the app works for the caller (tools-service decides it).
    return card.get("kind") == "builtin" or card.get("appGroup") == "on"


def _account(page: dict[str, Any]) -> str:
    connection = cast(dict[str, Any] | None, page.get("connection"))
    if not connection:
        raise ValueError(f"{page['card']['id']} has no account yet; connect it first")
    return str(connection["id"])


def _found(tool: str, modules: list[dict[str, Any]]) -> str:
    for m in modules:
        if any(o.get("name") == tool for o in m.get("operations") or []):
            return str(m["id"])
    raise ValueError(f"no tool named {tool} on this app")


def _resource(resource: dict[str, Any] | str, kind: str | None) -> tuple[str, str | None]:
    """A resource's copy route id and kind, from an item of `resources.list` or from its id."""
    if isinstance(resource, str):
        return resource, kind
    return f"{resource['source']}:{resource['id']}", str(resource.get("kind") or kind or "")


def _copy(made: dict[str, Any]) -> tuple[str, str, str]:
    """A copy's kind, record id and resource id, from an answer of `add`, a row of `list`, or the copy itself."""
    c = cast(dict[str, Any], made.get("copy") if isinstance(made.get("copy"), dict) else made)
    if not c.get("recordId"):
        raise ValueError("no copy here: add the resource to the team first")
    return str(c["kind"]), str(c["recordId"]), f"{c['source']}:{c['templateId']}"


# The delete each kind's copy goes through, by the service that keeps it.
_DELETES = {
    "agent": ("agents", "agents_delete"),
    "skill": ("agents", "skills_delete"),
    "workflow": ("agents", "workflows_delete_definition"),
    DOCUMENT_TYPE: ("documents", "document_types_delete"),
    "knowledge_source": ("kb", "sources_remove"),
}


def _rows(found: Any) -> list[dict[str, Any]]:
    return list(cast(dict[str, Any], found).get("data") or []) if isinstance(found, dict) else list(found)


def _keys(
    made: dict[str, Any], base_address: str, settings: dict[str, Any] | None, secrets: dict[str, str] | None
) -> dict[str, Any]:
    """The first account's settings: the base address its tools call, and the key they send."""
    return {
        "revision": made["revision"],
        "settings": {**(settings or {}), "baseUrl": base_address},
        "secretValues": secrets or {},
    }


def _listed(names: Any) -> list[dict[str, Any]]:
    """The operations (name and access) of a discovery's names answer: discovery stores a document's operations and
    answers only their id and total, so a pick reads them from there."""
    return list(cast(dict[str, Any], names).get("data") or [])


def _picked(ops: list[dict[str, Any]], names: list[str] | None) -> list[dict[str, Any]]:
    """The discovered operations to import: the named ones, or all; a name the document lacks is refused rather than
    skipped, because a typo would import less than the builder ticked."""
    if names is None:
        return ops
    missing = [n for n in names if not any(o.get("name") == n for o in ops)]
    if missing:
        raise ValueError(f"the document has no operation named {', '.join(missing)}")
    return [o for o in ops if o.get("name") in names]


def _waiting_review(module: dict[str, Any]) -> str:
    """The id of the security review a module's version waits on."""
    for v in module.get("versions") or []:
        if v.get("status") == "in_review" and v.get("reviewId"):
            return str(v["reviewId"])
    raise ValueError("this tool module has no version waiting on a security review; request one first")


def _source(spec_url: str, connection_id: str | None) -> dict[str, Any]:
    return {"kind": "openapi", "specUrl": spec_url, **({"connectionId": connection_id} if connection_id else {})}


class Secrets:
    """The team's secrets (Settings > Secrets). A value goes in and is never read back: no answer carries it."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def list(self, *, search: str | None = None, ids: list[str] | None = None) -> list[dict[str, Any]]:
        """Every secret, page after page; `search` keeps those whose name has the text, `ids` names the ones wanted."""
        return _every(self._raw.tools.secrets_list, search=search, ids=ids)

    def create(self, name: str, value: str, *, teams: list[str] | None = None) -> dict[str, Any]:
        """Stores a secret as the team's; `teams` also shares it with other teams of the caller."""
        body: dict[str, Any] = {"name": name, "value": value, **({"teams": teams} if teams else {})}
        return cast(dict[str, Any], self._raw.tools.secrets_create(body))

    def rotate(self, name: str, value: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.tools.secrets_rotate(name, {"value": value}))

    def rename(self, name: str, new_name: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.tools.secrets_rename(name, {"name": new_name}))

    def delete(self, name: str) -> Any:
        return self._raw.tools.secrets_delete(name)


class Egress:
    """The hosts and address ranges tools may reach (Settings > Egress); only a Security admin changes them."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def list(self) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.tools.egress_allow_list())

    def allow_host(self, host: str, note: str = "") -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.tools.egress_add_host({"value": host, "note": note}))

    def allow_range(self, cidr: str, note: str = "") -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.tools.egress_add_range({"value": cidr, "note": note}))

    def remove_host(self, host: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.tools.egress_remove_host({"value": host}))

    def remove_range(self, cidr: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.tools.egress_remove_range({"value": cidr}))


class Apps:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def list(
        self, *, connected: bool | None = None, search: str | None = None, ids: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """The Apps page's cards, page after page; `connected` keeps only the connected ones (True) or only the rest
        (False), `search` matches the name and category, `ids` names the cards wanted."""
        cards = _every(self._raw.tools.apps_list, search=search, ids=ids)
        return [c for c in cards if connected is None or _connected(c) == connected]

    def get(self, app: str) -> dict[str, Any]:
        """One app's page: its card, accounts, the caller's own sign-in, tools, skills and latest calls."""
        return cast(dict[str, Any], self._raw.tools.apps_get(app))

    def turn_on(self, app: str, **fields: Any) -> dict[str, Any]:
        """Turns a plugin's app on for the team; `fields` are the turn-on's (accountName, credentialId, credentials,
        signIn...). Leaving credentialId out signs in with Ops AI's app."""
        plugin_of(app)
        return cast(dict[str, Any], self._raw.tools.apps_set_team(app, {"enabled": True, **fields}))

    def turn_off(self, app: str) -> dict[str, Any]:
        plugin_of(app)
        return cast(dict[str, Any], self._raw.tools.apps_set_team(app, {"enabled": False}))

    def give_assistant(self, app: str) -> dict[str, Any]:
        """Gives the team's assistant the app's read tools the team added (the Turn on window's choice): which tools,
        and whether it was published at once (given), waits on a review, or waits on someone's draft."""
        modules = list(self.get(app)["card"].get("moduleIds") or [])
        return cast(dict[str, Any], self._raw.agents.agents_give_assistant_tools({"moduleIds": modules}))

    def users(self, app: str) -> dict[str, Any]:
        """The team's agents and workflows that use the app's tools: what turning it off stops."""
        plugin_of(app)
        return cast(dict[str, Any], self._raw.tools.apps_users(app))

    def people(
        self, *, app: list[str] | None = None, state: list[str] | None = None, search: str | None = None
    ) -> list[dict[str, Any]]:
        """Apps > People, page after page: each person holding their own sign-ins on the team's apps, with the apps,
        their sign-ins counted by state (connected, expired, refused), the last call any of them signed and every
        sign-in. `app` keeps their sign-ins to those apps, `state` the people with a sign-in in any of those states,
        `search` matches the name. Needs permission to manage the team's apps."""
        return _every(self._raw.tools.apps_list_people, app=app, state=state, search=search)

    def end_sign_in(self, app: str, person: str, *, account: str | None = None) -> list[dict[str, Any]]:
        """Ends a person's own sign-in to an app, so their next call asks them to connect; recorded in the audit log.
        `account` names one of the app's accounts; left out, every account of the app the person signed in to is
        ended. Ending one again changes nothing (`changed` false). Needs permission to manage the team's apps."""
        if account is not None:
            return [cast(dict[str, Any], self._raw.tools.apps_end_sign_in(app, account, person))]
        held = [s for p in self.people(app=[app]) if p["personId"] == person for s in p["signIns"] if s["appId"] == app]
        if not held:
            raise ValueError(f"{person} holds no sign-in to {app}.")
        return [cast(dict[str, Any], self._raw.tools.apps_end_sign_in(app, s["accountId"], person)) for s in held]

    def add_custom(
        self,
        kind: str,
        name: str,
        *,
        auth_kind: str = "none",
        base_address: str,
        settings: dict[str, Any] | None = None,
        secrets: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """A custom app (rest, openapi or mcp) as its first account, holding the base address and the key its tools
        use."""
        if kind == "mcp":
            return cast(dict[str, Any], self._raw.tools.apps_add({"name": name, "serverUrl": base_address}))
        made = cast(dict[str, Any], self._raw.tools.apps_add({"name": name, "authKind": auth_kind}))
        body = _keys(made, base_address, settings, secrets)
        return cast(dict[str, Any], self._raw.tools.apps_change_account(made["id"], made["id"], body))


class Credentials:
    """How an app signs in: Ops AI's app, or one of the team's own clients (app credentials)."""

    def __init__(self, raw: Any, apps: Apps) -> None:
        self._raw, self._apps = raw, apps

    def list(self) -> list[dict[str, Any]]:
        """The team's app credentials and Ops AI's app of each app using it: permissions, accounts and last test."""
        return cast(list[dict[str, Any]], self._raw.tools.apps_list_credentials())

    def get(self, credential: str) -> dict[str, Any]:
        """One app credential with the accounts signing in with it."""
        return cast(dict[str, Any], self._raw.tools.apps_get_credential(credential))

    def create(
        self,
        app: str,
        *,
        client_id: str,
        client_secret: str | None = None,
        name: str | None = None,
        scopes: list[str] | None = None,
    ) -> dict[str, Any]:
        """The team's own client for an app: its client id, secret (none for a public client or one that signs an
        assertion) and permissions (all when left out), with no account needed. Accounts pick it by its id (`set`, or
        credentialId when connected); no answer carries the secret."""
        body: dict[str, Any] = {"app": app, "clientId": client_id}
        if client_secret is not None:
            body["clientSecret"] = client_secret
        if name is not None:
            body["name"] = name
        if scopes is not None:
            body["scopes"] = scopes
        return cast(dict[str, Any], self._raw.tools.apps_create_credential(body))

    def replace_secret(self, credential: str, client_secret: str) -> dict[str, Any]:
        """A new client secret for the team's own client; every account on it keeps it."""
        body = {"clientSecret": client_secret}
        return cast(dict[str, Any], self._raw.tools.apps_set_credential_secret(credential, body))

    def set(self, app: str, credential: str | None, *, account: str | None = None) -> dict[str, Any]:
        """Signs the app's account (its default unless `account`) in with one of the team's credentials, or with None,
        Ops AI's app. The account signs in again."""
        account = account or _account(self._apps.get(app))
        detail = cast(dict[str, Any], self._raw.tools.apps_get_account(app, account))
        body: dict[str, Any] = {"revision": detail["revision"], "credentialId": credential}
        return cast(dict[str, Any], self._raw.tools.apps_change_account(app, account, body))

    def test(self, app: str, *, account: str | None = None) -> dict[str, Any]:
        """Test with my account: where to send the browser; `finish` hands back what the sign-in page was given."""
        account = account or _account(self._apps.get(app))
        return cast(dict[str, Any], self._raw.tools.apps_check_credential(app, account, {}))

    def finish(self, app: str, *, state: str, code: str, account: str | None = None) -> dict[str, Any]:
        account = account or _account(self._apps.get(app))
        body = {"state": state, "code": code}
        return cast(dict[str, Any], self._raw.tools.apps_check_credential(app, account, body))


class Accounts:
    def __init__(self, raw: Any, apps: Apps) -> None:
        self._raw, self._apps = raw, apps

    def _default(self, app: str, account: str | None) -> str:
        return account or _account(self._apps.get(app))

    def add(self, app: str, name: str, *, sandbox: bool = False, **fields: Any) -> dict[str, Any]:
        """Another account of an app the team has: a sandbox, which test runs use, or another named one; `fields` are
        a plugin account's turn-on fields (credentialId, credentials, signIn...)."""
        body = {"name": name, "sandbox": sandbox, **fields}
        return cast(dict[str, Any], self._raw.tools.apps_add_account(app, body))

    def connect(self, app: str, *, account: str | None = None, team: bool = False) -> dict[str, Any]:
        """Where to send the browser to sign in: the caller's own account, or (`team`) the team account."""
        body = {"account": "team" if team else "self"}
        return cast(dict[str, Any], self._raw.tools.apps_start_sign_in(app, self._default(app, account), body))

    def test(self, app: str, *, account: str | None = None, team: bool = False) -> dict[str, Any]:
        body = {"account": "team" if team else "self"}
        return cast(dict[str, Any], self._raw.tools.apps_test_account(app, self._default(app, account), body))

    def make_default(self, app: str, account: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.tools.apps_pin_default(app, account))

    def mine(self) -> list[dict[str, Any]]:
        """The caller's own accounts on every app."""
        return cast(list[dict[str, Any]], self._raw.tools.apps_my_accounts())

    def set_key(self, account: str, key: str) -> dict[str, Any]:
        """The caller's own key on an account each person signs in to."""
        body = {"credentials": {"key": key}}
        return cast(dict[str, Any], self._raw.tools.apps_give_own_credentials(account, body))

    def remove(self, account: str) -> Any:
        return self._raw.tools.apps_disconnect(account)


class Connectors:
    """The caller's connectors, as Connectors (Mine) lists them: one row per app that acts as them."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def list(self) -> list[dict[str, Any]]:
        """One row per app: what it can do as the caller, whom it signs in as, its app's state for them (appState,
        as GET /v1/apps answers it) and who acts next (appGroup), and its accounts as a count with a primary."""
        return cast(list[dict[str, Any]], self._raw.tools.apps_my_connections())

    def get(self, app: str) -> dict[str, Any]:
        found = next((c for c in self.list() if c["appId"] == app or str(c["name"]).lower() == app.lower()), None)
        if found is None:
            raise ValueError(f"{app} is not one of your connectors")
        return found

    def disconnect(self, app: str, *, account: str | None = None) -> None:
        """Ends the caller's own sign-in on the app's primary account, or on `account`."""
        connector = self.get(app)
        target = account or connector.get("primaryAccountId")
        if not target:
            raise ValueError(f"{connector['name']} has no account of yours to disconnect")
        self._raw.tools.apps_disconnect(target)

    def connect(
        self, app: str | None = None, *, link: str | None = None, account: str | None = None, team: bool = False
    ) -> dict[str, Any]:
        """Starts a sign-in and returns where to send the browser (`authorizeUrl`). Pass `link`, the connect link a
        call for the caller was answered with, or `app` to sign in from the connector itself."""
        if link:
            return cast(dict[str, Any], self._raw.tools.apps_open_connect_link({"link": link}))
        if not app:
            raise ValueError("connect needs an app or a connect link")
        connector = self.get(app)
        target = account or connector.get("primaryAccountId") or connector["appId"]
        body = {"account": "team" if team else "self"}
        return cast(dict[str, Any], self._raw.tools.apps_start_sign_in(connector["appId"], target, body))

    def finish(self, state: str, code: str | None = None, *, error: str | None = None) -> dict[str, Any]:
        """Finishes the sign-in the browser came back from, with the `state` and `code` of its return address."""
        body = {k: v for k, v in {"state": state, "code": code, "error": error}.items() if v is not None}
        return cast(dict[str, Any], self._raw.tools.apps_finish_sign_in(body))

    def accounts(self) -> list[dict[str, Any]]:
        """The caller's own accounts on every app."""
        return cast(list[dict[str, Any]], self._raw.tools.apps_my_accounts())


class Me:
    """What belongs to the caller themselves."""

    def __init__(self, raw: Any) -> None:
        self.connectors = Connectors(raw)


class Tools:
    """An app's tools. `list` and `get` with no app keep the tool modules' listing as it was."""

    def __init__(self, raw: Any, apps: Apps, modules: Any) -> None:
        self._raw, self._apps, self._modules = raw, apps, modules

    def list(self, app: str | None = None, **query: Any) -> Iterator[Any]:
        if app is None:
            return iter(self._modules.list(**query))
        return iter(cast(list[dict[str, Any]], self._apps.get(app).get("tools") or []))

    def get(self, id: str) -> Any:
        return self._modules.get(id)

    def run(
        self,
        app: str,
        tool: str,
        input: dict[str, Any] | None = None,
        *,
        real: bool = False,
        environment: str | None = None,
    ) -> dict[str, Any]:
        """Runs one of the app's tools: Mock reaches nothing; Real is the gateway's call, with every check."""
        page = self._apps.get(app)
        ids = [str(i) for i in page["card"].get("moduleIds") or []]
        module = ids[0] if len(ids) == 1 else _found(tool, [self._raw.tools.tool_modules_get(i) for i in ids])
        body: dict[str, Any] = {"mode": "real" if real else "mock", "input": input or {}}
        if environment is not None:
            # Left out, a Real run is a test run: the app's sandbox account when it has one.
            body["environment"] = environment
        return cast(dict[str, Any], self._raw.tools.tool_modules_run(module, tool, body))

    def create_module(self, name: str, display_name: str, *, type: str = "openapi") -> dict[str, Any]:
        """An empty tool module for the team's builders to import operations into."""
        body = {"name": name, "displayName": display_name, "type": type}
        return cast(dict[str, Any], self._raw.tools.tool_modules_create_blank(body))

    def discover(self, spec_url: str, *, connection_id: str | None = None) -> dict[str, Any]:
        """Reads an OpenAPI document and lists the operations it would bring, each with the access the method gives
        it (GET is read, the rest write). Nothing is saved."""
        return cast(dict[str, Any], self._raw.tools.tool_modules_discover(_source(spec_url, connection_id)))

    def import_openapi(
        self, module: str, spec_url: str, operations: list[str] | None = None, *, connection_id: str | None = None
    ) -> dict[str, Any]:
        """Imports the ticked operations (all when `operations` is left out) of an OpenAPI document into a module's
        draft; it is published by a security review and `publish_version`."""
        source = _source(spec_url, connection_id)
        found = cast(dict[str, Any], self._raw.tools.tool_modules_discover(source))
        listed = _listed(self._raw.tools.tool_modules_list_discovered_names(found["id"]))
        body = {"source": source, "operations": _picked(listed, operations)}
        return cast(dict[str, Any], self._raw.tools.tool_modules_import_operations(module, body))

    def request_review(self, module: str, note: str = "") -> dict[str, Any]:
        """Asks the Security team to review the module's draft."""
        return cast(dict[str, Any], self._raw.tools.tool_modules_request_review(module, {"note": note}))

    def review_of(self, module: dict[str, Any]) -> str:
        """The id of the security review a module detail (from `request_review` or `get`) waits on. Security does not
        see the owner's module, so the owner passes this id on."""
        return _waiting_review(module)

    def decide_review(self, review: str, decision: str = "approved", *, reason: str | None = None) -> dict[str, Any]:
        """The Security team's answer to a module's review; `approved` publishes the module."""
        body = {"decision": decision, **({"reason": reason} if reason else {})}
        return cast(dict[str, Any], self._raw.agents.publish_requests_decide(review, body))

    def publish_version(self, module: str, note: str = "") -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.tools.tool_modules_publish_version(module, {"note": note}))

    def publish(
        self, fn: Callable[..., Any], *, name: str | None = None, note: str = "", **refused: Any
    ) -> dict[str, Any]:
        """Uploads a `@tool` function as a code tool and publishes a version (`ops_ai._tools.publish`): answers
        `moduleId`, `version` and `status` (`published`, or `in_review` when the team reviews new tools)."""
        return publish_function(self._raw, fn, name=name, note=note, **refused)

    def run_module(
        self,
        module: str,
        tool: str,
        input: dict[str, Any] | None = None,
        *,
        real: bool = False,
        environment: str | None = None,
    ) -> dict[str, Any]:
        """`run` for a module that is not an app: the test panel's call on the module itself."""
        body: dict[str, Any] = {"mode": "real" if real else "mock", "input": input or {}}
        if environment is not None:
            body["environment"] = environment
        return cast(dict[str, Any], self._raw.tools.tool_modules_run(module, tool, body))


class Resources:
    """The agents, skills, workflows and document types an app brings, each added to the team as a copy."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def list(self, app: str) -> list[dict[str, Any]]:
        """The app's resources as its Resources tab shows them: each with its state for the team, the team's copy, and
        whether you may add it (`canAdd`, with `reason` naming who can when you cannot)."""
        return cast(list[dict[str, Any]], self._raw.tools.plugins_list_app_resources(app))

    def plan(self, resources: list[dict[str, Any] | str]) -> dict[str, Any]:
        """The preview of adding several: each resource, each one it brings with it, the copies the team already holds,
        the bindings to fill and anything refused, in the order the adds run. Nothing is made."""
        ids = [_resource(r, None)[0] for r in resources]
        return cast(dict[str, Any], self._raw.agents.resources_plan({"resources": ids}))

    def add(self, resource: dict[str, Any] | str, *, kind: str | None = None, **fields: Any) -> dict[str, Any]:
        """Adds a copy to the team: an item of `list`, or its source and id (`plugin:<plugin>:<id>`) with its kind."""
        rid, kind = _resource(resource, kind)
        service = self._raw.documents if kind == DOCUMENT_TYPE else self._raw.agents
        return cast(dict[str, Any], service.resources_copy(rid, fields))

    def update(self, copy: dict[str, Any], *, confirm: bool = False) -> dict[str, Any]:
        """Takes the app's current template as a new draft version of the copy (an answer of `add` or a row of `list`).
        A copy the team edited since is refused (409 copy_edited, listing the edits) until `confirm` is True."""
        kind, record, rid = _copy(copy)
        service = self._raw.documents if kind == DOCUMENT_TYPE else self._raw.agents
        return cast(dict[str, Any], service.resources_take_update(rid, record, {"confirm": confirm}))

    def remove(self, copy: dict[str, Any]) -> None:
        """Deletes the team's copy through its kind's own delete, which refuses (409 in_use) while others use it."""
        kind, record, _ = _copy(copy)
        service, op = _DELETES[kind]
        getattr(getattr(self._raw, service), op)(record)


class Usage:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def list(self, **query: Any) -> list[dict[str, Any]]:
        """This team's tool calls, newest first, each saying whom it ran as."""
        return _rows(self._raw.tools.executions_list(**query))

    def every(self, **query: Any) -> list[dict[str, Any]]:
        """Every call `list` would show for the filters, page after page."""
        return _every(self._raw.tools.executions_list, **query)


class AsyncApps:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def list(
        self, *, connected: bool | None = None, search: str | None = None, ids: list[str] | None = None
    ) -> list[dict[str, Any]]:
        cards = await _every_async(self._raw.tools.apps_list, search=search, ids=ids)
        return [c for c in cards if connected is None or _connected(c) == connected]

    async def get(self, app: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.apps_get(app))

    async def turn_on(self, app: str, **fields: Any) -> dict[str, Any]:
        plugin_of(app)
        return cast(dict[str, Any], await self._raw.tools.apps_set_team(app, {"enabled": True, **fields}))

    async def turn_off(self, app: str) -> dict[str, Any]:
        plugin_of(app)
        return cast(dict[str, Any], await self._raw.tools.apps_set_team(app, {"enabled": False}))

    async def give_assistant(self, app: str) -> dict[str, Any]:
        modules = list((await self.get(app))["card"].get("moduleIds") or [])
        return cast(dict[str, Any], await self._raw.agents.agents_give_assistant_tools({"moduleIds": modules}))

    async def users(self, app: str) -> dict[str, Any]:
        plugin_of(app)
        return cast(dict[str, Any], await self._raw.tools.apps_users(app))

    async def add_custom(
        self,
        kind: str,
        name: str,
        *,
        auth_kind: str = "none",
        base_address: str,
        settings: dict[str, Any] | None = None,
        secrets: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if kind == "mcp":
            return cast(dict[str, Any], await self._raw.tools.apps_add({"name": name, "serverUrl": base_address}))
        made = cast(dict[str, Any], await self._raw.tools.apps_add({"name": name, "authKind": auth_kind}))
        body = _keys(made, base_address, settings, secrets)
        return cast(dict[str, Any], await self._raw.tools.apps_change_account(made["id"], made["id"], body))


class AsyncCredentials:
    def __init__(self, raw: Any, apps: AsyncApps) -> None:
        self._raw, self._apps = raw, apps

    async def list(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], await self._raw.tools.apps_list_credentials())

    async def get(self, credential: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.apps_get_credential(credential))

    async def create(
        self,
        app: str,
        *,
        client_id: str,
        client_secret: str | None = None,
        name: str | None = None,
        scopes: list[str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"app": app, "clientId": client_id}
        if client_secret is not None:
            body["clientSecret"] = client_secret
        if name is not None:
            body["name"] = name
        if scopes is not None:
            body["scopes"] = scopes
        return cast(dict[str, Any], await self._raw.tools.apps_create_credential(body))

    async def replace_secret(self, credential: str, client_secret: str) -> dict[str, Any]:
        body = {"clientSecret": client_secret}
        return cast(dict[str, Any], await self._raw.tools.apps_set_credential_secret(credential, body))

    async def set(self, app: str, credential: str | None, *, account: str | None = None) -> dict[str, Any]:
        account = account or _account(await self._apps.get(app))
        detail = cast(dict[str, Any], await self._raw.tools.apps_get_account(app, account))
        body: dict[str, Any] = {"revision": detail["revision"], "credentialId": credential}
        return cast(dict[str, Any], await self._raw.tools.apps_change_account(app, account, body))

    async def test(self, app: str, *, account: str | None = None) -> dict[str, Any]:
        account = account or _account(await self._apps.get(app))
        return cast(dict[str, Any], await self._raw.tools.apps_check_credential(app, account, {}))

    async def finish(self, app: str, *, state: str, code: str, account: str | None = None) -> dict[str, Any]:
        account = account or _account(await self._apps.get(app))
        body = {"state": state, "code": code}
        return cast(dict[str, Any], await self._raw.tools.apps_check_credential(app, account, body))


class AsyncAccounts:
    def __init__(self, raw: Any, apps: AsyncApps) -> None:
        self._raw, self._apps = raw, apps

    async def _default(self, app: str, account: str | None) -> str:
        return account or _account(await self._apps.get(app))

    async def add(self, app: str, name: str, *, sandbox: bool = False, **fields: Any) -> dict[str, Any]:
        body = {"name": name, "sandbox": sandbox, **fields}
        return cast(dict[str, Any], await self._raw.tools.apps_add_account(app, body))

    async def connect(self, app: str, *, account: str | None = None, team: bool = False) -> dict[str, Any]:
        body = {"account": "team" if team else "self"}
        found = await self._default(app, account)
        return cast(dict[str, Any], await self._raw.tools.apps_start_sign_in(app, found, body))

    async def test(self, app: str, *, account: str | None = None, team: bool = False) -> dict[str, Any]:
        body = {"account": "team" if team else "self"}
        found = await self._default(app, account)
        return cast(dict[str, Any], await self._raw.tools.apps_test_account(app, found, body))

    async def make_default(self, app: str, account: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.apps_pin_default(app, account))

    async def mine(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], await self._raw.tools.apps_my_accounts())

    async def set_key(self, account: str, key: str) -> dict[str, Any]:
        body = {"credentials": {"key": key}}
        return cast(dict[str, Any], await self._raw.tools.apps_give_own_credentials(account, body))

    async def remove(self, account: str) -> Any:
        return await self._raw.tools.apps_disconnect(account)


class AsyncConnectors:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def list(self) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], await self._raw.tools.apps_my_connections())

    async def get(self, app: str) -> dict[str, Any]:
        rows = await self.list()
        found = next((c for c in rows if c["appId"] == app or str(c["name"]).lower() == app.lower()), None)
        if found is None:
            raise ValueError(f"{app} is not one of your connectors")
        return found

    async def disconnect(self, app: str, *, account: str | None = None) -> None:
        connector = await self.get(app)
        target = account or connector.get("primaryAccountId")
        if not target:
            raise ValueError(f"{connector['name']} has no account of yours to disconnect")
        await self._raw.tools.apps_disconnect(target)

    async def connect(
        self, app: str | None = None, *, link: str | None = None, account: str | None = None, team: bool = False
    ) -> dict[str, Any]:
        """Starts a sign-in and returns where to send the browser (`authorizeUrl`). Pass `link`, the connect link a
        call for the caller was answered with, or `app` to sign in from the connector itself."""
        if link:
            return cast(dict[str, Any], await self._raw.tools.apps_open_connect_link({"link": link}))
        if not app:
            raise ValueError("connect needs an app or a connect link")
        connector = await self.get(app)
        target = account or connector.get("primaryAccountId") or connector["appId"]
        body = {"account": "team" if team else "self"}
        return cast(dict[str, Any], await self._raw.tools.apps_start_sign_in(connector["appId"], target, body))

    async def finish(self, state: str, code: str | None = None, *, error: str | None = None) -> dict[str, Any]:
        """Finishes the sign-in the browser came back from, with the `state` and `code` of its return address."""
        body = {k: v for k, v in {"state": state, "code": code, "error": error}.items() if v is not None}
        return cast(dict[str, Any], await self._raw.tools.apps_finish_sign_in(body))

    async def accounts(self) -> list[dict[str, Any]]:
        """The caller's own accounts on every app."""
        return cast(list[dict[str, Any]], await self._raw.tools.apps_my_accounts())


class AsyncMe:
    def __init__(self, raw: Any) -> None:
        self.connectors = AsyncConnectors(raw)


class AsyncTools:
    def __init__(self, raw: Any, apps: AsyncApps, modules: Any) -> None:
        self._raw, self._apps, self._modules = raw, apps, modules

    async def list(self, app: str | None = None, **query: Any) -> list[Any]:
        if app is None:
            return [m async for m in self._modules.list(**query)]
        return list(cast(list[dict[str, Any]], (await self._apps.get(app)).get("tools") or []))

    async def get(self, id: str) -> Any:
        return await self._modules.get(id)

    async def run(
        self,
        app: str,
        tool: str,
        input: dict[str, Any] | None = None,
        *,
        real: bool = False,
        environment: str | None = None,
    ) -> dict[str, Any]:
        page = await self._apps.get(app)
        ids = [str(i) for i in page["card"].get("moduleIds") or []]
        module = ids[0] if len(ids) == 1 else _found(tool, [await self._raw.tools.tool_modules_get(i) for i in ids])
        body: dict[str, Any] = {"mode": "real" if real else "mock", "input": input or {}}
        if environment is not None:
            body["environment"] = environment
        return cast(dict[str, Any], await self._raw.tools.tool_modules_run(module, tool, body))

    async def create_module(self, name: str, display_name: str, *, type: str = "openapi") -> dict[str, Any]:
        """An empty tool module for the team's builders to import operations into."""
        body = {"name": name, "displayName": display_name, "type": type}
        return cast(dict[str, Any], await self._raw.tools.tool_modules_create_blank(body))

    async def discover(self, spec_url: str, *, connection_id: str | None = None) -> dict[str, Any]:
        """Reads an OpenAPI document and lists the operations it would bring, each with the access the method gives
        it (GET is read, the rest write). Nothing is saved."""
        return cast(dict[str, Any], await self._raw.tools.tool_modules_discover(_source(spec_url, connection_id)))

    async def import_openapi(
        self, module: str, spec_url: str, operations: list[str] | None = None, *, connection_id: str | None = None
    ) -> dict[str, Any]:
        """Imports the ticked operations (all when `operations` is left out) of an OpenAPI document into a module's
        draft; it is published by a security review and `publish_version`."""
        source = _source(spec_url, connection_id)
        found = cast(dict[str, Any], await self._raw.tools.tool_modules_discover(source))
        listed = _listed(await self._raw.tools.tool_modules_list_discovered_names(found["id"]))
        body = {"source": source, "operations": _picked(listed, operations)}
        return cast(dict[str, Any], await self._raw.tools.tool_modules_import_operations(module, body))

    async def request_review(self, module: str, note: str = "") -> dict[str, Any]:
        """Asks the Security team to review the module's draft."""
        return cast(dict[str, Any], await self._raw.tools.tool_modules_request_review(module, {"note": note}))

    def review_of(self, module: dict[str, Any]) -> str:
        return _waiting_review(module)

    async def decide_review(
        self, review: str, decision: str = "approved", *, reason: str | None = None
    ) -> dict[str, Any]:
        body = {"decision": decision, **({"reason": reason} if reason else {})}
        return cast(dict[str, Any], await self._raw.agents.publish_requests_decide(review, body))

    async def publish_version(self, module: str, note: str = "") -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.tool_modules_publish_version(module, {"note": note}))

    async def publish(
        self, fn: Callable[..., Any], *, name: str | None = None, note: str = "", **refused: Any
    ) -> dict[str, Any]:
        """`Tools.publish` on the async client: uploads a `@tool` function as a code tool and publishes a version."""
        return await publish_function_async(self._raw, fn, name=name, note=note, **refused)

    async def run_module(
        self,
        module: str,
        tool: str,
        input: dict[str, Any] | None = None,
        *,
        real: bool = False,
        environment: str | None = None,
    ) -> dict[str, Any]:
        """`run` for a module that is not an app: the test panel's call on the module itself."""
        body: dict[str, Any] = {"mode": "real" if real else "mock", "input": input or {}}
        if environment is not None:
            body["environment"] = environment
        return cast(dict[str, Any], await self._raw.tools.tool_modules_run(module, tool, body))


class AsyncResources:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def list(self, app: str) -> list[dict[str, Any]]:
        return cast(list[dict[str, Any]], await self._raw.tools.plugins_list_app_resources(app))

    async def plan(self, resources: list[dict[str, Any] | str]) -> dict[str, Any]:
        ids = [_resource(r, None)[0] for r in resources]
        return cast(dict[str, Any], await self._raw.agents.resources_plan({"resources": ids}))

    async def add(self, resource: dict[str, Any] | str, *, kind: str | None = None, **fields: Any) -> dict[str, Any]:
        rid, kind = _resource(resource, kind)
        service = self._raw.documents if kind == DOCUMENT_TYPE else self._raw.agents
        return cast(dict[str, Any], await service.resources_copy(rid, fields))

    async def update(self, copy: dict[str, Any], *, confirm: bool = False) -> dict[str, Any]:
        kind, record, rid = _copy(copy)
        service = self._raw.documents if kind == DOCUMENT_TYPE else self._raw.agents
        return cast(dict[str, Any], await service.resources_take_update(rid, record, {"confirm": confirm}))

    async def remove(self, copy: dict[str, Any]) -> None:
        kind, record, _ = _copy(copy)
        service, op = _DELETES[kind]
        await getattr(getattr(self._raw, service), op)(record)


class AsyncUsage:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def list(self, **query: Any) -> list[dict[str, Any]]:
        return _rows(await self._raw.tools.executions_list(**query))


class AsyncSecrets:
    """The team's secrets (Settings > Secrets). A value goes in and is never read back: no answer carries it."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def list(self, *, search: str | None = None, ids: list[str] | None = None) -> list[dict[str, Any]]:
        return await _every_async(self._raw.tools.secrets_list, search=search, ids=ids)

    async def create(self, name: str, value: str, *, teams: list[str] | None = None) -> dict[str, Any]:
        """Stores a secret as the team's; `teams` also shares it with other teams of the caller."""
        body: dict[str, Any] = {"name": name, "value": value, **({"teams": teams} if teams else {})}
        return cast(dict[str, Any], await self._raw.tools.secrets_create(body))

    async def rotate(self, name: str, value: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.secrets_rotate(name, {"value": value}))

    async def rename(self, name: str, new_name: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.secrets_rename(name, {"name": new_name}))

    async def delete(self, name: str) -> Any:
        return await self._raw.tools.secrets_delete(name)


class AsyncEgress:
    """The hosts and address ranges tools may reach (Settings > Egress); only a Security admin changes them."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def list(self) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.egress_allow_list())

    async def allow_host(self, host: str, note: str = "") -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.egress_add_host({"value": host, "note": note}))

    async def allow_range(self, cidr: str, note: str = "") -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.egress_add_range({"value": cidr, "note": note}))

    async def remove_host(self, host: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.egress_remove_host({"value": host}))

    async def remove_range(self, cidr: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.tools.egress_remove_range({"value": cidr}))


class Policies:
    """The team's settings a Security admin changes (Settings > Policies), such as `toolWritesNeedApproval`. They
    belong to the team the client acts in."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def get(self, key: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.platform.policies_get_policy(key))

    def set(self, key: str, value: Any) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.platform.policies_set_policy(key, {"value": value}))


class AsyncPolicies:
    """The team's settings a Security admin changes (Settings > Policies), such as `toolWritesNeedApproval`. They
    belong to the team the client acts in."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def get(self, key: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.platform.policies_get_policy(key))

    async def set(self, key: str, value: Any) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.platform.policies_set_policy(key, {"value": value}))


def _watch_body(
    name: str, plugin: str, source: str, values: dict[str, Any], connection_id: str | None
) -> dict[str, Any]:
    body: dict[str, Any] = {"name": name, "plugin": plugin, "source": source, "values": values}
    if connection_id is not None:
        body["connectionId"] = connection_id
    return body


def _change_body(name: str | None, values: dict[str, Any] | None) -> dict[str, Any]:
    return {k: v for k, v in (("name", name), ("values", values)) if v is not None}


# A download still being made.
_MAKING = ("preparing", "checking")


def _save_body(name: str, description: str | None, confirm: bool, replaces: dict[str, Any] | None) -> dict[str, Any]:
    body: dict[str, Any] = {"name": name, "description": description, "replaces": replaces}
    return {**{k: v for k, v in body.items() if v is not None}, **({"confirm": True} if confirm else {})}


class WrittenTemplates:
    """The team's templates for documents, decks and sheets. `load` needs the right to manage templates."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def get(self, template_id: str, *, version: int | None = None) -> dict[str, Any]:
        found = self._raw.files.files_get_template(template_id, version=version)
        return cast(dict[str, Any], found)

    def compose(self, template_id: str, **choices: Any) -> dict[str, Any]:
        """The body of a new document from this template; `title`, `fields`, `options` and `version` choose it.
        Nothing is saved: `written.from_template` composes and makes it in one call."""
        return cast(dict[str, Any], self._raw.files.files_compose_template(template_id, choices))

    def load(self, templates: list[dict[str, Any]]) -> dict[str, Any]:
        """Adds templates that travel as files; loading the same ones again keeps them."""
        return cast(dict[str, Any], self._raw.files.files_import_templates({"templates": templates}))

    def delete(self, template_id: str, *, version: int | None = None) -> None:
        self._raw.files.files_delete_template(template_id, version=version)

    def list(self, **query: Any) -> list[dict[str, Any]]:
        """Every template the team has; `search` and `kind` narrow them."""
        return _every(self._raw.files.files_list_templates, **query)


class AsyncWrittenTemplates:
    """The team's templates; see `WrittenTemplates`."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def get(self, template_id: str, *, version: int | None = None) -> dict[str, Any]:
        found = await self._raw.files.files_get_template(template_id, version=version)
        return cast(dict[str, Any], found)

    async def compose(self, template_id: str, **choices: Any) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.files.files_compose_template(template_id, choices))

    async def load(self, templates: list[dict[str, Any]]) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.files.files_import_templates({"templates": templates}))

    async def delete(self, template_id: str, *, version: int | None = None) -> None:
        await self._raw.files.files_delete_template(template_id, version=version)

    async def list(self, **query: Any) -> list[dict[str, Any]]:
        return await _every_async(self._raw.files.files_list_templates, **query)


class Written:
    """Documents, decks and sheets made of pieces, stored in Files. Each piece says what it is in `kind` and each
    edit what it does in `op`. Only a signed-in person writes one; an API key and a service token are refused."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self.templates = WrittenTemplates(raw)

    def create(
        self,
        title: str,
        *,
        kind: str = "document",
        pieces: list[dict[str, Any]] | None = None,
        idempotency_key: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        """A new item at revision 1. With `idempotency_key` a repeat answers the same item, and the call is
        retried."""
        body = {"kind": kind, "title": title, "pieces": pieces or [], **fields}
        return cast(dict[str, Any], self._raw.files.files_create_written(body, idempotency_key=idempotency_key))

    def get(self, document_id: str, *, revision: int | None = None) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.files.files_get_written(document_id, revision=revision))

    def edit(self, document_id: str, ops: list[dict[str, Any]], *, base_revision: int, **fields: Any) -> dict[str, Any]:
        """Applies every edit or none; `stale_piece` when a piece one names was written since `base_revision`. Name
        a `turnId` or a `sittingId`, one of the two."""
        body = {"baseRevision": base_revision, "ops": ops, **fields}
        return cast(dict[str, Any], self._raw.files.files_edit_written(document_id, body))

    def delete(self, document_id: str) -> None:
        """Puts it in Deleted, from where `undelete` brings it back."""
        self._raw.files.files_delete_written(document_id)

    def undelete(self, document_id: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.files.files_undelete_written(document_id))

    def undo(self, document_id: str, turn_id: str, *, base_revision: int) -> dict[str, Any]:
        """Takes back the edits sent under one `turnId`."""
        body = {"baseRevision": base_revision}
        return cast(dict[str, Any], self._raw.files.files_undo_written_turn(document_id, turn_id, body))

    def from_template(self, template_id: str, *, idempotency_key: str | None = None, **choices: Any) -> dict[str, Any]:
        """A new document from a template; `title`, `fields`, `options` and `version` choose it. With
        `idempotency_key` a repeat answers the same document."""
        body = self._raw.files.files_compose_template(template_id, choices)
        made = self._raw.files.files_create_written(body, idempotency_key=idempotency_key)
        return cast(dict[str, Any], made)

    def save_as_template(
        self,
        document_id: str,
        name: str,
        *,
        description: str | None = None,
        confirm: bool = False,
        replaces: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Keeps the document as a template, with its facts emptied; `literal_values` names where one is still typed,
        and `confirm` saves it anyway."""
        body = _save_body(name, description, confirm, replaces)
        return cast(dict[str, Any], self._raw.files.files_save_as_template(document_id, body))

    def exports(self, document_id: str) -> dict[str, Any]:
        """The formats it can be downloaded in, the downloads made, and what is still to fill in."""
        return cast(dict[str, Any], self._raw.documents.written_list_exports(document_id))

    def export(
        self,
        document_id: str,
        format: str,
        *,
        version: int | None = None,
        wait: float = 0,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Starts a download as `docx`, `pdf`, `pptx` or `xlsx`. With `wait` (seconds), waits for the file to be made;
        `status` says where it stands, and `download` fetches a `ready` one."""
        body = {"format": format, **({} if version is None else {"version": version})}
        made = self._raw.documents.written_start_export(document_id, body, idempotency_key=idempotency_key)
        deadline = time.monotonic() + wait
        while made["status"] in _MAKING and time.monotonic() < deadline:
            time.sleep(1)
            made = self._raw.documents.written_get_export(document_id, made["exportId"])
        return cast(dict[str, Any], made)

    def download(self, document_id: str, export_id: str) -> bytes:
        """The bytes of a made file."""
        return cast(bytes, self._raw.files.files_read_written_export(document_id, export_id))

    def list(self, **query: Any) -> list[dict[str, Any]]:
        """The team's items, the last written first; `search`, `kind` and `owner` narrow them."""
        return _every(self._raw.files.files_list_written, **query)


class AsyncWritten:
    """Documents, decks and sheets made of pieces; see `Written`."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self.templates = AsyncWrittenTemplates(raw)

    async def create(
        self,
        title: str,
        *,
        kind: str = "document",
        pieces: list[dict[str, Any]] | None = None,
        idempotency_key: str | None = None,
        **fields: Any,
    ) -> dict[str, Any]:
        body = {"kind": kind, "title": title, "pieces": pieces or [], **fields}
        return cast(dict[str, Any], await self._raw.files.files_create_written(body, idempotency_key=idempotency_key))

    async def get(self, document_id: str, *, revision: int | None = None) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.files.files_get_written(document_id, revision=revision))

    async def edit(
        self, document_id: str, ops: list[dict[str, Any]], *, base_revision: int, **fields: Any
    ) -> dict[str, Any]:
        body = {"baseRevision": base_revision, "ops": ops, **fields}
        return cast(dict[str, Any], await self._raw.files.files_edit_written(document_id, body))

    async def delete(self, document_id: str) -> None:
        """Puts it in Deleted, from where `undelete` brings it back."""
        await self._raw.files.files_delete_written(document_id)

    async def undelete(self, document_id: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.files.files_undelete_written(document_id))

    async def undo(self, document_id: str, turn_id: str, *, base_revision: int) -> dict[str, Any]:
        """Takes back the edits sent under one `turnId`."""
        body = {"baseRevision": base_revision}
        return cast(dict[str, Any], await self._raw.files.files_undo_written_turn(document_id, turn_id, body))

    async def from_template(
        self, template_id: str, *, idempotency_key: str | None = None, **choices: Any
    ) -> dict[str, Any]:
        """A new document from a template; `title`, `fields`, `options` and `version` choose it. With
        `idempotency_key` a repeat answers the same document."""
        body = await self._raw.files.files_compose_template(template_id, choices)
        made = await self._raw.files.files_create_written(body, idempotency_key=idempotency_key)
        return cast(dict[str, Any], made)

    async def save_as_template(
        self,
        document_id: str,
        name: str,
        *,
        description: str | None = None,
        confirm: bool = False,
        replaces: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Keeps the document as a template, with its facts emptied; `literal_values` names where one is still typed,
        and `confirm` saves it anyway."""
        body = _save_body(name, description, confirm, replaces)
        return cast(dict[str, Any], await self._raw.files.files_save_as_template(document_id, body))

    async def exports(self, document_id: str) -> dict[str, Any]:
        """The formats it can be downloaded in, the downloads made, and what is still to fill in."""
        return cast(dict[str, Any], await self._raw.documents.written_list_exports(document_id))

    async def export(
        self,
        document_id: str,
        format: str,
        *,
        version: int | None = None,
        wait: float = 0,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Starts a download as `docx`, `pdf`, `pptx` or `xlsx`. With `wait` (seconds), waits for the file to be made;
        `status` says where it stands, and `download` fetches a `ready` one."""
        body = {"format": format, **({} if version is None else {"version": version})}
        made = await self._raw.documents.written_start_export(document_id, body, idempotency_key=idempotency_key)
        deadline = time.monotonic() + wait
        while made["status"] in _MAKING and time.monotonic() < deadline:
            await asyncio.sleep(1)
            made = await self._raw.documents.written_get_export(document_id, made["exportId"])
        return cast(dict[str, Any], made)

    async def download(self, document_id: str, export_id: str) -> bytes:
        """The bytes of a made file."""
        return cast(bytes, await self._raw.files.files_read_written_export(document_id, export_id))

    async def list(self, **query: Any) -> list[dict[str, Any]]:
        return await _every_async(self._raw.files.files_list_written, **query)


class Watches:
    """The team's watched folders (Files > Watched folders): an app's folders a team copies into Files, one entry per
    source file with a version per change. Adding, changing, checking and deleting one needs watches.manage (Admin
    and Builder); every member reads them."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    def list(self, **query: Any) -> list[dict[str, Any]]:
        return _every(self._raw.files.watches_list, **query)

    def get(self, watch_id: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._raw.files.watches_get_watch(watch_id))

    def add(
        self, name: str, *, plugin: str, source: str, values: dict[str, Any], connection_id: str | None = None
    ) -> dict[str, Any]:
        """Watches the folders `values` names (as the source's picker saves them); nothing is copied until a check."""
        body = _watch_body(name, plugin, source, values, connection_id)
        return cast(dict[str, Any], self._raw.files.watches_create_watch(body))

    def change(self, watch_id: str, *, name: str | None = None, values: dict[str, Any] | None = None) -> dict[str, Any]:
        """Renames the watch or changes its folders; new folders are listed whole on the next check."""
        return cast(dict[str, Any], self._raw.files.watches_change_watch(watch_id, _change_body(name, values)))

    def delete(self, watch_id: str) -> None:
        """Stops watching; the files already brought in stay in Files."""
        self._raw.files.watches_delete_watch(watch_id)

    def check(self, watch_id: str, *, wait: float = 0) -> dict[str, Any]:
        """Check now. With `wait` (seconds), waits for the check to end and answers the watch with its last check;
        otherwise answers at once. A check already running is refused with `already_checking`."""
        self._raw.files.watches_check_watch(watch_id)
        deadline = time.monotonic() + wait
        watch = self.get(watch_id)
        while wait and watch.get("checking") and time.monotonic() < deadline:
            time.sleep(1)
            watch = self.get(watch_id)
        return watch

    def events(self, watch_id: str, *, after: int = 0, limit: int = 100) -> dict[str, Any]:
        """What the checks found after event `after`, oldest first; `nextAfter` asks for the next page."""
        return cast(dict[str, Any], self._raw.files.watches_watch_events(watch_id, after=after, limit=limit))


class AsyncWatches:
    """The team's watched folders (Files > Watched folders); see `Watches`."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    async def list(self, **query: Any) -> list[dict[str, Any]]:
        return await _every_async(self._raw.files.watches_list, **query)

    async def get(self, watch_id: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.files.watches_get_watch(watch_id))

    async def add(
        self, name: str, *, plugin: str, source: str, values: dict[str, Any], connection_id: str | None = None
    ) -> dict[str, Any]:
        body = _watch_body(name, plugin, source, values, connection_id)
        return cast(dict[str, Any], await self._raw.files.watches_create_watch(body))

    async def change(
        self, watch_id: str, *, name: str | None = None, values: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.files.watches_change_watch(watch_id, _change_body(name, values)))

    async def delete(self, watch_id: str) -> None:
        await self._raw.files.watches_delete_watch(watch_id)

    async def check(self, watch_id: str, *, wait: float = 0) -> dict[str, Any]:
        await self._raw.files.watches_check_watch(watch_id)
        deadline = time.monotonic() + wait
        watch = await self.get(watch_id)
        while wait and watch.get("checking") and time.monotonic() < deadline:
            await asyncio.sleep(1)
            watch = await self.get(watch_id)
        return watch

    async def events(self, watch_id: str, *, after: int = 0, limit: int = 100) -> dict[str, Any]:
        return cast(dict[str, Any], await self._raw.files.watches_watch_events(watch_id, after=after, limit=limit))
