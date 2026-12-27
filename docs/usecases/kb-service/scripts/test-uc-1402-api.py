# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1402 try a source's settings on one document before saving, api layer:
docs/usecases/kb-service/try-source-settings-on-one-document.md, steps 1 to 4. The knowledge service on the target; no
model is asked."""

from __future__ import annotations

import time
from typing import Any

from usecase_harness import check, client, data, finish, scratch

RULES = "\n".join(
    f"<h2>Claim type {n}</h2><p>A claim of type {n} is settled within {n + 2} working days of the last receipt.</p>"
    for n in range(1, 7)
)
MENU = "Claims menu"
PAGE = f"<html><head><title>Claims</title></head><body><nav><a href='/c'>{MENU}</a></nav><main>{RULES}</main></body></html>"
SAVED = {"cleaning": {"furniture": False, "mainContent": False}, "ingest": {"strategies": ["structure"]}}
TRIED = {"cleaning": {"furniture": True}, "ingest": {"strategies": ["fixed"], "size": 100, "overlap": 0}}


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k:
        source = data(k.post("/v1/sources", json={"type": "push", "name": run.name("claims"), **SAVED}))["id"]
        body = {"name": "claims.html", "title": "Claims", "mime": "text/html", "text": PAGE}
        item = data(k.post(f"/v1/sources/{source}/items", json=body))["item"]["id"]

        def chunks() -> list[str]:
            found = data(k.get(f"/v1/items/{item}/chunks", params={"pageSize": 100}))["data"]
            return [c["text"] for c in sorted(found, key=lambda c: c["index"])]

        def preview(settings: dict[str, Any]) -> Any:
            return k.post(f"/v1/sources/{source}/preview-split", json={"itemId": item, **settings})

        def shown(side: dict[str, Any]) -> list[str]:
            return [c["text"] for c in side["chunks"]]

        before, settings = chunks(), data(k.get(f"/v1/sources/{source}"))["ingest"]
        seen = data(preview(TRIED))
        removed = [(r["rule"], r["text"]) for r in seen["removed"]["blocks"]]
        check(
            "1 a preview shows the chunks as they are and as they would be, names the menu it removes, and saves nothing",
            shown(seen["now"]) == before
            and seen["same"] is False
            and removed == [("furniture", MENU)]
            and chunks() == before
            and data(k.get(f"/v1/sources/{source}"))["ingest"] == settings,
            seen,
        )

        rebuild = data(k.patch(f"/v1/sources/{source}", json=TRIED))["rebuild"]
        until = time.monotonic() + 60
        while rebuild["status"] in ("queued", "running") and time.monotonic() < until:
            time.sleep(0.5)
            rebuild = data(k.get(f"/v1/sync-runs/{rebuild['id']}"))
        after = chunks()
        check(
            "2 saved, the document has the chunks the preview showed, and previewing the same settings says so",
            after == shown(seen["then"]) != before and data(preview(TRIED))["same"] is True,
            {"shown": shown(seen["then"]), "stored": after, "rebuild": rebuild["status"]},
        )

        def text(**params: Any) -> tuple[int, list[dict[str, Any]]]:
            found = data(k.get(f"/v1/items/{item}/text", params=params))
            return found["removedCount"], [b for s in found["sections"] for b in s["blocks"]]

        plain, whole = text(), text(removed=True)
        check(
            "3 the document's text leaves the menu out and counts it, and shows it with its rule when asked",
            plain[0] == whole[0] == 1
            and not any(b["text"] == MENU for b in plain[1])
            and [(b["text"], b["rule"]) for b in whole[1] if b.get("removed")] == [(MENU, "furniture")],
            {"plain": plain, "whole": whole},
        )

        small = {"ingest": {"size": 5}}
        said = [r.json()["error"] for r in (preview(small), k.patch(f"/v1/sources/{source}", json=small))]
        check(
            "4 a chunk size too small to save is refused by the preview in the save's own words",
            [e["code"] for e in said] == ["invalid_settings"] * 2 and said[0]["message"] == said[1]["message"],
            said,
        )
    finish()


if __name__ == "__main__":
    main()
