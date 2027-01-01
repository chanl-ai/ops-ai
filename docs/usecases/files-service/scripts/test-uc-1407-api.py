# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1407 make a client's investment proposal as slides, api layer:
docs/usecases/files-service/make-a-client-s-investment-proposal.md. The files and documents services on the target, as
the seeded roles: an admin loads the deck template, a viewer makes the slides without one of them, fills in every fact,
the chart and the table, and downloads PowerPoint. No model is called and no converter is needed."""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from usecase_harness import check, client, finish, scratch, until

TEMPLATES = "/v1/files/written/templates"
WRITTEN = "/v1/files/written"
PROPOSAL = "tpl_investment-proposal"
FACTS = {
    "client": "Okafor Family Trust",
    "adviser": "Helena Brooks",
    "firm": "Harbor & Pine Bank",
    "proposalDate": "January 4, 2027",
    "goal": "College for two children",
    "horizon": "8 years",
    "riskProfile": "Balanced",
    "portfolioValue": "$1,240,000",
    "fee": "$15,405",
    "valuedOn": "December 12, 2026",
    "startDate": "February 1, 2027",
    "reviewDate": "February 1, 2028",
}
ROWS = [
    ["Cash", "$223,200", "$62,000", "-$161,200"],
    ["Shares", "$570,400", "$620,000", "+$49,600"],
    ["Bonds", "$446,400", "$558,000", "+$111,600"],
    ["Total", "$1,240,000", "$1,240,000", "$0"],
]


def body(res: Any) -> Any:
    try:
        return res.json().get("data")
    except ValueError:
        return None


def left(answer: Any) -> int | None:
    return ((answer or {}).get("toFill") or {}).get("count")


def slides_in(file: bytes) -> list[str]:
    """The words of each slide of a PowerPoint file, in order."""
    if not file:
        return []
    with zipfile.ZipFile(io.BytesIO(file)) as z:
        names = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        names.sort(key=lambda n: int(re.sub(r"\D", "", n)))
        return [" ".join(re.findall(r"<a:t>([^<]*)</a:t>", z.read(n).decode())) for n in names]


def main() -> None:
    with (
        scratch() as run,
        client("files", "admin", run) as admin,
        client("files", "viewer", run) as fs,
        client("documents", "viewer", run) as docs,
    ):
        # S1: the template is a deck, and what is made from it is slides alone.
        folder = Path(__file__).resolve().parents[4] / "scripts/sample-team/templates"
        shipped = {"templates": [json.loads((folder / "investment-proposal.json").read_text())]}
        loaded = admin.post(f"{TEMPLATES}/import", json=shipped)
        picked = body(fs.get(f"{TEMPLATES}/{PROPOSAL}")) or {}
        shown = [x.get("kind") for x in picked.get("pieces") or []]
        if not check(
            "1 an admin loads the investment proposal, and a viewer sees it as nine slides without a note on any",
            loaded.status_code == 200 and picked.get("kind") == "deck" and shown == ["slide"] * 9,
            {"loaded": [loaded.status_code, loaded.text[:300]], "kind": picked.get("kind"), "shown": shown},
        ):
            return
        title = f"Investment proposal: Okafor {run.prefix}"
        asked = {"version": picked.get("version"), "title": title, "options": ["next"]}
        composed = fs.post(f"{TEMPLATES}/{PROPOSAL}/compose", json=asked)
        made = fs.post(WRITTEN, json=body(composed))
        deck = body(made) or {}
        doc = str(deck.get("id") or "wri_missing")
        kinds = [x.get("kind") for x in deck.get("pieces") or []]
        if not check(
            "2 the viewer makes slides from it without one of them, and 18 things are left to fill in",
            made.status_code == 201 and deck.get("kind") == "deck" and kinds == ["slide"] * 8 and left(deck) == 18,
            {"composed": composed.status_code, "made": [made.status_code, made.text[:300]], "left": left(deck)},
        ):
            return

        def save(ops: list[dict[str, Any]]) -> Any:
            now = body(fs.get(f"{WRITTEN}/{doc}")) or {}
            sent = {"baseRevision": now.get("revision"), "ops": ops, "sittingId": run.name("sitting")}
            return fs.post(f"{WRITTEN}/{doc}/edits", json=sent)

        def part(slot: str, kind: str) -> dict[str, Any]:
            """The first part of this kind in a place of this name, on any slide."""
            now = body(fs.get(f"{WRITTEN}/{doc}")) or {}
            every = [e for x in now.get("pieces") or [] for e in x.get("elements") or []]
            return next((e for e in every if (e.get("slot"), e.get("kind")) == (slot, kind)), {})

        def filled(held: dict[str, Any], **changed: Any) -> dict[str, Any]:
            kept = {k: v for k, v in held.items() if k not in ("id", "origin", "sources", "toConfirm")}
            return {"op": "replace", "id": held.get("id"), "piece": {**kept, **changed}}

        # S2: every fact, then the chart and the table. Each is counted off.
        facts = save([{"op": "setField", "name": name, "value": value} for name, value in FACTS.items()])
        check("3 twelve facts filled in leave six things", left(body(facts)) == 6, [facts.status_code, facts.text[:300]])
        series = [{"name": "Today", "values": [18, 46, 36]}, {"name": "Proposed", "values": [5, 50, 45]}]
        figures = save(
            [
                filled(part("chart", "chart"), categories=["Cash", "Shares", "Bonds"], series=series),
                filled(part("table", "table"), rows=ROWS),
            ]
        )
        check(
            "4 the chart and the table filled in leave four", left(body(figures)) == 4, [figures.status_code, figures.text[:300]]
        )
        table = part("table", "table")
        too_long = save([filled(table, rows=[*ROWS, *ROWS, *ROWS])])
        after = part("table", "table").get("rows")
        check(
            "5 a table with more rows than the slide holds is refused, and the slide keeps the one it had",
            too_long.status_code == 422 and after == ROWS,
            {"answer": [too_long.status_code, too_long.text[:300]], "rows": after},
        )

        # S3: the PowerPoint file.
        started = docs.post(f"/v1/written/{doc}/exports", json={"format": "pptx"})
        job = body(started) or {}
        at = f"/v1/written/{doc}/exports/{job.get('exportId')}"

        def done() -> Any:
            now = body(docs.get(at)) or {}
            return now if now.get("status") not in ("preparing", "checking") else None

        job = (until(done, timeout=60) or job) if job.get("exportId") else job
        got = fs.get(f"{WRITTEN}/{doc}/exports/{job.get('exportId')}/content")
        slides = slides_in(got.content if got.status_code == 200 else b"")
        words = " ".join(slides).replace("&amp;", "&")
        missing = [value for value in [*FACTS.values(), *(cell for row in ROWS for cell in row)] if value not in words]
        check(
            "6 the PowerPoint file has the eight slides, with every fact and every row of the table on them",
            len(slides) == 8 and not missing,
            {"asked": [started.status_code, started.text[:200]], "job": job, "slides": len(slides), "missing": missing},
        )
        check(
            "7 the closing slide says that values can go down, and no slide says the starting note",
            "Values can go down as well as up" in (slides or [""])[-1] and "starting point" not in words,
            slides[-1:],
        )
        gone = fs.delete(f"{WRITTEN}/{doc}").status_code
        check("7 the slides are deleted again", gone == 200, gone)


main()
finish()
