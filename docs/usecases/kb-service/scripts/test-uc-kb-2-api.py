# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-2 keep a document's trust current, api layer: docs/usecases/kb-service/keep-a-document-trusted.md, steps 1 to
7. The knowledge service on the target; "the agent cites it" is the search an agent's Knowledge tool makes. No model is
called."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from usecase_harness import check, client, data, finish, person, scratch

QUESTION = "outgoing domestic wire costs"
NOTE = "The fee changed in November."
PAGE = {"name": "wire-fees", "title": "Wire fees", "text": "## Fees\n\nAn outgoing domestic wire costs 25 dollars."}


def cited(k: Any, kb_id: str) -> list[dict[str, Any]]:
    found = data(k.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": QUESTION})) or {}
    return [p for p in found.get("passages", []) if p["title"] == "Wire fees"]


def main() -> None:
    today = datetime.now(UTC).date()
    due = (today + timedelta(days=90)).isoformat()
    with scratch() as run, client("kb", "admin", run) as k, client("kb", "viewer") as viewer:
        base = data(k.post("/v1/knowledge-bases", json={"name": run.name("payments"), "owner": person("admin")}))
        src = data(
            k.post("/v1/sources", json={"type": "text", "name": run.name("payment-pages"), "kbIds": [base["id"]]})
        )
        item = data(k.post(f"/v1/sources/{src['id']}/items", json=PAGE))["item"]["id"]

        def document() -> dict[str, Any]:
            return data(k.get(f"/v1/items/{item}"))

        data(k.post(f"/v1/items/{item}/verify", json={"verified": True, "until": due}))
        shown = document()
        check(
            "1 verified with a review date, the document shows Verified and the date",
            (shown["state"], shown["reviewDue"]) == ("verified", due),
            {key: shown.get(key) for key in ("state", "reviewDue")},
        )
        found = cited(k, base["id"])
        check("2 search cites the document as verified", bool(found) and all(p["verified"] for p in found), found)

        flag = data(viewer.post(f"/v1/items/{item}/flags", json={"kind": "outdated", "note": NOTE}))
        check(
            "3 a viewer flags it; it shows Check requested and is still cited",
            bool(flag) and document()["state"] == "check_requested" and bool(cited(k, base["id"])),
            {"flag": flag, "state": document()["state"]},
        )
        waiting = data(k.get(f"/v1/knowledge-bases/{base['id']}/documents", params={"needsCheck": "true"}))["data"]
        check(
            "4 Needs my check lists it with the flag and its note",
            [d["id"] for d in waiting] == [item] and [f["note"] for f in waiting[0]["openFlags"]] == [NOTE],
            waiting,
        )
        data(k.put(f"/v1/items/{item}/outdated", json={"note": "Superseded"}))
        check(
            "5 marked outdated, search no longer cites it",
            document()["state"] == "outdated" and not cited(k, base["id"]),
            {"state": document()["state"], "cited": cited(k, base["id"])},
        )
        data(k.delete(f"/v1/items/{item}/outdated"))
        for opened in document()["openFlags"]:
            data(k.patch(f"/v1/knowledge-flags/{opened['id']}", json={"status": "resolved"}))
        yesterday = (today - timedelta(days=1)).isoformat()
        data(k.patch(f"/v1/items/{item}/review-by", json={"reviewDue": yesterday}))
        shown = document()
        check(
            "6 with the mark cleared and the review date past, verification has expired: review overdue",
            (shown["state"], shown["staleReason"]) == ("verification_expired", "Review overdue"),
            {key: shown.get(key) for key in ("state", "staleReason", "openFlags")},
        )
        with client("kb", "chat_user") as chat:
            flags = [chat.post(f"/v1/items/{item}/flags", json={"kind": "check"}).status_code for _ in range(2)]
            refused = [
                chat.post(f"/v1/items/{item}/verify", json={"verified": True}).status_code,
                chat.put(f"/v1/items/{item}/outdated", json={"note": "no"}).status_code,
            ]
        mine = [f for f in document()["openFlags"] if f["raisedBy"] == person("chat_user")]
        check(
            "7 a Chat user flags it, once while the flag is open, and can neither verify it nor mark it outdated",
            flags[0] in (200, 201) and len(mine) == 1 and all(code in (403, 404) for code in refused),
            {"flags": flags, "open": mine, "refused": refused},
        )
    finish()


if __name__ == "__main__":
    main()
