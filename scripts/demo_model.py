"""Points the local stack's chat alias at a real, cheap OpenAI model for a live demo, or back at the fake (`make
demo-model MODEL=<id>`, `make demo-model MODEL=fake`). Dev tooling only: it drives models-service's own admin routes
signed in as the first admin, the way an operator would, and changes nothing in any service's code.

  MODEL=<id>   rebinds provider connection `openai-local` to https://api.openai.com/v1 with credential name `openai`
               (the key models-service holds from OPS_MODEL_PROVIDER_KEYS) and adds a version of ALIAS on model <id>;
               the id must be one the key can use (GET /v1/models), checked first when OPENAI_API_KEY is set
  MODEL=fake   rebinds `openai-local` to the fake OpenAI (OPS_MODELS_FAKE_OPENAI_URL, else OPS_FAKE_OPENAI_PORT),
               making it when missing, and adds a version of ALIAS on the model id the alias is named after, which the
               fake's rules answer

  VIA=staging  reaches the model through staging's model gateway, for a machine that cannot call api.openai.com:
               rebinds `openai-local` to https://<staging app>.fly.dev/api/models/v1/models with the model key that
               `make model-key-create ENV=staging NAME=<name> CAP=<usd> RATE=<per minute>` saved in
               ~/.config/ops-ai/model-key-staging (the account's provider key `staging-gateway` is set from it on every
               run), and points ALIAS at staging's alias named MODEL (default `default`). The key is never printed and
               OpenAI is not asked about it; calls are billed to that key's cap on staging. `MODEL=fake` undoes it.

When OPENAI_API_TYPE or OPENAI_API_BASE (OPENAI_BASE_URL) set `openai-local`, MODEL=<id> names the model, or the
deployment on Azure, and only adds the alias version; the connection is left as the settings set it, and MODEL=fake is
refused.

Every alias version is immutable, so each switch adds one (asking for what the alias already serves changes nothing);
agents pick up the newest on their next turn. ALIAS names another alias (default `default`); `ALIAS=guardrail-check
MODEL=gpt-5.4-mini` gives the guardrail checks their own model, creating the alias when it does not exist yet. The
agent drafter runs on `builder` and needs gpt-5.4-mini or stronger (`ALIAS=builder MODEL=gpt-5.4-mini`); on a nano model
a draft stops half done. No key is ever printed: the provider connection stores only the credential's name.
"""

from __future__ import annotations

import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from ops_models.connection_settings import ModelConnectionSettings
from ops_models.seed import install_connection

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = os.environ.get("OPS_PLATFORM_URL") or f"http://127.0.0.1:{os.environ.get('OPS_PLATFORM_PORT', '8710')}"
MODELS = os.environ.get("OPS_MODELS_URL") or f"http://127.0.0.1:{os.environ.get('OPS_MODELS_PORT', '8730')}"
FAKE_PORT = os.environ.get("OPS_FAKE_OPENAI_PORT", "8746")
FAKE = os.environ.get("OPS_MODELS_FAKE_OPENAI_URL") or f"http://127.0.0.1:{FAKE_PORT}/v1"
OPENAI = "https://api.openai.com/v1"
# PROVIDER names another connection by id or name, so one alias can move to a real model while the rest stay on the
# fake (PROVIDER=assistant-model ALIAS=thinking); with CREATE=1 a missing one is made, pointing at the fake.
PROVIDER = os.environ.get("PROVIDER") or "openai-local"
KEY_REF = "openai"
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


def data(r: httpx.Response) -> Any:
    if r.status_code >= 400:
        raise SystemExit(
            f"demo-model: {r.request.method} {r.request.url.path} answered {r.status_code}: {r.text[:300]}"
        )
    return r.json()["data"]


def usable(model: str) -> None:
    """Refuses an id the key cannot use, when the key is at hand; models-service would only fail on the first turn."""
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        print("demo-model: OPENAI_API_KEY is not set here, so the model id is not checked against the key")
        return
    r = httpx.get(f"{OPENAI}/models", headers={"Authorization": f"Bearer {key}"}, timeout=20)
    if r.status_code != 200:
        raise SystemExit(f"demo-model: OpenAI refused the model list ({r.status_code}); check the key")
    ids = {m["id"] for m in r.json()["data"]}
    if model not in ids:
        near = sorted(i for i in ids if "mini" in i or "nano" in i)
        raise SystemExit(f"demo-model: the key cannot use {model}; cheap ones it can: {', '.join(near)}")


def save_account_key(m: httpx.Client, name: str | None) -> None:
    """Saves OPENAI_API_KEY as the account's provider key `name` when it holds none. An alias made in the account
    (every alias here, since the shared defaults are moved through account copies) reads its key from the account's
    provider keys; the settings fallback answers only the install's shared scope, so without this the first call on
    the alias is refused 503 provider_key_missing."""
    key = os.environ.get("OPENAI_API_KEY")
    if not name or not key:
        return
    if data(m.get("/v1/provider-keys", params={"ids": name}))["data"]:
        return
    data(m.put(f"/v1/provider-keys/{name}", json={"value": key}))
    print(f"provider key {name}: saved for the account from OPENAI_API_KEY")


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


