# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1261, api layer: docs/usecases/knowledge/workbook-percent-and-hidden-sheet.md. Runs on a local stack as the
builder: a hotel's rate sheet, a workbook with a percent cell, a currency cell and a hidden sheet, is added to a new
base. A question about the rate must reach the figure as the sheet shows it, and nothing from the hidden sheet may be
found. What the run makes carries its own prefix and `scratch()` deletes it at the end. No model is called."""

from __future__ import annotations

import format_files as made
from usecase_harness import check, client, data, finish, person, put_in_files, scratch

NAME = "hotel-rate-sheet.xlsx"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def main() -> None:
    with scratch() as run, client("files", "builder", run) as fl, client("kb", "builder", run) as k:
        try:
            kb = data(k.post("/v1/knowledge-bases", json={"name": run.name("Hotel rates"), "owner": person("builder")}))["id"]
            file_id = put_in_files(fl, NAME, made.rates_xlsx(), mime=XLSX)
            k.post(f"/v1/knowledge-bases/{kb}/documents", json={"fileIds": [file_id]}).raise_for_status()
            row = made.settled(k, kb, {NAME}).get(NAME, {})

            # 1 The workbook is read and listed by its file name.
            check("1 the workbook is indexed and listed by its file name", row.get("status") == "indexed" and NAME in str(row.get("title")), {key: row.get(key) for key in ("status", "title", "error")})

            # 2 The rate reads as the sheet shows it: 5.0%, not the 0.05 the cell stores.
            rate = [p for p in made.search(k, kb, "Occupancy tax rate") if NAME in str(p.get("title"))]
            text = " ".join(p.get("text", "") for p in rate)
            check("2 the occupancy tax rate is found as 5.0%, not 0.05", "5.0%" in text and "0.05" not in text, made.shown(rate))

            # 3 The nightly rate reads as money, as the sheet shows it.
            nightly = [p for p in made.search(k, kb, "Harbour view room nightly rate") if NAME in str(p.get("title"))]
            check("3 the nightly rate is found as $189.00", any("$189.00" in p.get("text", "") for p in nightly), made.shown(nightly))

            # 4 The hidden sheet stays hidden. The reference on the sheet people see is found by its own letters (4), so
            # the same search for the hidden sheet's reference would find it if it had been read; it finds no passage
            # of this workbook that holds it, and none of the workbook's pieces holds it or the sheet's name (4a).
            seen = made.search(k, kb, made.SHOWN_REFERENCE)
            check("4 the reference on the visible sheet is found by its own letters", any(made.SHOWN_REFERENCE in p.get("text", "") for p in seen), made.shown(seen))
            hidden = made.search(k, kb, made.HIDDEN_FIGURE)
            held = [c.get("text", "")[:160] for c in made.pieces(k, str(row.get("id"))) if made.HIDDEN_FIGURE in c.get("text", "") or "Workings" in c.get("text", "")]
            check("4a the hidden sheet's reference is in no passage and no piece", not any(made.HIDDEN_FIGURE in p.get("text", "") for p in hidden) and not held, {"passages": made.shown(hidden), "pieces": held})
        finally:
            made.track_sources(k, run)
    finish()


main()
