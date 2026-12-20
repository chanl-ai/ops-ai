# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1009 an existing knowledge base re-indexes in a run a person can follow, and answers keep working, api layer:
docs/usecases/kb-service/an-existing-knowledge-base-re-indexes.md. The knowledge and files services on the target. The
base is Search only, so no model writes an answer: each question is one search."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, scratch, until

QUESTION = "late fees FHA"
LATE_FEES = (
    "## Late fees\n\nA payment is late after the 15th day of the month.\n\n"
    "| Loan type | Late fee |\n|---|---|\n"
    "| Conventional | 5 percent of the payment |\n| FHA | 4 percent of the payment |\n| VA | 4 percent of the payment |"
)
PAGES = [
    ("late-fees", "Late fees", LATE_FEES),
    (
        "escrow-shortage",
        "Escrow shortage",
        "## Escrow shortage\n\nA shortage under one month of escrow is spread over twelve payments.",
    ),
    (
        "hardship-plans",
        "Hardship plans",
        "## Hardship plans\n\nA borrower who lost income can ask the servicing desk for a three month repayment plan.",
    ),
]


def cited(k: Any, base_id: str, item_id: str) -> dict[str, Any]:
    """A passage the late fee question returns that is the late fee page at a version and says what FHA pays; else {}.
    Any returned passage counts, not the first: once the table is a piece for each row the FHA row sits beside the VA
    and Conventional rows, and which of them ranks first is the search's business, not this check's."""
    found = data(k.post("/v1/knowledge-bases/search", json={"kbIds": [base_id], "question": QUESTION})) or {}
    for passage in found.get("passages") or []:
        text = passage.get("text", "")
        if passage.get("itemId") == item_id and passage.get("version") and "FHA" in text and "4 percent" in text:
            return passage
    return {}


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k, client("files", "admin") as files:
        file_ids: list[str] = []
        base: dict[str, Any] = {}
        src: dict[str, Any] = {}
        started: dict[str, Any] = {}
        try:
            base = data(
                k.post(
                    "/v1/knowledge-bases",
                    json={"name": run.name("mortgage-servicing"), "owner": person("builder"), "preset": "raw"},
                )
            )
            src = data(
                k.post(
                    "/v1/sources", json={"type": "text", "name": run.name("Servicing handbook"), "kbIds": [base["id"]]}
                )
            )
            # A source with nothing in it has nothing built under other settings, so taking table rows out now starts no run
            # and leaves the pages below built the way a base was before table rows.
            steps = [s for s in src["ingest"]["strategies"] if s != "table_rows"]
            before_rows = data(k.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": steps}})) or {}
            items: dict[str, dict[str, Any]] = {}
            for name, title, text in PAGES:
                # The run's prefix is in the text too: Files keeps one copy of the same bytes per team, so pages
                # identical to another run's would share its file instead of being this run's own to delete.
                page = {"name": run.name(name), "title": title, "text": f"{text}\n\nEdition {run.prefix}."}
                item = data(k.post(f"/v1/sources/{src['id']}/items", json=page))["item"]
                items[name] = item

            def indexed(item_id: str) -> dict[str, Any] | None:
                got = data(k.get(f"/v1/items/{item_id}")) or {}
                return got if got.get("status") == "indexed" else None

            built = {name: until(lambda i=item: indexed(i["id"]), timeout=120) for name, item in items.items()}
            file_ids = [b["fileId"] for b in built.values() if b and b.get("fileId")]
            fees = built["late-fees"] or {}
            pieces_before = fees.get("chunkCount", 0)
            steps_before = (before_rows.get("ingest") or {}).get("strategies", ["table_rows"])
            check(
                "1 the base was built without table rows and answers with a cited passage",
                all(built.values())
                and "table_rows" not in steps_before
                and before_rows.get("rebuild") is None
                and bool(cited(k, base["id"], fees.get("id", ""))),
                {
                    "indexed": {n: bool(b) for n, b in built.items()},
                    "steps": steps_before,
                    "rebuild": before_rows.get("rebuild"),
                },
            )

            saved = (
                data(k.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": [*steps, "table_rows"]}})) or {}
            )
            started = saved.get("rebuild") or {}
            check(
                "2 turning table rows on starts a run that rebuilds every page",
                started.get("trigger") == "settings"
                and started.get("counts", {}).get("total") == len(PAGES)
                and bool(started.get("id")),
                started,
            )
            again = (
                data(k.patch(f"/v1/sources/{src['id']}", json={"ingest": {"strategies": [*steps, "table_rows"]}})) or {}
            )
            check(
                "3 saving the same steps again starts no run",
                bool(again) and again.get("rebuild") is None,
                again.get("rebuild"),
            )

            # The first question goes out before the run is looked at, then one with every look until it ends.
            asked = [bool(cited(k, base["id"], fees.get("id", "")))]

            def finished() -> dict[str, Any] | None:
                asked.append(bool(cited(k, base["id"], fees.get("id", ""))))
                got = data(k.get(f"/v1/sync-runs/{started.get('id', 'none')}")) or {}
                return got if got.get("status") != "running" else None

            # With no run started there is nothing to wait for: steps 4 to 7 fail at once instead of after the wait.
            ended = (until(finished, timeout=120) if started.get("id") else None) or {}
            check(
                "4 every question asked from the save until the run ended got a cited passage",
                len(asked) >= 2 and all(asked),
                asked,
            )
            counts = ended.get("counts", {})
            check(
                "5 the run ends done with every page checked and rebuilt, none failed or skipped",
                ended.get("status") == "success"
                and bool(ended.get("finishedAt"))
                and counts.get("total") == counts.get("checked") == counts.get("rebuilt") == len(PAGES)
                and not counts.get("failed")
                and not counts.get("skipped"),
                ended or "the run did not end in 120 seconds",
            )
            listed = (data(k.get(f"/v1/sources/{src['id']}/runs")) or {}).get("data", [])
            row = next((r for r in listed if r.get("id") == started.get("id")), {})
            check(
                "6 the run is in the source's sync history with its trigger and counts",
                row.get("trigger") == "settings" and row.get("counts") == ended.get("counts") and bool(ended),
                {"listed": [r.get("id") for r in listed], "row": row},
            )

            def rebuilt_pieces() -> dict[str, Any] | None:
                got = data(k.get(f"/v1/items/{fees.get('id', 'none')}")) or {}
                now = got.get("settingsUsed") or {}
                return (
                    got
                    if now.get("current")
                    and got.get("chunkCount", 0) > pieces_before
                    and cited(k, base["id"], fees.get("id", ""))
                    else None
                )

            after = (until(rebuilt_pieces, timeout=60) if ended else None) or {}
            check(
                "7 after the run the answer still cites the FHA fee and the late fee table is a piece for each row",
                bool(after) and "table_rows" in (after.get("settingsUsed") or {}).get("strategies", []),
                {"before": pieces_before, "after": (after or {}).get("chunkCount")},
            )
        finally:
            # A source that is rebuilding cannot be deleted, so a run still going is stopped and waited for before the data goes.
            if started.get("id"):
                run_now = data(k.get(f"/v1/sync-runs/{started['id']}")) or {}
                if run_now.get("status") == "running":
                    k.post(f"/v1/sync-runs/{started['id']}/cancel")
                    until(
                        lambda: (data(k.get(f"/v1/sync-runs/{started['id']}")) or {}).get("status") != "running",
                        timeout=60,
                    )
            if src.get("id"):
                k.delete(f"/v1/sources/{src['id']}")
            if base.get("id"):
                k.delete(f"/v1/knowledge-bases/{base['id']}")
            gone = [files.delete(f"/v1/files/{f}").status_code for f in file_ids]
            check(
                "7b the pages' files are free to delete in Files once the base is gone",
                len(gone) == len(PAGES) and all(s in (204, 404) for s in gone),
                gone,
            )
    finish()


if __name__ == "__main__":
    main()
