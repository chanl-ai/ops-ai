"""uc-992 a rate-limited model call is retried and answered once, api layer.

Doc: docs/usecases/models-service/a-rate-limited-model-call-is.md.
"""

from __future__ import annotations

import json
import secrets
import tempfile
from pathlib import Path

import httpx
from usecase_harness import TEAM, check, data, every_page, fake_openai, finish, models, service_headers

SERVICE = service_headers("models")
RUNTIME_KEY = "mk_dev_agents"  # models-service's dev seed: agents-service's own key
TAG = secrets.token_hex(3)


def alias_on(api: httpx.Client, provider_id: str, model: str) -> str:
    """An alias of the account's on the fake's `model`; its name."""
    name = f"retry-{TAG}-{model.split('-')[1]}"
    body = {"name": name, "providerId": provider_id, "modelId": model, "clearedSensitivity": "internal"}
    r = api.post("/v1/models/aliases", json={**body, "inputPerMillion": "1.25", "outputPerMillion": "10"}, headers=TEAM)
    check(f"alias {name} on {model} is created", r.status_code == 201, r.text[:200])
    return name


def ask(api: httpx.Client, alias: str) -> httpx.Response:
    body = {"model": alias, "messages": [{"role": "user", "content": "Is wire W-1001 still pending?"}]}
    auth = {"Authorization": f"Bearer {RUNTIME_KEY}", "X-Tenant-Id": "local"}
    return api.post("/v1/models/chat/completions", json=body, headers=auth)


folder = Path(tempfile.mkdtemp(prefix="uc-992-"))
(folder / "script.json").write_text(json.dumps({"rules": []}))

with (
    fake_openai(folder) as fake_url,
    models({"OPS_MODELS_FAKE_OPENAI_URL": fake_url, "OPS_MODELS_CALL_THROUGH_LITELLM": "true"}) as models_url,
    httpx.Client(base_url=models_url, timeout=60) as api,
):
    conn = {"name": f"fake-{TAG}", "type": "openai-compatible", "baseUrl": fake_url}
    made = api.post("/v1/models/providers", json=conn, headers=TEAM)
    check("1 the account connects the fake OpenAI", made.status_code == 201, made.text[:200])
    provider_id = data(made)["id"]

    # The fake refuses a `throttled-<n>-` model with a 429 on its first n requests, then answers.
    once = alias_on(api, provider_id, f"throttled-1-{TAG}")
    answered = ask(api, once)
    check(
        "2 a call the provider refuses once with a 429 is retried and answered",
        answered.status_code == 200 and "heard" in answered.json()["choices"][0]["message"]["content"],
        answered.text[:300],
    )

    # The non-vacuous check: past the two retries the limit reaches the caller, so step 2's answer was a retry.
    always = alias_on(api, provider_id, f"throttled-9-{TAG}")
    limited = ask(api, always)
    check(
        "3 a call the provider keeps refusing gets 429 provider_rate_limited with the provider's Retry-After",
        limited.status_code == 429
        and limited.json()["error"]["code"] == "provider_rate_limited"
        and limited.headers.get("retry-after") == "0",
        (limited.status_code, limited.text[:200], dict(limited.headers)),
    )

    logged = every_page(api, "/v1/models/calls", headers=SERVICE, alias=once)
    check(
        "4 the call log lists the retried call once, answered",
        [(c["outcome"], c["providerModel"]) for c in logged] == [("ok", f"throttled-1-{TAG}")],
        logged,
    )

finish()
