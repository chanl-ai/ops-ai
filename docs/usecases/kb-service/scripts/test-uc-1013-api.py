# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1013, api layer: docs/usecases/kb-service/a-base-with-table-rows-on.md. The knowledge service of the stack
`make up` started, as the builder; no model is called. The run makes a base and a source under its own name and
`scratch()` deletes them at the end."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, scratch

WITH_ROWS = ["structure", "context_headers", "table_rows"]
# Two rows that differ by a number: a table kept whole puts both fees in one passage.
FEES = (
    "Fees by currency.\n\n| Currency | Fee | Settles |\n|---|---|---|\n"
    "| Swiss franc 1 | fee 21 dollars | in 1 days |\n"
    "| Swiss franc 4 | fee 51 dollars | in 2 days |\n"
    "| Euro 2 | fee 32 dollars | in 3 days |"
)


def search(k: Any, kb_id: str, question: str) -> list[dict[str, Any]]:
    found = data(k.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": question})) or {}
    return found.get("passages") or []


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k:
        base = data(k.post("/v1/knowledge-bases", json={"name": run.name("wire-fees"), "owner": person("builder")}))
        # 1 The person turns Table rows on in the base's settings and saves.
        k.patch(
            f"/v1/knowledge-bases/{base['id']}", json={"sourceDefaults": {"strategies": WITH_ROWS}}
        ).raise_for_status()
        shown = data(k.get(f"/v1/knowledge-bases/{base['id']}"))["sourceDefaults"]["strategies"]
        check("1 Table rows saved on the base read back on after a reload", shown == WITH_ROWS, shown)
        # 2 The base's next source copies the base's steps.
        src = data(k.post("/v1/sources", json={"type": "text", "name": run.name("fee-pages"), "kbIds": [base["id"]]}))
        steps = src["ingest"]["strategies"]
        check("2 a new source of the base splits tables by row", "table_rows" in steps, steps)
        # 3 A fee table written into the source is indexed.
        page = data(k.post(f"/v1/sources/{src['id']}/items", json={"name": "wire-fees", "title": "Wire fees", "text": FEES}))
        check("3 the fee table is indexed", page["item"]["status"] == "indexed", page["item"]["status"])
        # 4 The question about one currency is answered by that currency's row alone.
        found = search(k, base["id"], "what is the fee for Swiss franc 4")
        first = found[0]["text"] if found else ""
        check(
            "4 the fee question is answered from one row, without the other rows' fees",
            "fee 51 dollars" in first and "fee 21 dollars" not in first,
            [p["text"][:120] for p in found[:3]],
        )
    finish()


main()
