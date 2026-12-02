# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-967 a knowledge owner tests a base and reads the answer it writes, api layer:
docs/usecases/kb-service/a-knowledge-base-writes-a-cited.md. Own kb-service with its files-service and
documents-service, and models-service with the fake OpenAI answering from the passages it is sent by
services/kb-service/tests/fixtures/written-answer-fake-openai; no provider is called."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from usecase_harness import ROOT, check, data, fake_openai, finish, kb, models

OWNER = "maya@harborpine.example"
RULES = ROOT / "services/kb-service/tests/fixtures/written-answer-fake-openai"
NO_ANSWER = "I could not find that in the payments handbook."
# The fee sits past the first 280 characters of its page, where the top passage's snippet ends.
LEAD = "Outgoing wires are sent through the bank's correspondent network and settle the same business day. " * 4
FACT = "An outgoing international wire costs 45 dollars."


def ask(k: Any, kb_id: str, question: str) -> dict[str, Any]:
    return data(k.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question})) or {}


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="uc-967-") as tmp,
        fake_openai(RULES) as fake,
        models({"OPS_MODELS_FAKE_OPENAI_URL": fake}) as models_url,
        kb(Path(tmp) / "files", env={"OPS_MODELS_URL": models_url, "OPS_MODELS_KEY": "mk_dev_kb"}) as k,
    ):
        base = data(k.post("/v1/knowledge-bases", json={"name": "Payments", "owner": OWNER}))
        data(k.patch(f"/v1/knowledge-bases/{base['id']}", json={"answer": {"noAnswerMessage": NO_ANSWER}}))
        src = data(k.post("/v1/sources", json={"type": "text", "name": "Payment pages", "kbIds": [base["id"]]}))
        text = f"## International wires\n\n{LEAD}{FACT}"
        data(k.post(f"/v1/sources/{src['id']}/items", json={"name": "wire-fees", "title": "Wire fees", "text": text}))

        cost = ask(k, base["id"], "what does an international wire cost")
        check(
            "1 the base writes the fee from past the snippet and cites the page it came from",
            FACT in cost.get("answer", "")
            and "[1]" in cost["answer"]
            and cost.get("shape") == "answer_with_citations"
            and cost["citations"][0]["title"] == "Wire fees"
            and "answerSkipped" not in cost,
            {key: cost.get(key) for key in ("answer", "shape", "synthesisMs", "answerSkipped")},
        )
        uncited = ask(k, base["id"], "who signs off an international wire")
        check(
            "2 an answer that cites no passage is withheld and the base's no-answer message is said",
            uncited.get("answer") == NO_ANSWER and uncited.get("shape") == "answer_with_citations",
            {key: uncited.get(key) for key in ("answer", "shape")},
        )
        data(k.patch(f"/v1/knowledge-bases/{base['id']}", json={"answer": {"shape": "chunks"}}))
        pieces = ask(k, base["id"], "what does an international wire cost")
        check(
            "3 a base set to give back pieces writes no answer and returns the passages",
            pieces.get("shape") == "chunks" and pieces.get("synthesisMs") == 0 and pieces.get("chunks"),
            {key: pieces.get(key) for key in ("shape", "synthesisMs")},
        )
    finish()


main()
