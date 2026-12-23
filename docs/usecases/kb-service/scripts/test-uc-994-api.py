# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-994 a document says what it is and what it claims, api layer: docs/usecases/kb-service/a-document-says-what-it-is.md.
Own kb-service with its files-service and documents-service, platform-service and models-service with a fake OpenAI
that writes one card whose second claim quotes words the document does not hold; no provider is called."""

from __future__ import annotations

import tempfile
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from usecase_harness import ROOT, TEAM, check, data, fake_openai, finish, kb, models, platform

import httpx

OWNER = "maya@harborpine.example"
RULES = ROOT / "services/kb-service/tests/fixtures/card-fake-openai"
NOTE = "Written by the Finance team on 2026-11-02. Refunds over 500 dollars are approved by the finance lead. Smaller refunds are approved by the shift manager."


def card_of(k: Any, item: str, *, wait: bool) -> dict[str, Any]:
    """The item's card; with `wait`, once it is written (the card follows indexing in the background)."""
    deadline = time.monotonic() + 120
    while True:
        card = data(k.get(f"/v1/items/{item}/card"))
        if card["status"] == "done" or not wait or time.monotonic() > deadline:
            return card
        time.sleep(1)


@contextmanager
def stack() -> Generator[tuple[Any, str, dict[str, Any], dict[str, Any]]]:
    """The use case's stack with one note pushed before its source's AI steps are approved and again read once they
    are: yields the kb-service client, the item, its card before approval and its card after."""
    with (
        tempfile.TemporaryDirectory(prefix="uc-994-") as tmp,
        platform() as (people, _inner),
        fake_openai(RULES) as fake,
        models({"OPS_MODELS_FAKE_OPENAI_URL": fake}) as models_url,
        kb(
            Path(tmp) / "files",
            models_url=models_url,
            platform_url=str(people.base_url).rstrip("/"),
            env={"OPS_MODELS_URL": models_url, "OPS_MODELS_KEY": "mk_dev_kb"},
        ) as k,
        httpx.Client(base_url=models_url, timeout=30) as model_admin,
    ):
        own = {"name": "uc994-fake", "type": "openai-compatible", "baseUrl": fake}
        made = model_admin.post("/v1/models/providers", json=own, headers=TEAM)
        if made.status_code != 201:
            raise SystemExit(f"FAIL the fake model was not connected: {made.text[:300]}")
        alias = {"name": "extract", "providerId": made.json()["data"]["id"], "modelId": "default"}
        alias |= {"inputPerMillion": "1.25", "outputPerMillion": "10", "clearedSensitivity": "confidential"}
        if model_admin.post("/v1/models/aliases", json=alias, headers=TEAM).status_code != 201:
            raise SystemExit("FAIL the extract alias was not made")
        base = data(k.post("/v1/knowledge-bases", json={"name": "Finance", "owner": OWNER}))
        src = data(k.post("/v1/sources", json={"type": "push", "name": "Policies", "kbIds": [base["id"]]}))
        ingest = {"strategies": ["structure", "faq", "card"], "model": "extract"}
        data(k.patch(f"/v1/sources/{src['id']}", json={"ingest": ingest}))
        put = k.post(f"/v1/sources/{src['id']}/items", json={"name": "refunds.md", "title": "Refund policy", "text": NOTE})
        item = data(put)["item"]["id"]
        before = card_of(k, item, wait=False)
        data(k.post(f"/v1/sources/{src['id']}/ai-approval", json={"decision": "approve"}))
        yield k, item, before, card_of(k, item, wait=True)  # approving rebuilds the source, and the rebuild writes it


def main() -> None:
    with stack() as (k, item, before, card):
        check(
            "1 before the owner approves the source's AI steps the document has no card, and the reason says so",
            before["status"] == "none" and "not approved" in str(before["reason"]) and before["claims"] == [],
            before,
        )
        check(
            "2 once approved the card names the document, its owner and date, and summarises it",
            card["status"] == "done"
            and (card["type"], card["author"], card["date"]) == ("Refund policy", "Finance team", "2026-11-02")
            and card["summary"].startswith("Who approves refunds"),
            card,
        )
        check(
            "3 the card keeps the claim its document states and drops the claim whose quote is nowhere in it",
            [c["text"] for c in card["claims"]] == ["Refunds over 500 dollars need the finance lead."],
            card["claims"],
        )
        gone = k.get("/v1/items/itm_unknown/card")
        check("4 a document that does not exist has no card to read", gone.status_code == 404, gone.text[:200])
        _ = item
    finish()


if __name__ == "__main__":
    main()
