# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1260, api layer: docs/usecases/knowledge/pdf-table-continued-on-page-two.md. Runs on a local stack as the builder: a
two-page freight tariff whose table continues on page two without its heading row is added to a new base, and a
question about a page-two row must reach that row with the fee under the table's headings. What the run makes carries
its own prefix and `scratch()` deletes it at the end, also when a step fails. No model is called."""

from __future__ import annotations

import format_files as made
from usecase_harness import check, client, data, finish, person, put_in_files, scratch

NAME = "freight-tariff-2026.pdf"


def main() -> None:
    with scratch() as run, client("files", "builder", run) as fl, client("kb", "builder", run) as k:
        try:
            kb = data(k.post("/v1/knowledge-bases", json={"name": run.name("Freight tariff"), "owner": person("builder")}))["id"]
            file_id = put_in_files(fl, NAME, made.tariff_pdf())
            k.post(f"/v1/knowledge-bases/{kb}/documents", json={"fileIds": [file_id]}).raise_for_status()
            row = made.settled(k, kb, {NAME}).get(NAME, {})

            # 1 The tariff is read and listed by its file name.
            check("1 the tariff is indexed and listed by its file name", row.get("status") == "indexed" and NAME in str(row.get("title")), {k_: row.get(k_) for k_ in ("status", "title", "error")})

            # 2 A question about a row that sits on page two reaches a passage on page 2 holding that row's fee.
            found = made.search(k, kb, "Hull to Gdansk fee")
            on_two = [p for p in found if p.get("page") == 2 and NAME in str(p.get("title")) and "EUR 142" in p.get("text", "")]
            check("2 the Hull to Gdansk question reaches page 2 of the tariff with EUR 142", bool(on_two), made.shown(found))

            # 3 That page-two row is read under the table's headings: the piece on page 2 that holds the Gdansk fee also
            # holds "Lane", "Weight band" and "Fee", which are drawn on page one only.
            all_pieces = made.pieces(k, str(row.get("id")))
            page_two = [c for c in all_pieces if c.get("page") == 2]
            text = next((c.get("text", "") for c in page_two if "EUR 142" in c.get("text", "")), "")
            headed = all(word in text for word in made.TARIFF_HEADINGS)
            check(
                "3 the page-two row is read under the headings Lane, Weight band and Fee",
                headed,
                text[:400] or {"no piece on page 2 holds EUR 142; the pieces are": [(c.get("page"), c.get("text", "")[:200]) for c in all_pieces]},
            )
            # 3a Page two's first row (Hull to Hamburg, EUR 118) is a row of its own, not taken for the page's headings:
            # the headings come first, then that row with its fee, then the row that was asked about.
            order = [text.find(word) for word in ("Lane", "Hull to Hamburg", "EUR 118", "Hull to Gdansk", "EUR 142")]
            check("3a the first page-two row is a row after the headings, not the headings", -1 not in order and order == sorted(order), {"positions": order, "text": text[:200]})

            # 4 A question about a page-one row still reaches page 1, so the pages are not merged into one.
            first = made.search(k, kb, "Leeds to Antwerp fee")
            check("4 a page-one row is still found on page 1", any(p.get("page") == 1 and "EUR 91" in p.get("text", "") for p in first), made.shown(first))
        finally:
            made.track_sources(k, run)
    finish()


main()
