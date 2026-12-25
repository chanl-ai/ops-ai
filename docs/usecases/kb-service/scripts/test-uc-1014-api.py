# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1014, api layer: docs/usecases/kb-service/a-fixed-size-source-answers-a.md. The knowledge service of the stack
`make up` started, as the builder; no model is called. `scratch()` deletes what the run makes."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, scratch


def search(k: Any, kb_id: str, question: str, conditions: list[dict[str, str]] | None = None) -> list[dict[str, Any]]:
    ask: dict[str, Any] = {"kbIds": [kb_id], "question": question}
    if conditions:
        ask["filters"] = {"match": "all", "conditions": conditions}
    return (data(k.post("/v1/knowledge-bases/search", json=ask)) or {}).get("passages") or []


def new_base(k: Any, run: Any, name: str) -> str:
    made = k.post("/v1/knowledge-bases", json={"name": run.name(name), "owner": person("builder")})
    return data(made)["id"]


MANUAL = (
    "# Depot handbook\n\n"
    "## Tyre rotation schedule\n\nSwap the front and rear pairs every 10,000 km.\n\n"
    "## Brake inspection interval\n\nCheck pads and discs every 20,000 km or once a year."
)


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k:
        kb = new_base(k, run, "fleet-manuals")
        # 1 The source is split by fixed size: windows of words, whatever the headings.
        body = {"type": "text", "name": run.name("manuals"), "kbIds": [kb], "ingest": {"strategies": ["fixed"]}}
        src = data(k.post("/v1/sources", json=body))
        check("1 the source splits by fixed size", "fixed" in src["ingest"]["strategies"], src["ingest"]["strategies"])
        # 2 A short manual with two headings fits one window, which runs over both.
        page = data(k.post(f"/v1/sources/{src['id']}/items", json={"name": "depot", "title": "Depot", "text": MANUAL}))
        check("2 the manual is indexed", page["item"]["status"] == "indexed", page["item"]["status"])
        # 3 The question uses only the heading's words; the paragraph under it never says them.
        found = search(k, kb, "brake inspection interval")
        check(
            "3 a question worded like a heading finds the passage that holds its paragraph",
            any("Check pads and discs" in p["text"] for p in found),
            [p["text"][:100] for p in found[:3]],
        )
        other = search(k, kb, "tyre rotation schedule")
        check(
            "4 the other heading the window runs over finds it too",
            any("Swap the front and rear pairs" in p["text"] for p in other),
            [p["text"][:100] for p in other[:3]],
        )
    finish()


main()
