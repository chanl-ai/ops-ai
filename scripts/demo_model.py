"""Points the local stack's chat alias at a real, cheap OpenAI model for a live demo, or back at the fake (`make
demo-model MODEL=<id>`, `make demo-model MODEL=fake`). Dev tooling only: it drives models-service's own admin routes
signed in as the first admin, the way an operator would, and changes nothing in any service's code.

  MODEL=<id>   rebinds provider connection `openai-local` to https://api.openai.com/v1 and adds a version of ALIAS on
               model <id>; while other aliases are on the fake through it, it stays there and ALIAS gets the connection
               `openai-local-named` instead, so no other alias starts a paid call. The id must
               be one the key can use (GET /v1/models), checked first when OPENAI_API_KEY is set
  MODEL=fake   rebinds `openai-local` to the fake OpenAI (OPS_MODELS_FAKE_OPENAI_URL, else OPS_FAKE_OPENAI_PORT),
               making it when missing, and adds a version of ALIAS on the model id the alias is named after, which the
               fake's rules answer

  VIA=staging  reaches the model through staging's model gateway, for a machine that cannot call api.openai.com:
               rebinds `openai-local` to https://<staging app>.fly.dev/api/models/v1/models with the model key that
               `make model-key-create ENV=staging NAME=<name> CAP=<usd> RATE=<per minute>` saved in
               ~/.config/ops-ai/model-key-staging (the account's provider key `staging-gateway` is set from it on every
               run), and points ALIAS at staging's alias named MODEL (default `default`). The key is never printed and
               OpenAI is not asked about it; calls are billed to that key's cap on staging. `MODEL=fake` undoes it.

When OPENAI_API_TYPE or OPENAI_API_BASE (OPENAI_BASE_URL) are set, MODEL=<id> names the model, or the deployment on
Azure, and adds the alias version on `openai-local`, which `make up` makes from those settings when it is missing and
moves to them when it is on the fake. MODEL=fake is refused. `make up` with no model named leaves an alias on the fake
where it is, and keeps every other on the settings' server, or says it has no key to move it there with.

This script saves a key only for the server it was given for. This run's key for the server it names (OPENAI_API_KEY
for OpenAI, and for the settings' server when OPENAI_API_TYPE is set; with OPS_PROVIDER_KEY_NAME set, the variable
OPS_PROVIDER_KEY_ENV names or the OPS_MODEL_PROVIDER_KEYS entry of that name; for OpenAI also the entry `openai`) is
saved under a name of its own per server, and no other name is written. With no key in the run, the key an earlier run
saved for that server is used, else a connection already there keeps its own, else the key saved under
OPS_PROVIDER_KEY_NAME's name when no connection at another server signs in with it; a connection to a server that may
take none is made without one, and anything else stops in one line.

Every alias version is immutable, so each switch adds one (asking for what the alias already serves changes nothing);
agents pick up the newest on their next turn. ALIAS names another alias (default `default`); `ALIAS=guardrail-check
MODEL=gpt-5.4-mini` gives the guardrail checks their own model, creating the alias when it does not exist yet. The
agent drafter runs on `builder` and needs gpt-5.4-mini or stronger (`ALIAS=builder MODEL=gpt-5.4-mini`); on a nano model
a draft stops half done. No key is ever printed: the provider connection stores only the credential's name.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import sys
import traceback
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from ops_models.connection_settings import ModelConnectionSettings
from ops_models.seed import install_connection
from ops_models.shared_default import SHARED_ALIASES, SHARED_CONNECTION, SHARED_SCRIPTED
from ops_models.store.providers import InstallConnection
from ops_service_kit.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = os.environ.get("OPS_PLATFORM_URL") or f"http://127.0.0.1:{os.environ.get('OPS_PLATFORM_PORT', '8710')}"
MODELS = os.environ.get("OPS_MODELS_URL") or f"http://127.0.0.1:{os.environ.get('OPS_MODELS_PORT', '8730')}"
FAKE_PORT = os.environ.get("OPS_FAKE_OPENAI_PORT", "8746")
FAKE = os.environ.get("OPS_MODELS_FAKE_OPENAI_URL") or f"http://127.0.0.1:{FAKE_PORT}/v1"
OPENAI = "https://api.openai.com/v1"
# PROVIDER names another connection by id or name, so one alias can move to a real model while the rest stay on the
# fake (PROVIDER=assistant-model ALIAS=thinking); with CREATE=1 a missing one is made, pointing at the fake.
# `make up` moves the stack's own connection only, so a PROVIDER in a person's .env is not read there.
LOCAL = "openai-local"
PROVIDER = (os.environ.get("PROVIDER") if os.environ.get("KEEP_ADMIN_CHOICE") != "1" else None) or LOCAL
KEY_REF = "openai"
# The connection the sample team puts its agents' aliases on (sample_team.py): the stack's own fake, no admin's choice.
SAMPLE_FAKE = "fake-demo"
# The connection of the aliases a run names a model for while others stay on the fake through `openai-local`.
NAMED = f"{LOCAL}-named"
# And the one of an alias on the fake while those this start names a model for are on `openai-local`.
SCRIPTED = f"{LOCAL}-fake"
# Connections the stack makes for itself: `openai-local`, those beside it, and the sample team's. Any other is a
# person's choice, whatever its name starts with.
STACK_OWN = (LOCAL, NAMED, SCRIPTED, SAMPLE_FAKE, f"{LOCAL}-openai-compatible", f"{LOCAL}-azure-openai")
LOCAL_NAMES = ("localhost", "host.docker.internal")
# VIA=staging: the account's provider key that holds the model key, kept apart from `openai` so neither overwrites the
# other, and the per-million prices the local call log meters a gateway call at (gpt-5.4-mini's, a stand-in: staging's
# own price and the key's cap limit spend; this only keeps the local cost figure above zero).
STAGING_KEY_REF = "staging-gateway"
STAGING_PRICE = ("0.75", "4.50")
# USD per million tokens (input, output) from OpenAI's price list, so the call log meters what the demo spends. An id
# not listed keeps the previous version's prices and says so.
PRICES: dict[str, tuple[str, str]] = {
    "gpt-5.4-nano": ("0.20", "1.25"),
    "gpt-5.4-mini": ("0.75", "4.50"),
    "gpt-4.1-nano": ("0.10", "0.40"),
    "gpt-4.1-mini": ("0.40", "1.60"),
    "gpt-4o-mini": ("0.15", "0.60"),
    "gpt-5.5": ("1.25", "10.00"),
}


def model_settings() -> ModelConnectionSettings:
    """The model settings, or one line naming the setting at fault. A value never appears: the settings' own error
    quotes what it was given, and an address can hold a password."""
    if os.environ.get("OPS_PROVIDER_KEY_ENV") and not os.environ.get("OPS_PROVIDER_KEY_NAME"):
        raise SystemExit(
            "demo-model: OPS_PROVIDER_KEY_ENV needs OPS_PROVIDER_KEY_NAME; set it, or unset OPS_PROVIDER_KEY_ENV"
        )
    try:
        return ModelConnectionSettings()
    except ValidationError as failed:
        found = failed.errors(include_input=False, include_url=False)[0]
        named = [str(part) for part in found["loc"]]
        # "OPENAI_API_TYPE=azure:" opens the line about what an Azure connection lacks; the setting at fault follows it.
        message = str(found["msg"]).replace("OPENAI_API_TYPE=azure:", "")
        named = named or re.findall(r"(?:OPENAI|OPS_PROVIDER)_[A-Z_]+", message)[:1]
        # No setting in the message: the variable OPS_PROVIDER_KEY_ENV names is unset, else the address is unreadable.
        name = named[0] if named else "OPS_PROVIDER_KEY_ENV" if "is not set" in message else "OPENAI_API_BASE"
        variable = os.environ.get("OPS_PROVIDER_KEY_ENV", "")
        if "is not set" in message and variable and not os.environ.get(variable, "").strip():
            # Only a variable's name is repeated: a key put here by mistake is not.
            named_one = variable if re.fullmatch(r"[A-Z][A-Z0-9_]*", variable) else "a variable"
            raise SystemExit(
                f"demo-model: OPS_PROVIDER_KEY_ENV names {named_one}, which is not set; set it, or unset "
                "OPS_PROVIDER_KEY_ENV"
            ) from None
        if name == "OPENAI_API_BASE" and not os.environ.get(name) and os.environ.get("OPENAI_BASE_URL"):
            name = "OPENAI_BASE_URL"
        raise SystemExit(f"demo-model: {name} cannot be used as it is set; see .env.example") from None


# Scheme, sign-in, host and port; an @ anywhere else, or a character no host name has, matches nothing.
ADDRESS = re.compile(
    r"(?P<scheme>https?)://(?:[^/?#@\s]*@)?"
    r"(?P<host>[a-z0-9-]+(?:\.[a-z0-9-]+)*\.?|\[(?P<six>[0-9a-f:.]+)\])(?::(?P<port>[0-9]{1,5}))?(?:[/?#][^@]*)?",
    re.IGNORECASE | re.ASCII,
)


def address(url: str | None) -> str:
    """The server of an address as it may be printed: its scheme, host and port. A path or a query can hold a token, and
    an address that cannot be read, or that has an @ out of place, can hold a password anywhere, so it is not said."""
    if not url:
        return "an address this account is not shown"
    # Read by this pattern alone: the interpreter's own reading of an odd address differs between versions.
    parts = ADDRESS.fullmatch(url)
    try:
        if parts and parts["six"]:
            ipaddress.IPv6Address(parts["six"])
    except ValueError:
        parts = None
    if not parts or int(parts["port"] or 0) > 65535:
        return "an address that cannot be shown"
    port = f":{parts['port']}" if parts["port"] else ""
    return f"{parts['scheme']}://{parts['host']}{port}".lower()


def local(connection: dict[str, Any]) -> bool:
    """True for a connection on this machine: a loopback address or a name of LOCAL_NAMES; no name is looked up."""
    if connection.get("type") == "scripted":
        return True
    try:
        host = urlsplit(connection.get("baseUrl") or "").hostname or ""
        return host in LOCAL_NAMES or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def at_fake(url: str | None) -> bool:
    """True for the address of the stack's fake model."""
    seen, *fakes = (
        (held or "").rstrip("/").replace("//localhost:", "//127.0.0.1:")
        for held in (url, FAKE, f"http://127.0.0.1:{FAKE_PORT}/v1")
    )
    return seen in fakes


