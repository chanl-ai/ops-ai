"""Points the `default` model alias (or another) at a provider and issues a model key with a spending cap, through
models-service's own routes. The connection and the alias are the account's, so they are made as its first admin, who
signs in (the password is read from stdin, never from the command line); the key is issued with models-service's
admin token, signed with agents-service's own key (OPS_SERVICE_SIGNING_KEY), so run it where agents-service runs
(`fly ssh console -a <agents app>`, `docker compose run --rm agents`, `kubectl exec -i deploy/agents`).

    printf '%s\n' "$ADMIN_PASSWORD" | OPS_INSTALL_ADMIN_EMAIL=<first admin> python deploy/fly/connect_model.py \
        --models-url <models-service URL> --base-url <provider base URL>/v1 --key-ref provider --alias default \
        --model <provider model id> --budget 25 --key-id purpose:agents --password-stdin

Prices (`--input-price` and `--output-price`, per million tokens) are optional as a pair: leave both out and
models-service uses the model catalog's price; give both for a model the catalog does not list.

For an Azure OpenAI resource add `--type azure-openai --api-version <v1 or a date> --region <region>`, with the
resource's endpoint as `--base-url` and the deployment as `--model`; all four default from OPENAI_API_TYPE,
OPENAI_API_BASE, OPENAI_API_VERSION and OPENAI_API_REGION.

`--key-ref` names a model provider key saved on Settings > Workspace > Models; the key itself never passes through
here. A second run rebinds the connection, adds an alias version and leaves an existing key alone. The key's secret is
printed once: set it as the service's OPS_MODELS_KEY, which models-service refuses once the key's budget is spent.
An admin changes the model later on Settings > Workspace > Models.

`--keys-only --secrets-file <path> --budget <n>` issues only the keys (purpose:agents, purpose:documents) and leaves
the provider and the aliases as they are, for an install whose models database was rebuilt and lost its keys while the
services still present the old ones. It writes OPS_MODELS_KEY_AGENTS, OPS_MODELS_KEY_KB (agents' value) and
OPS_MODELS_KEY_DOCUMENTS to that file as NAME=value lines and prints only its status on stderr; the file is a new one
with mode 600 that replaces whatever was at the path. `--keys-only` without `--secrets-file` is refused, so a key value
never reaches stdout. A purpose whose current secrets models-service accepts is left alone.
`make stg-model-keys` runs it on the staging machine and sets the Fly secrets from that file.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import os
import sys
from typing import Any

import httpx

from ops_identity import mint_service_token
from ops_identity.service_keys import service_signer
from ops_models.connection_settings import ModelConnectionSettings
from ops_service_kit.settings import Settings

KEY_ID = "purpose:agents"


def _check(r: httpx.Response, *ok: int) -> dict[str, Any]:
    if r.status_code not in ok:
        sys.exit(f"{r.request.method} {r.request.url.path}: {r.status_code} {r.text}")
    return r.json() if r.content else {}


def _error_code(r: httpx.Response) -> str | None:
    try:
        return r.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return None


# Each purpose key and the environment names the services present its value under. kb-service spends on agents' key,
# so it holds the same value (deploy/fly/processes.toml maps each name to the OPS_MODELS_KEY of the process that
# presents it). Named for the names, not the values: a static scan takes a name with "secret" in it for a value.
PURPOSE_ENV_NAMES = {
    "purpose:agents": ("OPS_MODELS_KEY_AGENTS", "OPS_MODELS_KEY_KB"),
    "purpose:documents": ("OPS_MODELS_KEY_DOCUMENTS",),
}


def _write_private(path: str, lines: list[str]) -> None:
    """Writes `lines` to a new file at `path` that has mode 600 before its first byte, so no other user on the machine
    can read them. Whatever was at `path` is removed first: opening it would keep an existing file's mode (a 644 file
    stays readable while the values are written) and follow a symlink to write the values into its target."""
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    # O_EXCL refuses any entry that appears after the unlink, a symlink included; O_NOFOLLOW is the second guard.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("".join(f"{line}\n" for line in lines))


def keys_only(a: argparse.Namespace, settings: Settings) -> None:
    """Issues the purpose keys whose secrets models-service does not accept and hands each value over as a NAME=value
    line in the `--secrets-file` (the caller reads it, so no value reaches a log or a terminal); main() refuses the
    run without one. Status is on stderr, which the caller shows. A key that exists but whose secret nobody holds (an
    import that failed after the first run issued it) is rotated with no overlap, so the old secret stops working;
    a rotation keeps the key's budget and spend, so `--budget` does not apply to it. Keys whose current secrets work
    are left alone: a rotation would break the running services until they restart."""
    # The probe is the one check_model_keys.py runs on every deploy; both are uploaded to the machine together.
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import check_model_keys  # noqa: PLC0415 - deploy/fly, on the path above

    wanted = [a.key_id] if a.key_id else list(PURPOSE_ENV_NAMES)
    unknown = [k for k in wanted if k not in PURPOSE_ENV_NAMES]
    if unknown:
        sys.exit(f"--keys-only issues {' and '.join(PURPOSE_ENV_NAMES)}, not {', '.join(unknown)}")
    token = mint_service_token(
        service_signer(settings),
        service="agents",
        audience="models",
        tenant_id=os.environ.get("OPS_BOOTSTRAP_TENANT_ID"),
        ttl_s=300,
    )
    lines: list[str] = []
    with httpx.Client(base_url=a.models_url, headers={"Authorization": f"Bearer {token}"}, timeout=15) as c:
        for purpose in wanted:
            names = PURPOSE_ENV_NAMES[purpose]
            held = [os.environ.get(n, "") for n in names]
            try:
                works = all(h and check_model_keys.accepted(*check_model_keys.probe(a.models_url, h)) for h in held)
            except OSError as e:
                sys.exit(f"models-service at {a.models_url} did not answer ({type(e).__name__})")
            if works:
                print(f"key {purpose}: left alone; the secrets this machine holds work", file=sys.stderr)
                continue
            made = c.post("/v1/models/keys", json={"id": purpose, "kind": "purpose", "budget": a.budget})
            existed = made.status_code == 409
            if existed:
                made = c.post(f"/v1/models/keys/{purpose}/rotate", json={"overlapSeconds": 0})
            issued = _check(made, 200, 201)["data"]["secret"]
            # After the answer is checked, so a refused rotation never reads as done.
            if existed:
                print(
                    f"key {purpose}: rotated; the old secret no longer works, and the key keeps its budget and "
                    "spend, so BUDGET does not apply to it",
                    file=sys.stderr,
                )
            else:
                print(f"key {purpose}: issued", file=sys.stderr)
            lines += [f"{name}={issued}" for name in names]
    _write_private(a.secrets_file, lines)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--models-url", default=os.environ.get("OPS_MODELS_URL", "http://127.0.0.1:8730"))
    p.add_argument("--platform-url", default=os.environ.get("OPS_PLATFORM_URL", "http://platform:8710"))
    p.add_argument(
        "--admin-email",
        default=os.environ.get("OPS_INSTALL_ADMIN_EMAIL") or os.environ.get("OPS_BOOTSTRAP_ADMIN_EMAIL"),
        help="the first admin, who connects the account's model; OPS_INSTALL_ADMIN_EMAIL",
    )
    p.add_argument("--password-stdin", action="store_true", help="read the admin's password from the first stdin line")
    p.add_argument("--provider", default="provider", help="connection name")
    # Defaults from the install's model settings (OPENAI_API_TYPE, OPENAI_API_BASE, OPENAI_API_VERSION,
    # OPENAI_API_REGION), which ModelConnectionSettings has already checked.
    settings, install = Settings(), ModelConnectionSettings()
    azure = install.openai_api_type == "azure"
    p.add_argument(
        "--type",
        default="azure-openai" if azure else "openai-compatible",
        choices=("openai-compatible", "azure-openai"),
        help="azure-openai for an Azure OpenAI resource; defaults from OPENAI_API_TYPE",
    )
    p.add_argument(
        "--base-url",
        default=install.openai_api_base,
        help="an openai-compatible endpoint's base URL ending in /v1, or an Azure resource's endpoint; OPENAI_API_BASE",
    )
    p.add_argument("--api-version", default=install.openai_api_version, help="azure-openai: v1 or a dated version")
    p.add_argument("--region", default=install.openai_api_region, help="azure-openai: the resource's region")
    p.add_argument("--key-ref", default=None, help="name in OPS_MODEL_PROVIDER_KEYS; omit for a keyless endpoint")
    p.add_argument("--alias", default=None, help="agents-service's OPS_MODEL_ALIAS, or another an agent names")
    p.add_argument(
        "--keys-only",
        action="store_true",
        help="issue the model keys the services present and nothing else: no sign-in, connection or alias; "
        "needs --secrets-file",
    )
    p.add_argument(
        "--secrets-file",
        default=None,
        help="required with --keys-only: write the NAME=value lines to this file, a new one with mode 600 that "
        "replaces whatever is at the path; no value goes to stdout",
    )
    p.add_argument(
        "--model",
        default=os.environ.get("OPS_PROVIDER_MODEL_ID"),
        help="the provider's model id; defaults to the OPS_PROVIDER_MODEL_ID secret",
    )
    p.add_argument("--sensitivity", default="confidential")
    p.add_argument("--input-price", default=None, help="per million input tokens; with --output-price, or neither")
    p.add_argument("--output-price", default=None, help="per million output tokens; with --input-price, or neither")
    p.add_argument("--budget", required=True, help="the key's spending cap")
    p.add_argument(
        "--key-id",
        default=None,
        help="the model key to issue: purpose:agents (the default) for agents-service, purpose:documents for "
        "documents-service; with --keys-only both unless one is named",
    )
    a = p.parse_args()
    if a.keys_only:
        if not a.secrets_file:
            p.error("--keys-only needs --secrets-file: the key values go to that file, never to stdout or a terminal")
        keys_only(a, settings)
        return
    if not a.alias:
        p.error("--alias is required unless --keys-only")
    a.key_id = a.key_id or KEY_ID
    if not a.model:
        sys.exit("name the provider's model with --model or the OPS_PROVIDER_MODEL_ID secret; on Azure, the deployment")
    if not a.base_url:
        sys.exit("name the endpoint with --base-url or OPENAI_API_BASE")
    a.input_price, a.output_price = a.input_price or None, a.output_price or None  # "" is unset
    if (a.input_price is None) != (a.output_price is None):
        sys.exit("give both --input-price and --output-price, or neither (the model catalog's price is used)")
    prices = {} if a.input_price is None else {"inputPerMillion": a.input_price, "outputPerMillion": a.output_price}
    where = {"baseUrl": a.base_url, "keyRef": a.key_ref}
    if a.type == "azure-openai":
        where |= {"apiVersion": a.api_version, "region": a.region}

    if not a.admin_email or not a.password_stdin:
        sys.exit(
            "connect as the first admin: set OPS_INSTALL_ADMIN_EMAIL and pass the password on stdin (--password-stdin)"
        )
    # At a terminal it asks without echo; piped, it reads the first line.
    password = getpass.getpass("first admin's password: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
    if not password:
        sys.exit(
            "the first admin's password came empty on stdin: connecting signs in as that admin; give the current "
            "password (install.sh: --admin-password-file, or OPS_BOOTSTRAP_ADMIN_PASSWORD in the settings file)"
        )
    signed = httpx.post(
        f"{a.platform_url}/v1/auth/sign-in", json={"email": a.admin_email, "password": password}, timeout=20
    )
    if signed.status_code != 200:
        sys.exit(f"the first admin's sign-in answered {signed.status_code}")
    session = signed.json()["data"]
    principal = session["principal"]
    team = principal.get("teamId") or next(iter(principal.get("teamIds") or []), None)
    admin = {"Authorization": f"Bearer {session['token']}", **({"X-Team-Id": team} if team else {})}
    signer = service_signer(settings)
    token = mint_service_token(
        signer, service="agents", audience="models", tenant_id=os.environ.get("OPS_BOOTSTRAP_TENANT_ID"), ttl_s=300
    )
    with httpx.Client(base_url=a.models_url, headers=admin, timeout=15) as c:
        made = c.post("/v1/models/providers", json={"name": a.provider, "type": a.type, **where})
        if made.status_code == 409:
            found = _check(c.get("/v1/models/providers", params={"search": a.provider}), 200)["data"]["data"]
            pid = next(x["id"] for x in found if x["name"] == a.provider)
            _check(c.put(f"/v1/models/providers/{pid}", json=where), 200)
            print(f"provider {a.provider}: rebound to {a.base_url}")
        else:
            pid = _check(made, 201)["data"]["id"]
            print(f"provider {a.provider}: created at {a.base_url}")
        version = {
            "providerId": pid,
            "modelId": a.model,
            "clearedSensitivity": a.sensitivity,
            **prices,
        }
        alias = c.post("/v1/models/aliases", json={"name": a.alias, "kind": "chat", **version})
        if alias.status_code == 409:
            alias = c.post(f"/v1/models/aliases/{a.alias}/versions", json=version)
        if alias.status_code == 422 and _error_code(alias) == "price_required":
            given = (
                f"a price of {a.input_price}/{a.output_price} was given, and a zero price is refused for a model "
                "the catalog does not list as free (an old answers file may still hold 0/0)"
                if a.input_price is not None
                else "no price was given"
            )
            sys.exit(
                f"{a.model} has no price in the model catalog and {given}: set MODEL_INPUT_PRICE and "
                "MODEL_OUTPUT_PRICE (install.sh: --model-input-price and --model-output-price; this script: "
                "--input-price and --output-price, per million tokens) and run again"
            )
        ref = _check(alias, 201)["data"]
        print(f"alias {ref['name']}: version {ref['version']} on {a.model}")
        service = {"Authorization": f"Bearer {token}"}
        key = c.post("/v1/models/keys", json={"id": a.key_id, "kind": "purpose", "budget": a.budget}, headers=service)
        if key.status_code == 409:
            print(f"key {a.key_id}: exists; OPS_MODELS_KEY stays as set (rotate it through models-service to replace)")
            return
        secret = _check(key, 201)["data"]["secret"]
        print(f"key {a.key_id}: budget {a.budget}. Set it now; it is not shown again:")
        print(f"OPS_MODELS_KEY={secret}")


if __name__ == "__main__":
    main()
