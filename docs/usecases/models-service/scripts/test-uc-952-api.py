# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-952 Every account chats on the install's shared default model, api layer:
docs/usecases/models-service/every-account-chats-on-the-install.md, steps 1-6.

One install in multi mode with public sign-up off: `local` is the install's own account, `alder` and `birch` are two
more, written by platform-service's seed command. models-service serves the fake model (OPENAI_API_BASE,
OPS_PROVIDER_MODEL_ID, OPS_PRICES) as the shared default; agents-service runs its turns through it on its own model
key. Alder also gets a second fake with a key, as an account's own model."""

from __future__ import annotations

import os
import tempfile
from contextlib import ExitStack
from decimal import Decimal
from pathlib import Path

import httpx
from shared_default import (
    AGENTS_KEY,
    AUTH,
    EXTRACT_KEY,
    MODE,
    admin_of,
    builder_of,
    code_of,
    holder,
    make_account,
    model_call,
    models_with,
    received,
)
from usecase_harness import AGENTS_PORT, agents, check, data, every_page, fake_openai, finish, platform

OWN_KEY = "sk-alder-uc952-0123456789"
ALDER, BIRCH = "acct_alder", "acct_birch"
COMPLETIONS = "/v1/models/chat/completions"


def folder() -> Path:
    return Path(tempfile.mkdtemp(prefix="uc952-fake-"))