def main() -> int:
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
        # The install's shared aliases (default, assistant) belong to no account: models-service start-up writes them
        # and an account moves one by making an alias of its own with the same name, which then serves in its place.
        on_shared = False
        if found.status_code == 200:
            on_shared = bool(data(m.get("/v1/models/aliases", params={"ids": alias}))["data"][0].get("shared"))
        if on_shared:
            if install_connection(ModelConnectionSettings()) is not None:
                print(
                    f"alias {alias}: the install's shared default follows OPENAI_API_TYPE / OPENAI_API_BASE; left as is"
                )
                return 0
            shared = m.get("/v1/models/providers/shared")
            # Only a holder of install.manage sees where the shared connection calls; for anyone else the dev
            # start-up's fake is the one thing it can be.
            where = shared.json()["data"].get("baseUrl") if shared.status_code == 200 else None
            if to_fake and where in (None, FAKE):
                print(f"alias {alias}: the install's shared default, served on the fake by models-service start-up")
                return 0
            created = True
        # PROVIDER is a connection's id or its name: `ids` finds the one, `search` the other.
        listed = data(m.get("/v1/models/providers", params={"ids": PROVIDER}))["data"]
        listed += data(m.get("/v1/models/providers", params={"search": PROVIDER}))["data"]
        before = next((p for p in listed if PROVIDER in (p["id"], p.get("name"))), None)
        # MODEL=fake makes a missing connection too: it needs no key, and `make up` stopped here on a box whose models
        # database had lost the connection its aliases were bound to.
        if before is None and (os.environ.get("CREATE") == "1" or on_shared or to_fake):
            body = {"name": PROVIDER, "type": "openai-compatible", "baseUrl": FAKE}
            made = data(m.post("/v1/models/providers", json=body))
            print(f"provider {PROVIDER}: created on the fake as {made['id']}")
            before = data(m.get("/v1/models/providers", params={"ids": made["id"]}))["data"][0]
        if before is None:
            raise SystemExit(
                f"demo-model: models-service at {MODELS} has no provider connection {PROVIDER} in this account; "
                "CREATE=1 makes it"
            )
        provider = str(before["id"])
        # OPENAI_API_TYPE or OPENAI_API_BASE (OPENAI_BASE_URL) set: the dev seed points the connection at that endpoint
        # on every start, so it is left as it is and only the alias moves (onto a deployment, on Azure).
        settled = install_connection(ModelConnectionSettings()) is not None
        if settled and to_fake:
            raise SystemExit(
                f"demo-model: {PROVIDER} follows OPENAI_API_TYPE / OPENAI_API_BASE; unset them and restart "
                "models-service to use the fake"
            )
        if gateway and settled:
            raise SystemExit(
                f"demo-model: {PROVIDER} follows OPENAI_API_TYPE / OPENAI_API_BASE; unset them and restart "
                "models-service to use VIA=staging"
            )
        if gateway:
            # The model is staging's alias name, not an OpenAI id, so OpenAI is not asked about it.
            base_url, key_ref, model_id = gateway, STAGING_KEY_REF, model
        elif settled:
            base_url, key_ref, model_id = before["baseUrl"], before["keyRef"], model
        else:
            base_url, key_ref, model_id = (FAKE, None, alias) if to_fake else (OPENAI, KEY_REF, model)
            if not to_fake:
                usable(model)
        if gateway:
            save_staging_key(m, gateway_key)
        else:
            save_account_key(m, key_ref)
        if created:
            # A new alias (guardrail-check, for the guardrail checks) starts on the runtime alias's clearance; `default`
            # is the one every dev seed has.
            chat = data(m.get("/v1/models/aliases", params={"ids": "default"}))["data"][0]
            # A fake model takes the default alias's prices; a real model this table does not price is left unpriced and
            # models-service refuses it (price_required).
            price = (
                STAGING_PRICE
                if gateway
                else PRICES.get(model_id) or ((chat["inputPerMillion"], chat["outputPerMillion"]) if to_fake else None)
            )
            body = {"name": alias, "kind": "chat", "providerId": provider, "modelId": model_id}
            body |= {"clearedSensitivity": chat["clearedSensitivity"]}
            if price:
                body |= {"inputPerMillion": price[0], "outputPerMillion": price[1]}
            if effort := os.environ.get("EFFORT"):
                # The effort the alias sends when a request names none; a later switch of model keeps it.
                body["reasoningEffort"] = effort
            data(m.post("/v1/models/aliases", json=body))
            print(f"alias {alias}: created on {model_id}")
        # The serving version, which the versions list (oldest first, a page at a time) may not reach.
        current = data(m.get("/v1/models/aliases", params={"ids": alias}))["data"][0]
        chosen = current.get("providerId")
        # An alias left on a connection that no longer exists is no one's choice: it moves with the rest.
        if (
            os.environ.get("KEEP_ADMIN_CHOICE") == "1"
            and chosen not in (None, provider)
            and data(m.get("/v1/models/providers", params={"ids": chosen}))["data"]
        ):
            # make up passes this: an alias an admin pointed at another connection (the console's model setup) stays
            # there; only `make demo-model` itself moves it.
            print(f"alias {alias}: left on the model an admin chose ({current['modelId']})")
            return 0
        same = (before["baseUrl"], before["keyRef"], current["modelId"], current.get("providerId", provider))
        if same == (base_url, key_ref, model_id, provider):
            # make up runs this on every start; a version per start would bury the ones a person made.
            print(f"alias {alias}: already v{current['version']} {model_id} on {base_url}")
            return 0
        if not settled:
            data(m.put(f"/v1/models/providers/{provider}", json={"baseUrl": base_url, "keyRef": key_ref}))
        if created:
            print(f"agents use {model_id} for {alias} on their next turn")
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
    was = f"{before['baseUrl']} (key {before['keyRef'] or 'none'})"
    print(f"provider {PROVIDER}: {was} -> {base_url} (key {key_ref or 'none'})")
    print(f"alias {alias}: v{current['version']} {current['modelId']} -> v{made['version']} {model_id}")
    if model_id not in PRICES and not gateway:
        print(f"prices for {model_id} are not listed here; v{made['version']} keeps v{current['version']}'s")
    print(f"agents use {model_id} on their next turn; undo with `make demo-model MODEL=fake`")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
