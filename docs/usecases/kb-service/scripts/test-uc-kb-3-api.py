# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-3 clean up a knowledge base's documents, api layer:
docs/usecases/kb-service/clean-up-a-bases-documents.md, steps 2 to 8. The knowledge service on the target; "the agent
cites it" is the search an agent's Knowledge tool makes. No model is called."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, scratch, sync_now

PAGES = [
    {"name": "wire-fees", "title": "Wire fees", "text": "## Fees\n\nAn outgoing domestic wire costs 25 dollars."},
    {"name": "card-limits", "title": "Card limits", "text": "## Limits\n\nA debit card withdraws 500 dollars a day."},
    {"name": "branch-hours", "title": "Branch hours", "text": "## Hours\n\nBranches open at nine on weekdays."},
]


def main() -> None:
    with scratch() as run, client("kb", "admin", run) as k, client("kb", "viewer") as viewer:
        base = data(k.post("/v1/knowledge-bases", json={"name": run.name("branch"), "owner": person("admin")}))
        src = data(k.post("/v1/sources", json={"type": "text", "name": run.name("branch-pages"), "kbIds": [base["id"]]}))
        wire, card, hours = [data(k.post(f"/v1/sources/{src['id']}/items", json=p))["item"]["id"] for p in PAGES]
        documents = f"/v1/knowledge-bases/{base['id']}/documents"

        def rows(**params: str) -> dict[str, dict[str, Any]]:
            return {d["id"]: d for d in data(k.get(documents, params=params))["data"]}

        def bulk(action: str, ids: list[str], **more: str) -> dict[str, Any]:
            return data(k.post("/v1/items/bulk", json={"action": action, "ids": ids, **more}))

        def cites() -> bool:
            body = {"kbIds": [base["id"]], "question": "outgoing domestic wire costs"}
            found = data(k.post("/v1/knowledge-bases/search", json=body)) or {}
            return any(p["title"] == "Wire fees" for p in found.get("passages", []))

        data(k.post(f"/v1/items/{wire}/verify", json={"verified": True}))
        owned = bulk("owner", [wire, card], owner=person("viewer"))
        seen = rows()
        check(
            "2 an owner set on two documents shows on both, each named in the result, and neither is Unowned",
            owned["done"] == 2
            and sorted(r["title"] for r in owned["results"]) == ["Card limits", "Wire fees"]
            and {seen[i]["owner"] for i in (wire, card)} == {person("viewer")}
            and not {wire, card} & set(rows(unowned="true")),
            {"result": owned, "owners": {i: d["owner"] for i, d in seen.items()}},
        )
        retired = bulk("retire", [wire, card])
        check(
            "3 two retired documents leave the default list and appear under Retired",
            retired["done"] == 2 and set(rows()) == {hours} and set(rows(state="retired")) == {wire, card},
            {"result": retired, "default": list(rows()), "retired": list(rows(state="retired"))},
        )
        check("4 search does not cite a retired document's fact", not cites(), "Wire fees was cited")

        changed = PAGES[0] | {"text": "## Fees\n\nAn outgoing domestic wire costs 30 dollars."}
        data(k.post(f"/v1/sources/{src['id']}/items", json=changed))
        sync_now(k, src["id"])
        check(
            "5 a sync after the retired document changed leaves it retired",
            wire in rows(state="retired") and wire not in rows() and not cites(),
            {"default": list(rows()), "retired": list(rows(state="retired"))},
        )
        exported = k.get(documents, params={"format": "csv", "state": "retired"}).text
        check(
            "7 the export with the Retired filter on holds those rows only",
            "Wire fees" in exported and "Card limits" in exported and "Branch hours" not in exported,
            exported[:400],
        )
        data(k.delete(f"/v1/items/{wire}/retired"))
        back = rows().get(wire, {})
        check(
            "6 restored, it is cited again and verified as before",
            cites() and back.get("verified") is True,
            {key: back.get(key) for key in ("state", "verified")},
        )
        refused = [
            viewer.post("/v1/items/bulk", json={"action": "retire", "ids": [hours]}).status_code,
            viewer.put(f"/v1/items/{hours}/retired", json={}).status_code,
            viewer.delete(f"/v1/items/{card}/retired").status_code,
        ]
        theirs = data(viewer.get(documents, params={"state": "retired"}))["data"]
        check(
            "8 a viewer reads the same Retired list and can neither retire nor restore",
            refused == [403, 403, 403] and [d["id"] for d in theirs] == [card] and hours in rows(),
            {"refused": refused, "viewer": [d["id"] for d in theirs]},
        )
    finish()


if __name__ == "__main__":
    main()