with ExitStack() as stack:
    shared_v1 = stack.enter_context(fake_openai(folder()))
    public, _inner = stack.enter_context(platform(env=MODE))
    for slug, tenant in (("alder", ALDER), ("birch", BIRCH)):
        made = make_account(slug, tenant)
        check(f"0 account {slug} is written", made.returncode == 0, (made.stdout + made.stderr)[-300:])
    base = stack.enter_context(models_with(shared_v1, agents_port=AGENTS_PORT))
    m = stack.enter_context(httpx.Client(base_url=base, timeout=60))
    # Alder's own model: a second fake that answers only Alder's key, so a call that reaches it was signed with it.
    os.environ["FAKE_OPENAI_API_KEY"] = OWN_KEY
    own_v1 = stack.enter_context(fake_openai(folder()))
    os.environ.pop("FAKE_OPENAI_API_KEY")
    api = stack.enter_context(agents(models_url=base, models_key=AGENTS_KEY, model_alias="default", env=AUTH))

    admin_a, admin_b = admin_of(public, "alder"), admin_of(public, "birch")
    owner = holder(public)
    builder_b = builder_of(public, "birch")

    # 1. Birch has made no model of its own; a member's chat turn is still answered, on the install's model.
    before = len(received(shared_v1))
    made_agent = api.post("/v1/agents", json={"name": "Claims Helper", "role": "Answers claims"}, headers=builder_b)
    agent_id = (data(made_agent) or {}).get("id")
    turn = api.post(f"/v1/agents/{agent_id}/test", json={"message": "Summarise claim CLM-77"}, headers=builder_b)
    rows = every_page(m, "/v1/models/calls", headers=admin_b)
    check(
        "1 a member of an account with no model of its own is answered by the install's, and the row says so",
        turn.status_code == 200
        and len(received(shared_v1)) == before + 1
        and any(r.get("alias") == "default" and r.get("servedByShared") is True for r in rows),
        {"agent": made_agent.text[:200], "turn": turn.text[:200], "rows": rows[:2]},
    )

    # 3. An account's own alias wins for that account only, and goes back to the shared one when it is deleted.
    own = {
        "name": "alder-own",
        "type": "openai-compatible",
        "baseUrl": own_v1,
        "keyRef": "UC952_ALDER",
        "secrets": {"apiKey": OWN_KEY},
    }
    own_id = (data(m.post("/v1/models/providers", json=own, headers=admin_a)) or {}).get("id")
    version = {
        "providerId": own_id,
        "modelId": "alder-model",
        "clearedSensitivity": "confidential",
        "inputPerMillion": "1",
        "outputPerMillion": "1",
    }
    picked = m.post("/v1/models/aliases", json={"name": "default", **version}, headers=admin_a)
    if picked.status_code == 409:
        picked = m.post("/v1/models/aliases/default/versions", json=version, headers=admin_a)
    own_before, shared_before = len(received(own_v1)), len(received(shared_v1))
    mine = m.post(COMPLETIONS, **model_call(ALDER))
    shared_row = data(m.get("/v1/models/providers/shared", headers=owner)) or {}
    shared_id = shared_row.get("id") or "prov_shared_missing"
    borrowed = m.post(
        "/v1/models/aliases",
        json={"name": "alder-borrow", **{**version, "providerId": shared_id, "modelId": "fake-chat"}},
        headers=admin_a,
    )
    theirs = m.post(COMPLETIONS, **model_call(BIRCH))
    listed = every_page(m, "/v1/models/aliases", headers=admin_b)
    defaults = [a for a in listed if a.get("name") == "default"]
    dropped = m.delete("/v1/models/aliases/default", headers=admin_a)
    back = m.post(COMPLETIONS, **model_call(ALDER))
    check(
        "3 an account's own default wins for it alone, cannot be bound to the shared connection, and the shared one "
        "answers again once it is deleted",
        picked.status_code in (200, 201)
        and mine.status_code == 200
        and len(received(own_v1)) == own_before + 1
        and (borrowed.status_code, code_of(borrowed)) == (404, "provider_not_found")
        and theirs.status_code == 200
        and len(defaults) == 1
        and defaults[0].get("shared") is True
        and not any(a.get("providerName") == "alder-own" for a in listed)
        and dropped.status_code == 204
        and back.status_code == 200
        and len(received(shared_v1)) == shared_before + 2,
        {
            "picked": picked.text[:150],
            "mine": mine.status_code,
            "borrowed": borrowed.text[:150],
            "theirs": theirs.text[:150],
            "defaults": defaults,
            "dropped": dropped.status_code,
            "back": back.text[:150],
        },
    )

    # 6. A shared call is priced under the caller, spends that account's share and stops at its limit; Alder's totals
    # do not move; an alias with no price is refused while the key carries a limit.
    alder_rows = len(every_page(m, "/v1/models/calls", headers=admin_a, keyId="files:extract"))
    unpriced = m.post(COMPLETIONS, **model_call(BIRCH, "assistant", EXTRACT_KEY))
    statuses: list[int] = []
    refused: httpx.Response | None = None
    for _ in range(80):
        answer = m.post(COMPLETIONS, **model_call(BIRCH, "default", EXTRACT_KEY))
        statuses.append(answer.status_code)
        if answer.status_code != 200:
            refused = answer
            break
    birch_rows = [r for r in every_page(m, "/v1/models/calls", headers=admin_b) if r.get("keyId") == "files:extract"]
    check(
        "4 shared calls cost money under the calling account, stop at its budget, leave other accounts alone, and an "
        "unpriced alias is refused under a limit",
        (unpriced.status_code, code_of(unpriced)) == (422, "no_price")
        and refused is not None
        and (refused.status_code, code_of(refused)) == (429, "tenant_budget_exhausted")
        and bool(birch_rows)
        and all(Decimal(str(r["cost"])) > 0 for r in birch_rows if r.get("outcome") == "ok")
        and len(every_page(m, "/v1/models/calls", headers=admin_a, keyId="files:extract")) == alder_rows,
        {
            "unpriced": unpriced.text[:200],
            "statuses": statuses[-3:],
            "refused": refused.text[:200] if refused is not None else None,
            "rows": birch_rows[:2],
        },
    )

    # 2. The account never reads the install's endpoint, region or key name; its admin cannot reach the install
    # routes; a missing shared key says only that the install's model is not set up; the reserved id calls nothing.
    sentinels = [shared_v1.removesuffix("/v1").removeprefix("http://"), "UC952_ABSENT"]
    sentinels += [str(shared_row[k]) for k in ("baseUrl", "region", "keyRef") if shared_row.get(k)]
    read = [
        m.get("/v1/models/providers", headers=admin_b),
        m.get("/v1/models/aliases", headers=admin_b),
        m.get("/v1/models/aliases/default/versions", headers=admin_b),
        m.get("/v1/models/aliases/default/knobs", headers=admin_b),
        m.get("/v1/provider-keys", headers=admin_b),
    ]
    install_routes = [
        m.get("/v1/models/providers", params={"scope": "install"}, headers=admin_b),
        m.get("/v1/provider-keys", params={"scope": "install"}, headers=admin_b),
        m.post(
            "/v1/provider-keys/UC952_PROBE/check",
            params={"scope": "install"},
            json={"provider": "openai-compatible", "endpoint": shared_v1},
            headers=admin_b,
        ),
        m.get(
            "/v1/provider-keys/UC952_PROBE/models",
            params={"scope": "install", "provider": "openai-compatible", "endpoint": shared_v1},
            headers=admin_b,
        ),
    ]
    moved = m.put(
        f"/v1/models/providers/{shared_id}",
        params={"scope": "install"},
        json={"baseUrl": shared_v1, "keyRef": "UC952_ABSENT"},
        headers=owner,
    )
    missing = m.post(COMPLETIONS, **model_call(BIRCH))
    reserved = m.post(COMPLETIONS, **model_call("_install"))
    log = m.get("/v1/models/calls", headers=admin_b)
    everything = " ".join(r.text for r in [*read, *install_routes, missing, reserved, log])
    check(
        "2 an account reads nothing of the install's endpoint, region or key name, cannot use the install routes, "
        "and a missing shared key and a reserved caller are refused in plain words",
        [r.status_code for r in install_routes] == [403, 403, 403, 403]
        and moved.status_code == 200
        and (missing.status_code, code_of(missing)) == (503, "shared_model_unavailable")
        and "not set up" in missing.text
        and (reserved.status_code, code_of(reserved)) == (400, "tenant_required")
        and not any(s in everything for s in sentinels),
        {
            "install_routes": [r.status_code for r in install_routes],
            "moved": moved.text[:150],
            "missing": missing.text[:200],
            "reserved": reserved.text[:150],
            "leaked": [s for s in sentinels if s in everything],
        },
    )

finish()