def is_fake(url: str | None) -> bool:
    """True for the stack's fake model on this machine alone: any other server, one on this machine too, can pass calls
    on, and so can what OPS_MODELS_FAKE_OPENAI_URL names elsewhere."""
    return at_fake(url) and local({"baseUrl": url})


def on_fake(connection: dict[str, Any]) -> bool:
    """True for a connection on the stack's scripted or fake model, wherever that runs."""
    return connection.get("type") == "scripted" or at_fake(connection.get("baseUrl"))


def free(connection: dict[str, Any]) -> bool:
    """True when no call on the connection can be paid."""
    return connection.get("type") == "scripted" or is_fake(connection.get("baseUrl"))


def connection_of(m: httpx.Client, provider_id: str) -> dict[str, Any]:
    """The connection an alias is served on: the account's own, else one of the install's shared ones."""
    own = data(m.get("/v1/models/providers", params={"ids": provider_id}))["data"]
    if own:
        return own[0]
    if provider_id == SHARED_SCRIPTED:
        return {"type": "scripted"}
    if provider_id != SHARED_CONNECTION:
        # A connection that no longer exists.
        return {}
    shared = m.get("/v1/models/providers/shared")
    return shared.json()["data"] if shared.status_code == 200 else {}


def listed_all(m: httpx.Client, path: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    # Far past what a local stack holds; a list that never ends is one that could not be read.
    for page in range(1, 101):
        found = data(m.get(path, params={"page": page, "pageSize": 50}))
        rows += found["data"]
        if not (found.get("pagination") or {}).get("hasNext"):
            return rows
    raise SystemExit(f"demo-model: {path} has more than 100 pages")


def shared_address(m: httpx.Client) -> str | None:
    """Where the install's shared default calls; None when this account is not shown."""
    r = m.get("/v1/models/providers/shared")
    return r.json()["data"].get("baseUrl") if r.status_code == 200 else None


def pointed_elsewhere(where: str | None, followed: InstallConnection | None) -> bool:
    """True when the shared default calls neither the fake nor the settings' server: an admin pointed it there, or
    settings that have changed since models-service started. Nothing here can tell which, so it stays."""
    return (
        where is not None and not at_fake(where) and (followed is None or not same_server(where, followed["base_url"]))
    )


def say_shared_aliases(m: httpx.Client, followed: InstallConnection) -> None:
    """One line naming the install's shared aliases, scripted ones apart, when the settings are set."""
    names = [*SHARED_ALIASES, Settings().embedding_alias]
    found = {name: data(m.get("/v1/models/aliases", params={"ids": name}))["data"] for name in names}
    held = [n for n, r in found.items() if r and r[0].get("shared") and r[0]["providerId"] != SHARED_SCRIPTED]
    if held:
        where = shared_address(m) or followed["base_url"]
        paid = "" if is_fake(where) else ", and their calls may be paid"
        print(
            f"shared aliases {', '.join(held)}: they follow the install's shared connection to {address(where)}{paid}"
        )


def data(r: httpx.Response) -> Any:
    if r.status_code >= 400:
        # The answer's own words can repeat the address or the key it was sent; its code is a fixed word.
        try:
            code = str(r.json()["error"]["code"])
        except (ValueError, TypeError, LookupError):
            code = ""
        said = f" {code}" if re.fullmatch(r"[a-z_]{1,60}", code) else ""
        raise SystemExit(f"demo-model: {r.request.method} {r.request.url.path} answered {r.status_code}{said}")
    return r.json()["data"]


def usable(model: str) -> None:
    """Refuses an id the key cannot use, when the key is at hand; models-service would only fail on the first turn."""
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        print("demo-model: OPENAI_API_KEY is not set here, so the model id is not checked against the key")
        return
    try:
        r = httpx.get(f"{OPENAI}/models", headers={"Authorization": f"Bearer {key}"}, timeout=20)
    except (httpx.HTTPError, UnicodeError) as failed:
        # The error's own text can quote the header, and with it the key.
        raise SystemExit(f"demo-model: OpenAI's model list could not be asked ({type(failed).__name__})") from None
    if r.status_code != 200:
        raise SystemExit(f"demo-model: OpenAI refused the model list ({r.status_code}); check the key")
    ids = {m["id"] for m in r.json()["data"]}
    if model not in ids:
        near = sorted(i for i in ids if "mini" in i or "nano" in i)
        raise SystemExit(f"demo-model: the key cannot use {model}; cheap ones it can: {', '.join(near)}")


def own_key_name(url: str) -> str:
    """The name a start saves the key for one server under, so that server's key is never taken for another's: a name
    per address, which no person's key has. The digest is of the server a call goes to and of what stands after its
    last @, so two servers never share a name, and nothing of a sign-in is in it: a short password could be guessed."""
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:  # no call can go there
        port = None
    server = "127.0.0.1" if parts.hostname == "localhost" else parts.hostname
    rest = (parts.path.rstrip("/") + (f"?{parts.query}" if parts.query else "")).rpartition("@")[2]
    seen = f"{parts.scheme}://{server}:{port} {rest}"
    host = re.sub(r"[^A-Za-z0-9_.-]", "-", urlsplit(address(url)).hostname or "server")[:90]
    return f"stack-{host}-{hashlib.sha256(seen.encode()).hexdigest()[:8]}"


def given_keys() -> dict[str, str]:
    """OPS_MODEL_PROVIDER_KEYS: keys by name, as models-service reads them."""
    return json.loads(os.environ.get("OPS_MODEL_PROVIDER_KEYS") or "{}")


def run_key(url: str, followed: InstallConnection | None) -> tuple[str, str] | None:
    """The key this run has for the server at `url`, with the variable it came from; None when it has none. With
    OPENAI_API_TYPE or OPENAI_API_BASE set, `url` is their server: OPS_PROVIDER_KEY_NAME says which key is its own, and
    OPENAI_API_KEY is OpenAI's key, and another server's only when OPENAI_API_TYPE says that server is called with it
    and no name says otherwise: an address alone does not say whose the key is."""
    given = given_keys()
    found: list[tuple[str | None, str]] = []
    if followed is not None:
        connection = model_settings()
        found.append((connection.env_key(), str(connection.provider_key_env)))
        if name := connection.provider_key_name:
            found.append((given.get(name), "OPS_MODEL_PROVIDER_KEYS"))
    if followed is None or not model_settings().provider_key_name:
        openai = urlsplit(url).hostname == urlsplit(OPENAI).hostname
        if openai or (followed is not None and model_settings().openai_api_type is not None):
            found.append((os.environ.get("OPENAI_API_KEY"), "OPENAI_API_KEY"))
        # The entry `openai` states its server by its name, and no other entry does.
        if openai:
            found.append((given.get(KEY_REF), "OPS_MODEL_PROVIDER_KEYS"))
    return next(((value.strip(), source) for value, source in found if value and value.strip()), None)


def keyless(followed: InstallConnection | None) -> bool:
    """A base address alone, on a host other than OpenAI's, is a gateway or a model server that may take no key."""
    if followed is None:
        return False
    connection = model_settings()
    return connection.openai_api_type is None and (
        urlsplit(followed["base_url"] or "").hostname != urlsplit(OPENAI).hostname
    )


def saved(m: httpx.Client, name: str) -> bool:
    return bool(data(m.get("/v1/provider-keys", params={"ids": name}))["data"])


def put_key(m: httpx.Client, name: str, key: tuple[str, str], url: str) -> None:
    """An alias made in the account reads its key from the account's provider keys; the settings fallback answers only
    the install's shared scope, so without this the first call on the alias is refused 503 provider_key_missing."""
    value, source = key
    try:
        data(m.put(f"/v1/provider-keys/{name}", json={"value": value}))
    except httpx.HTTPError as failed:
        raise SystemExit(f"demo-model: the provider key {name} could not be saved ({type(failed).__name__})") from None
    # make up runs several aliases; its key step says this once.
    if not os.environ.get("KEY_IS_SET"):
        print(f"provider key {name}: set from {source} for {address(url)}")


def used_elsewhere(m: httpx.Client, name: str, url: str) -> list[str]:
    """The connections at another server than `url` that sign in with the key `name`, so it was given for theirs."""
    return [
        held["name"]
        for held in listed_all(m, "/v1/models/providers")
        if held.get("keyRef") == name and not same_server(held.get("baseUrl"), url)
    ]


def set_key(m: httpx.Client, url: str, followed: InstallConnection | None) -> str | None:
    """Saves this run's key for the server at `url` under that server's own name and returns the name; None when the run
    has no key for it. No other name is ever written: a person may have saved what it holds."""
    key = run_key(url, followed)
    if key is None:
        return None
    name = own_key_name(url)
    # make up's key step has saved it before the alias steps.
    if os.environ.get("KEY_IS_SET") and saved(m, name):
        return name
    if elsewhere := used_elsewhere(m, name, url):
        raise SystemExit(
            f"demo-model: connection {', '.join(elsewhere)} is at another server and signs in with the key kept for "
            f"{address(url)}; give it a key of its own in Settings > Model providers"
        )
    put_key(m, name, key, url)
    return name


class NoKeyToMoveWith(SystemExit):
    """The stop for a run that has no key to move a connection with: a start that names no model leaves the alias where
    it is instead."""


def key_for(m: httpx.Client, url: str, followed: InstallConnection | None, before: dict[str, Any] | None) -> str | None:
    """The key name the connection is to sign in with at `url`, or one line before anything moves."""
    if at_fake(url):
        return None
    if name := set_key(m, url, followed):
        return name
    named = model_settings().provider_key_name if followed is not None else None
    # The run has no key: what an earlier run saved for this server, else what already goes there.
    own = own_key_name(url)
    if saved(m, own):
        print(f"provider key {own}: kept for {address(url)}; this run has no key of its own")
        return own
    if before is not None and same_server(before.get("baseUrl"), url) and before.get("keyRef"):
        return before["keyRef"]
    elsewhere = used_elsewhere(m, named, url) if named else []
    # The settings' name says its key is this server's, unless a connection shows it is another's.
    if named and not elsewhere and saved(m, named):
        print(f"provider key {named}: kept for {address(url)}; this run has no key of its own")
        return named
    if keyless(followed) and not named:
        print(
            f"no key is saved for {address(url)}: this run has none for it. If it takes the one in "
            "OPENAI_API_KEY, set OPENAI_API_TYPE=openai"
        )
        return None
    if elsewhere:
        wanted = (
            f"the key OPS_PROVIDER_KEY_NAME names is used by connection {', '.join(elsewhere)} at another server; set "
            "OPS_PROVIDER_KEY_ENV to the variable that holds this server's key"
        )
    elif named:
        wanted = (
            "add the key under the name OPS_PROVIDER_KEY_NAME gives in Settings > Model providers, or set "
            "OPS_PROVIDER_KEY_ENV to the variable that holds it"
        )
    elif followed is not None:
        wanted = "set OPENAI_API_KEY, or both OPS_PROVIDER_KEY_NAME and OPS_PROVIDER_KEY_ENV"
    else:
        wanted = "set OPENAI_API_KEY"
    raise (NoKeyToMoveWith if elsewhere else SystemExit)(f"demo-model: no key for {address(url)}: {wanted}")


def repoint(m: httpx.Client, held: dict[str, Any], url: str, name: str) -> None:
    """Has a connection already at the server `url` sign in with the key named `name`."""
    if held.get("keyRef") == name:
        return
    body = {field: held[field] for field in ("baseUrl", "apiVersion", "region") if held.get(field)}
    data(m.put(f"/v1/models/providers/{held['id']}", json={**body, "keyRef": name}))
    print(f"provider {held['name']}: stays on {address(url)} (key {held.get('keyRef') or 'none'}) -> (key {name})")


def key_step(model: str) -> int:
    """make up's one place that writes this run's key, before the first alias moves."""
    followed = install_connection(model_settings())
    if model == "fake" and followed is None:
        return 0
    with httpx.Client(base_url=MODELS, headers=admin_headers(), timeout=20) as m:
        url = str(followed["base_url"]) if followed is not None else OPENAI
        if at_fake(url):
            return 0
        name = set_key(m, url, followed)
        if followed is None or not name:
            return 0
        # Every connection of the stack's own at the settings' server, also one no alias step of this run points.
        for held in listed_all(m, "/v1/models/providers"):
            if held["name"] in STACK_OWN and same_server(held["baseUrl"], url):
                repoint(m, held, url, name)
    return 0


def save_staging_key(m: httpx.Client, value: str) -> None:
    """Sets the account's provider key `staging-gateway` to the model key on every run, so a replaced key file is
    picked up; the value goes to models-service only and is never printed."""
    data(m.put(f"/v1/provider-keys/{STAGING_KEY_REF}", json={"value": value}))
    print(f"provider key {STAGING_KEY_REF}: set from the staging model key file")


def staging_gateway() -> tuple[str, str]:
    """The gateway's base URL and the model key for VIA=staging, both from this computer's staging config folder
    (make model-key-create writes the key there). Refuses in one line, before anything is asked of the stack, when the
    key file is missing. `GET /models` is not exposed on the gateway, so the key is not checked by listing models; the
    first call tells."""
    conf = Path(os.environ.get("OPS_STAGING_CONFIG") or Path.home() / ".config" / "ops-ai")
    key_file = conf / "model-key-staging"
    key = key_file.read_text().strip() if key_file.is_file() else ""
    if not key.startswith("mk_"):
        raise SystemExit(
            f"demo-model: {key_file} holds no model key; make one with "
            "make model-key-create ENV=staging NAME=<name> CAP=<usd> RATE=<per minute>"
        )
    found: dict[str, str] = {}
    staging_env = conf / "staging.env"
    for line in staging_env.read_text().splitlines() if staging_env.is_file() else []:
        name, sep, value = line.partition("=")
        if sep:
            found[name.strip()] = value.strip().strip('"').strip("'")
    app = os.environ.get("STG_APP") or found.get("STG_APP")
    host = (os.environ.get("STG_URL") or (f"https://{app}.fly.dev" if app else "")).rstrip("/")
    if not host:
        raise SystemExit(f"demo-model: {staging_env} names no staging app (STG_APP); set STG_URL or STG_APP")
    return f"{host}/api/models/v1/models", key


def settings_connection(followed: InstallConnection) -> dict[str, str]:
    """Connection `openai-local` as the model settings describe it, without its key name, which `key_for` gives."""
    fields = {"type": followed["type"], "baseUrl": followed["base_url"]}
    fields |= {"apiVersion": followed["api_version"], "region": followed["region"]}
    return {name: value for name, value in fields.items() if value}


def admin_headers() -> dict[str, str]:
    """The dev stack's first admin (.run/dev-admin.env), signed in; the password stays in memory."""
    found: dict[str, str] = {}
    path = ROOT / os.environ.get("OPS_RUN_DIR", ".run") / "dev-admin.env"
    for line in path.read_text().splitlines() if path.is_file() else []:
        name, sep, value = line.partition("=")
        if sep:
            found[name.strip()] = value.strip().strip('"').strip("'")
    if "OPS_BOOTSTRAP_ADMIN_EMAIL" not in found:
        raise SystemExit(f"demo-model: {path} names no first admin; run make up first")
    body = {"email": found["OPS_BOOTSTRAP_ADMIN_EMAIL"], "password": found.get("OPS_BOOTSTRAP_ADMIN_PASSWORD", "")}
    r = httpx.post(f"{PLATFORM}/v1/auth/sign-in", json=body, timeout=20)
    if r.status_code != 200:
        raise SystemExit(f"demo-model: the first admin's sign-in answered {r.status_code}")
    session = r.json()["data"]
    principal = session["principal"]
    team = principal.get("teamId") or next(iter(principal.get("teamIds") or []), None)
    return {"Authorization": f"Bearer {session['token']}", **({"X-Team-Id": team} if team else {})}


def need_key(models: list[str]) -> int:
    """Refuses a run that names a paid model with no key to call it, or one the key cannot use, before the stack is
    touched: a later refusal would leave the aliases already moved on a paid server."""
    followed = install_connection(model_settings())
    url = str(followed["base_url"]) if followed is not None else OPENAI
    # A key name in the settings says the server takes a key.
    named = followed is not None and model_settings().provider_key_name
    if (named or not keyless(followed)) and run_key(url, followed) is None:
        wanted = "OPENAI_API_KEY is not set; set it"
        if named:
            wanted = (
                "this run has no key under the name OPS_PROVIDER_KEY_NAME gives; a key saved in Settings does not "
                f"count here (make demo-model MODEL={models[0]} uses it); set OPS_PROVIDER_KEY_ENV to the variable "
                "that holds it"
            )
        raise SystemExit(f"demo-model: a paid model is named and {wanted}, or name no model")
    # With OPENAI_API_TYPE or OPENAI_API_BASE set the names are that server's own, so OpenAI is not asked.
    if followed is None:
        for model in dict.fromkeys(models):
            if model != "fake":
                usable(model)
    return 0


def paid_line(aliases: list[str]) -> int:
    """Says where the named aliases call once the run is over: an alias an admin or the settings hold did not move."""
    paid: list[str] = []
    here: list[str] = []
    with httpx.Client(base_url=MODELS, headers=admin_headers(), timeout=20) as m:
        for name in aliases:
            found = data(m.get("/v1/models/aliases", params={"ids": name}))["data"]
            if not found:
                continue
            connection = connection_of(m, found[0]["providerId"])
            if free(connection):
                here.append(name)
            else:
                paid.append(f"{name} on {found[0]['modelId']} at {address(connection.get('baseUrl'))}")
    if not paid:
        print("make up: paid model: none, every one of these aliases is on the fake: " + ", ".join(here))
        return 0
    print(f"make up: paid model: {', '.join(paid)}" + (f"; on the fake: {', '.join(here)}" if here else ""))
    return 0


def report(named: list[str]) -> int:
    """At the end of `make up`: every alias, apart from those the paid line named, whose calls may be paid."""
    paid: list[str] = []
    unshown: list[str] = []
    with httpx.Client(base_url=MODELS, headers=admin_headers(), timeout=20) as m:
        for alias in listed_all(m, "/v1/models/aliases"):
            if alias["name"] in named:
                continue
            connection = connection_of(m, alias["providerId"])
            if alias["providerId"] == SHARED_CONNECTION and not connection.get("baseUrl"):
                unshown.append(alias["name"])
            elif not free(connection):
                paid.append(f"{alias['name']} on {alias['modelId']} at {address(connection.get('baseUrl'))}")
    if paid:
        print(f"make up: these call a server other than the fake, and may be paid: {', '.join(paid)}")
    if unshown:
        # Start-up writes the settings' server there, or the fake with none; only an admin with the right changes it.
        followed = install_connection(model_settings())
        server = FAKE if followed is None else followed["base_url"]
        where = "the fake" if is_fake(server) else address(server)
        note = "" if where == "the fake" else ", and its calls may be paid"
        print(
            f"make up: {', '.join(unshown)}: on the install's shared default, whose address this account is not shown; "
            f"start-up puts it on {where}{note}, unless an admin has changed it since"
        )
    return 0


def follow_note(followed: InstallConnection) -> str:
    """The end of a line about an alias left to the settings; `make up` says it at its end instead, after the
    sample team has moved what it moves."""
    if os.environ.get("REPORT_AT_END") or is_fake(followed["base_url"]):
        return ""
    return ", and its calls may be paid"


def paid_note(target: dict[str, Any]) -> str:
    return "" if os.environ.get("REPORT_AT_END") or free(target) else ", and its calls may be paid"


def target_of(to_fake: bool, gateway: str | None, followed: InstallConnection | None) -> dict[str, Any]:
    """The connection this run's alias is to be called through."""
    if gateway:
        return {"type": "openai-compatible", "baseUrl": gateway, "keyRef": STAGING_KEY_REF}
    if followed is not None:
        return {"keyRef": None, **settings_connection(followed)}
    return {"type": "openai-compatible", "baseUrl": FAKE if to_fake else OPENAI, "keyRef": None}


def kind_of(connection: dict[str, Any]) -> str:
    return connection.get("type") or "openai-compatible"


def same_server(held: str | None, wanted: str | None) -> bool:
    """True for one address in two spellings: a slash at its end, or letter case in its scheme and host."""

    def spelled(url: str) -> str:
        parts = re.fullmatch(r"([^:/?#]*://)([^/?#]*@)?([^/?#]*)(.*)", url.rstrip("/"), re.DOTALL)
        return parts[1].lower() + (parts[2] or "") + parts[3].lower() + parts[4] if parts else url

    return spelled(held or "") == spelled(wanted or "")


def differs(held: dict[str, Any], target: dict[str, Any]) -> bool:
    return not same_server(held.get("baseUrl"), target.get("baseUrl")) or any(
        held.get(name) != value for name, value in target.items() if name not in ("type", "baseUrl")
    )


def run_aliases() -> set[str]:
    """The aliases this `make up` points at the same place: the paid ones of a start that names a model, else all."""
    return set(os.environ.get("RUN_ALIASES", "").split())


def served_beside(m: httpx.Client, connection: dict[str, Any], alias: str) -> list[dict[str, Any]]:
    """The other aliases on the connection, which go wherever it goes."""
    listed = listed_all(m, "/v1/models/aliases")
    return [other for other in listed if other["providerId"] == connection["id"] and other["name"] != alias]


def keeps_connection(m: httpx.Client, held: dict[str, Any], alias: str, to_fake: bool, model: str) -> bool:
    """True when the connection stays where it is and the alias goes to another one: an alias this run gives no model
    stays on the fake, where its model id is known, and one it gives a model is not taken back there by the next."""
    # A start that names no model gives none, also where the settings name a server.
    run = run_aliases() if to_fake or model != "fake" else set[str]()
    others = {other["name"] for other in served_beside(m, held, alias)}
    return bool(others & run) and alias not in run if to_fake else bool(others - run)


def move(
    m: httpx.Client, alias: str, target: dict[str, Any], found: dict[str, Any] | None, name: str
) -> dict[str, Any]:
    """Repoints the run's connection so it calls `target`, naming what else is served on it, or makes it as `name`."""
    if found is None:
        body = {"name": name, **{field: value for field, value in target.items() if value is not None}}
        made = data(m.post("/v1/models/providers", json=body))
        print(f"provider {name}: created at {address(target['baseUrl'])} as {made['id']}")
        return {**body, "id": made["id"]}
    if not differs(found, target):
        return found
    body = {name: value for name, value in target.items() if name != "type"}
    data(m.put(f"/v1/models/providers/{found['id']}", json=body))
    elsewhere = not same_server(found["baseUrl"], target["baseUrl"])
    print(
        f"provider {found['name']}: {'moved from' if elsewhere else 'stays on'} {address(found['baseUrl'])} "
        f"(key {found.get('keyRef') or 'none'}) -> {address(target['baseUrl'])} (key {target['keyRef'] or 'none'})"
    )
    # The aliases this run points are pointed again after this one; every other one moves with the connection.
    for other in served_beside(m, found, alias) if elsewhere else []:
        if other["name"] not in run_aliases():
            paid = "" if is_fake(target["baseUrl"]) else ", and its calls may be paid"
            print(
                f"alias {other['name']}: on {found['name']} too, as {other['modelId']}; it now calls "
                f"{address(target['baseUrl'])}{paid}"
            )
    return found | body


def main() -> int:
    if sys.argv[1:2] == ["--need-key"]:
        return need_key(sys.argv[2:])
    if sys.argv[1:2] == ["--key"]:
        return key_step(sys.argv[2])
    if sys.argv[1:2] == ["--paid"]:
        return paid_line(sys.argv[2:])
    if sys.argv[1:2] == ["--report"]:
        try:
            return report(sys.argv[2:])
        except (Exception, SystemExit) as failed:
            why = str(failed) if isinstance(failed, SystemExit) else type(failed).__name__
            print(f"make up: could not read which aliases may be paid: {why}"[:300])
            return 1
    model = os.environ.get("MODEL") or (sys.argv[1] if len(sys.argv) > 1 else "")
    alias = os.environ.get("ALIAS") or "default"
    via = os.environ.get("VIA") or ""
    if via not in ("", "staging"):
        raise SystemExit(f"demo-model: VIA={via} is not one this knows; VIA=staging reaches staging's model gateway")
    if via and not model:
        model = "default"
    if not model:
        print(__doc__)
        return 2
    to_fake = model == "fake"
    # Before any sign-in or request: a missing key file is one line to act on, not a connection error.
    gateway, gateway_key = staging_gateway() if via and not to_fake else (None, "")
    # As the install's first admin, who owns the account's connection and the aliases this moves.
    with httpx.Client(base_url=MODELS, headers=admin_headers(), timeout=20) as m:
        found = m.get(f"/v1/models/aliases/{alias}/versions")
        # CREATE=1 makes a missing alias on the fake too, so a stack whose runtime alias is not `default`
        # (OPS_MODEL_ALIAS=thinking) can run on the fake before it is ever bound to a real model.
        created = found.status_code == 404 and (not to_fake or os.environ.get("CREATE") == "1")
        if found.status_code == 404 and not created:
            # A job's own alias (guardrail-check, memory-extract) falls back to the turn's model when it does not
            # exist, and the turn's model is on the fake; there is nothing to point.
            print(f"alias {alias}: none on this stack, nothing to point at the fake")
            return 0
        record: dict[str, Any] = {}
        if found.status_code == 200:
            record = data(m.get("/v1/models/aliases", params={"ids": alias}))["data"][0]
        followed = install_connection(model_settings())
        by_up = os.environ.get("KEEP_ADMIN_CHOICE") == "1"
        if by_up and followed is not None and alias == "default" and not os.environ.get("REPORT_AT_END"):
            say_shared_aliases(m, followed)
        # The install's shared aliases (default, assistant) belong to no account: models-service start-up writes them
        # and an account moves one by making an alias of its own with the same name, which then serves in its place.
        if record.get("shared"):
            scripted = record["providerId"] == SHARED_SCRIPTED
            if to_fake and scripted:
                print(f"alias {alias}: the install's shared scripted model; no call leaves")
                return 0
            where = None if scripted else shared_address(m)
            if by_up and pointed_elsewhere(where, followed):
                print(
                    f"alias {alias}: left on the install's shared connection at {address(where)}, which this start did "
                    "not set; it stays, and its calls may be paid"
                )
                return 0
            if to_fake and followed is not None:
                print(
                    f"alias {alias}: the install's shared default follows OPENAI_API_TYPE / OPENAI_API_BASE; "
                    f"left as is{follow_note(followed)}"
                )
                return 0
            if to_fake and where is None:
                print(f"alias {alias}: the install's shared default; where it calls is not shown to this account")
                return 0
            if to_fake and at_fake(where):
                print(
                    f"alias {alias}: the install's shared default, served on the fake by models-service start-up"
                    f"{paid_note({'baseUrl': where})}"
                )
                return 0
            created = True

        current = record if record and not record.get("shared") else {}
        theirs = connection_of(m, current["providerId"]) if current else {}
        # make up passes this: an alias a person pointed at another connection (the console's model setup) stays
        # there; only `make demo-model` itself moves it. An alias left on a connection that no longer exists is no
        # one's choice.
        if by_up and theirs and theirs.get("name") not in STACK_OWN:
            paid = ""
            if not free(theirs):
                paid = f" at {address(theirs.get('baseUrl'))}; it stays, and its calls may be paid"
            print(f"alias {alias}: left on the model an admin chose ({current['modelId']}){paid}")
            return 0

        model_id = model
        if to_fake and followed is None:
            if theirs.get("name") == SAMPLE_FAKE and on_fake(theirs) and by_up:
                print(f"alias {alias}: already on the fake ({SAMPLE_FAKE}){paid_note(theirs)}")
                return 0
            model_id = alias
        elif to_fake:
            if not by_up:
                raise SystemExit(
                    f"demo-model: {PROVIDER} follows OPENAI_API_TYPE / OPENAI_API_BASE; unset them and restart "
                    "models-service to use the fake"
                )
            # make up with no model named: nothing is made that a later named run would bind to. An alias already
            # off the fake goes to the settings' server, never an older one, and keeps its model.
            if not current or on_fake(theirs):
                print(f"alias {alias}: left where it is, on the fake{paid_note(theirs)}")
                return 0
            if same_server(theirs.get("baseUrl"), followed["base_url"]):
                print(
                    f"alias {alias}: left on {current['modelId']} at {address(followed['base_url'])}"
                    f"{follow_note(followed)}"
                )
                return 0
            model_id = current["modelId"]
        if gateway and followed is not None:
            raise SystemExit(
                f"demo-model: {PROVIDER} follows OPENAI_API_TYPE / OPENAI_API_BASE; unset them and restart "
                "models-service to use VIA=staging"
            )
        if not to_fake and not gateway and followed is None:
            usable(model)

        target = target_of(to_fake, gateway, followed)
        # PROVIDER is a connection's id or its name: `ids` finds the one, `search` the other. One of another type than
        # the run needs cannot be repointed to it, so it has a connection of its own beside it.
        rows = data(m.get("/v1/models/providers", params={"ids": PROVIDER}))["data"]
        rows += data(m.get("/v1/models/providers", params={"search": PROVIDER}))["data"]
        names = (PROVIDER, f"{PROVIDER}-{target['type']}")
        ours = [p for p in rows if p["id"] == PROVIDER or p.get("name") in names]
        before = next((p for p in ours if kind_of(p) == target["type"]), None)
        name = f"{PROVIDER}-{target['type']}" if ours else PROVIDER
        goes_to_fake = at_fake(target["baseUrl"])
        leaves = PROVIDER == LOCAL and before is not None and on_fake(before) != goes_to_fake
        if leaves and before is not None and keeps_connection(m, before, alias, goes_to_fake, model):
            name = SCRIPTED if goes_to_fake else NAMED
            rows = data(m.get("/v1/models/providers", params={"search": name}))["data"]
            before = next((p for p in rows if p.get("name") == name), None)
        # A missing alias, the install's shared model and the stack's own fake are no person's choice, so an alias there
        # moves to a connection made for it. One a person pointed elsewhere has none made without CREATE=1, and neither
        # has a PROVIDER this account does not hold, which can be mistyped.
        stacks_own = not current or (theirs.get("name") in STACK_OWN and on_fake(theirs))
        ours_to_move = PROVIDER == LOCAL and stacks_own
        if before is None and not (by_up or to_fake or ours_to_move or os.environ.get("CREATE") == "1"):
            raise SystemExit(
                f"demo-model: models-service at {address(MODELS)} has no {target['type']} provider connection "
                f"{name} in this account; CREATE=1 makes it"
            )
        if gateway:
            save_staging_key(m, gateway_key)
        else:
            try:
                target["keyRef"] = key_for(m, target["baseUrl"], followed, before)
            except NoKeyToMoveWith:
                if not (to_fake and followed is not None):
                    raise
                print(
                    f"alias {alias}: left on {current['modelId']} at {address(theirs.get('baseUrl'))}; this run has "
                    f"no key for {address(target['baseUrl'])}, so it is not moved"
                )
                return 0
        was = dict(before) if before else None
        held = move(m, alias, target, before, name)
        provider = str(held["id"])
        if created:
            # A new alias (guardrail-check, for the guardrail checks) starts on the runtime alias's clearance; `default`
            # is the one every dev seed has.
            chat = data(m.get("/v1/models/aliases", params={"ids": "default"}))["data"][0]
            own_price = (chat["inputPerMillion"], chat["outputPerMillion"])
            price = STAGING_PRICE if gateway else PRICES.get(model_id)
            # A fake model takes the default alias's prices, and so does a model on the settings' server that has no
            # price here; an OpenAI model this table does not price is left unpriced and models-service refuses it
            # (price_required).
            if price is None and (to_fake or followed is not None):
                price = own_price
                if not to_fake:
                    print(f"alias {alias}: no price is listed for {model_id}; it takes the default alias's price")
            body = {"name": alias, "kind": "chat", "providerId": provider, "modelId": model_id}
            body |= {"clearedSensitivity": chat["clearedSensitivity"]}
            if price:
                body |= {"inputPerMillion": price[0], "outputPerMillion": price[1]}
            if effort := os.environ.get("EFFORT"):
                # The effort the alias sends when a request names none; a later switch of model keeps it.
                body["reasoningEffort"] = effort
            data(m.post("/v1/models/aliases", json=body))
            print(f"alias {alias}: created on {model_id} at {address(target['baseUrl'])}{paid_note(target)}")
            return 0
        # The serving version, which the versions list (oldest first, a page at a time) may not reach.
        current = data(m.get("/v1/models/aliases", params={"ids": alias}))["data"][0]
        repointed = was is None or differs(was, target)
        if not repointed and (current["modelId"], current.get("providerId", provider)) == (model_id, provider):
            # make up runs this on every start; a version per start would bury the ones a person made.
            print(
                f"alias {alias}: already v{current['version']} {model_id} on "
                f"{address(target['baseUrl'])}{paid_note(target)}"
            )
            return 0
        price_in, price_out = (
            STAGING_PRICE
            if gateway
            else PRICES.get(model_id, (current["inputPerMillion"], current["outputPerMillion"]))
        )
        made = data(
            m.post(
                f"/v1/models/aliases/{alias}/versions",
                json={
                    "providerId": provider,
                    "modelId": model_id,
                    "clearedSensitivity": current["clearedSensitivity"],
                    "inputPerMillion": str(Decimal(price_in)),
                    "outputPerMillion": str(Decimal(price_out)),
                    # A switch of model keeps the alias's reasoning effort. EFFORT= sets another;
                    # empty sends none, as gpt-5.5 refuses function tools with any effort on chat completions.
                    **(
                        {"reasoningEffort": effort}
                        if (effort := os.environ.get("EFFORT", current.get("reasoningEffort")))
                        else {}
                    ),
                },
            )
        )
    print(
        f"alias {alias}: v{current['version']} {current['modelId']} -> v{made['version']} {model_id} on "
        f"{address(target['baseUrl'])}{paid_note(target)}"
    )
    if model_id not in PRICES and not gateway:
        print(f"prices for {model_id} are not listed here; v{made['version']} keeps v{current['version']}'s")
    print(f"agents use {model_id} on their next turn; undo with `make demo-model MODEL=fake`")
    return 0


def one_line(failed: Exception) -> str:
    """What an error that nothing here expects is told as. Its own words can hold an address or a key, so it is named by
    its type and place."""
    if isinstance(failed, httpx.TransportError):
        return f"demo-model: a service of the stack does not answer ({type(failed).__name__}); see make health"
    here = [frame.lineno for frame in traceback.extract_tb(failed.__traceback__) if frame.filename == __file__]
    where = f" at line {here[-1]} of scripts/demo_model.py" if here else ""
    return f"demo-model: stopped by {type(failed).__name__}{where}"


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as unexpected:
        raise SystemExit(one_line(unexpected)) from None
