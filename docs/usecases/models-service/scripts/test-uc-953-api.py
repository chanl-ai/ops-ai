# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-953 Only the install's holder changes the shared default model, api layer:
docs/usecases/models-service/only-the-install-s-holder-changes.md, steps 1-3.

The install of uc-952 (platform-service in multi mode with `local` as its own account, one more account `birch`, the fake
model as the install's model), restarted by hand where the use case needs it: models-service with public sign-up on,
then off again, on one database."""

from __future__ import annotations

import tempfile
from contextlib import ExitStack
from pathlib import Path

import httpx
from shared_default import (
    MODE,
    admin_of,
    code_of,
    holder,
    make_account,
    model_call,
    models_with,
    owner_of,
)
from usecase_harness import check, data, every_page, fake_openai, finish, platform, service_headers, until

BIRCH = "acct_birch"
COMPLETIONS = "/v1/models/chat/completions"
CHANGE = {
    "modelId": "fake-chat",
    "clearedSensitivity": "confidential",
    "inputPerMillion": "20000",
    "outputPerMillion": "20000",
}

with ExitStack() as stack:
    shared_v1 = stack.enter_context(fake_openai(Path(tempfile.mkdtemp(prefix="uc953-fake-"))))
    public, _inner = stack.enter_context(platform(env=MODE))
    made = make_account("birch", BIRCH)
    check("0 account birch is written", made.returncode == 0, (made.stdout + made.stderr)[-300:])
    admin_b, owner_b, owner = admin_of(public, "birch"), owner_of(public, "birch"), holder(public)

    # 4. Public sign-up on: no call, list or page reaches the shared rows, which stay stored; off again, they answer
    # with no key typed.
    with models_with(shared_v1) as base, httpx.Client(base_url=base, timeout=60) as m:
        first = m.post(COMPLETIONS, **model_call(BIRCH))
    with models_with(shared_v1, signup=True) as base, httpx.Client(base_url=base, timeout=60) as m:
        hosted = m.post(COMPLETIONS, **model_call(BIRCH))
        hosted_list = every_page(m, "/v1/models/aliases", headers=admin_b)
        hosted_card = m.get("/v1/models/providers/shared", headers=admin_b)
    with models_with(shared_v1) as base, httpx.Client(base_url=base, timeout=60) as m:
        again = m.post(COMPLETIONS, **model_call(BIRCH))
        shared_id = (data(m.get("/v1/models/providers/shared", headers=owner)) or {}).get("id") or "prov_missing"
        check(
            "1 with public sign-up on no call, list or page reaches the shared default, and off again it answers with "
            "no key typed",
            first.status_code == 200
            and (hosted.status_code, code_of(hosted)) == (404, "alias_not_found")
            and not any(a.get("shared") for a in hosted_list)
            and (hosted_card.status_code, code_of(hosted_card)) == (404, "shared_default_off")
            and again.status_code == 200,
            {
                "first": first.status_code,
                "hosted": hosted.text[:150],
                "listed": hosted_list[:2],
                "card": hosted_card.text[:150],
                "again": again.text[:150],
            },
        )

        # 5. Only the install account's Owner changes it; another account's Owner and a service token are refused;
        # a change leaves one audit entry in the install account's log.
        def audited() -> int:
            return len(every_page(public, "/v1/audit", headers=owner, view="changes"))

        entries = audited()
        version = {"providerId": shared_id, **CHANGE}
        asked = {"params": {"scope": "install"}, "json": version}
        by_holder = m.post("/v1/models/aliases/default/versions", headers=owner, **asked)
        by_owner_b = m.post("/v1/models/aliases/default/versions", headers=owner_b, **asked)
        by_token = m.post(
            "/v1/models/aliases/default/versions",
            headers=service_headers("models", tenant="local", service="agents"),
            **asked,
        )
        recorded = until(lambda: audited() == entries + 1, timeout=30)
        check(
            "2 only the install account's Owner changes the shared default, with one audit entry; another account's "
            "Owner and a service token are refused",
            by_holder.status_code == 201
            and by_owner_b.status_code == 403
            and (by_token.status_code, code_of(by_token)) == (403, "scope_required")
            and bool(recorded),
            {
                "holder": by_holder.text[:150],
                "ownerB": by_owner_b.text[:150],
                "token": by_token.text[:150],
                "entries": (entries, audited()),
            },
        )

    # 8. A tenant id starting with an underscore is never an account: the seed command refuses to write one.
    reserved = make_account("zeal", "_install")
    said = (reserved.stdout + reserved.stderr).lower()
    check(
        "3 an account whose id is the reserved install scope is refused where accounts are written",
        reserved.returncode != 0 and "reserved" in said,
        {"exit": reserved.returncode, "said": said[-300:]},
    )


finish()
