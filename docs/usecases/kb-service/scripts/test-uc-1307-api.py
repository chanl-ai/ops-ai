"""uc-1307 try a search with other options before saving them, api layer:
docs/usecases/knowledge/try-a-search-with-other-options.md. Runs on a local stack or staging as the builder account; it
makes two bases, two sources and three pages under the run's own name and `scratch()` deletes them at the end, also
when a step fails. Each check is what the Test panel sends or reads: a search with no option, one narrowed to a
collection, one with a raised floor, one with a lowered floor, a base with nothing indexed, and a saved floor."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, put_in_files, scratch, sync_now, until

QUESTION = "what does a wire cost"
# Three of its four words are on the fees page: enough for the saved floor, not for the highest one.
LOOSER = "what does an outgoing wire cost today"
# Words of the fees page and of the limits page, so both collections have a passage for it.
BOTH = "does a wire above 10,000 dollars cost more"
PAGES = {
    "Pricing": {"fees.md": "# Fees\n\nAn outgoing wire costs 25 dollars. An incoming wire costs nothing.\n"},
    "Limits": {
        "limits.md": "# Limits\n\nA wire above 10,000 dollars needs a second approver.\n",
        "travel.md": "# Travel\n\nA travel notice lifts the card limit for fourteen days.\n",
    },
}


def ask(k: Any, kb_id: str, question: str = QUESTION, **options: Any) -> dict[str, Any]:
    """One test search, as the Test panel sends it: the question and only the options that were changed."""
    return data(k.post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question, **options}))


def titles(found: dict[str, Any]) -> list[str]:
    return [c["documentTitle"] for c in found.get("chunks") or []]


def main() -> None:
    with scratch() as run, client("files", "builder", run) as fl, client("kb", "builder", run) as k:
        try:
            walk(run, fl, k)
        finally:
            # A source outlives its base, and a file a source still reads refuses deletion, so the sources go first.
            for s in (data(k.get("/v1/sources", params={"limit": 200})) or {}).get("data", []):
                if s.get("name", "").startswith(run.prefix):
                    run.track(k, f"/v1/sources/{s['id']}")
    finish()


def walk(run: Any, fl: Any, k: Any) -> None:
    owner = person("builder")
    fees = data(k.post("/v1/knowledge-bases", json={"name": run.name("Fees"), "owner": owner}))["id"]
    empty = data(k.post("/v1/knowledge-bases", json={"name": run.name("Empty"), "owner": owner}))["id"]
    for collection, pages in PAGES.items():
        made = {"type": "file", "name": run.name(collection), "collection": collection, "kbIds": [fees]}
        source = data(k.post("/v1/sources", json=made))
        ids = [put_in_files(fl, name, text.encode(), mime="text/markdown") for name, text in pages.items()]
        data(k.post(f"/v1/sources/{source['id']}/files", json={"fileIds": ids}))
        sync_now(k, source["id"])

    def indexed() -> bool:
        rows = data(k.get(f"/v1/knowledge-bases/{fees}/documents", params={"pageSize": 50}))["data"]
        return len(rows) == 3 and all(r["status"] == "indexed" for r in rows)

    until(indexed, timeout=180)
    saved = data(k.get(f"/v1/knowledge-bases/{fees}"))["retrieval"]

    # 1 Search only, no option: the page that answers comes first.
    plain = ask(k, fees)
    first = titles(plain)
    check("1 a search with no option finds passages, the fees page first", bool(first) and "fees" in first[0].lower(), first)

    # 2 Narrowed to one collection: a question both collections answer finds only the chosen one's pages.
    wide = titles(ask(k, fees, BOTH))
    limits = titles(ask(k, fees, BOTH, collection="Limits"))
    check(
        "2 narrowed to Limits, passages come back and none is of the fees page",
        any("fees" in t.lower() for t in wide) and bool(limits) and all("fees" not in t.lower() for t in limits),
        {"every collection": wide, "limits": limits},
    )

    # 3 The keyword floor raised to its highest: a page holding most of the question's words, not all, is left out.
    loose = titles(ask(k, fees, LOOSER))
    high = titles(ask(k, fees, LOOSER, threshold=1))
    check("3 with the keyword floor at its highest there are fewer passages or none", bool(loose) and len(high) < len(loose), {"before": loose, "after": high})

    # A floor below the saved one changes nothing, so the panel only lets a floor be raised.
    low = titles(ask(k, fees, threshold=0, meaningThreshold=0))
    check("3b a floor below the saved one brings back the same passages", low == first, {"saved": first, "lowered": low})

    # 5 A base with nothing indexed says so by its counts, and its search finds nothing.
    stats = data(k.get(f"/v1/knowledge-bases/{empty}"))["stats"]
    asked = k.post(f"/v1/knowledge-bases/{empty}/query", json={"question": QUESTION})
    nothing = data(asked) or {}
    check(
        "5 a base with nothing indexed counts no passage and finds none",
        stats["chunks"] == 0 and not nothing.get("chunks"),
        {"chunks": stats["chunks"], "status": asked.status_code, "found": titles(nothing), "error": asked.json().get("error")},
    )

    # 6 Saving the raised floor sends that floor alone: it is kept, and neither the other floor nor the collections change.
    raised = round(min(1.0, float(saved.get("meaningThreshold") or 0.38) + 0.1), 2)
    data(k.patch(f"/v1/knowledge-bases/{fees}", json={"retrieval": {"meaningThreshold": raised}}))
    after = data(k.get(f"/v1/knowledge-bases/{fees}"))["retrieval"]
    check(
        "6 saving a raised meaning floor keeps it and changes neither the keyword floor nor the collections",
        after.get("meaningThreshold") == raised
        and after.get("threshold") == saved.get("threshold")
        and (after.get("scopeCollections") or []) == (saved.get("scopeCollections") or []),
        {k2: after.get(k2) for k2 in ("meaningThreshold", "threshold", "scopeCollections")},
    )


if __name__ == "__main__":
    main()
