# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-986 a builder deletes one document from a knowledge base, api layer:
docs/usecases/kb-service/delete-one-document-from-a-knowledge.md. The knowledge service on the target; no model is
called."""

from __future__ import annotations

from typing import Any

from usecase_harness import OPS_ENV, check, client, data, finish, person, scratch

PAGES = [
    {"name": "wire-fees", "title": "Wire fees", "text": "## Fees\n\nAn outgoing domestic wire costs 25 dollars."},
    {"name": "card-limits", "title": "Card limits", "text": "## Limits\n\nA debit card withdraws 500 dollars a day."},
]


def titles(k: Any, kb_id: str, question: str) -> set[str]:
    found = data(k.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": question})) or {}
    return {p["title"] for p in found.get("passages", [])}


def left_behind(prefix: str) -> list[str]:
    """What the roles team still lists under the run's prefix once the sweep has run."""
    with client("kb", "builder") as k:
        found = []
        for path in ("/v1/knowledge-bases", "/v1/sources"):
            rows = (data(k.get(path, params={"search": prefix, "pageSize": 100})) or {}).get("data", [])
            found += [r["name"] for r in rows if r["name"].startswith(prefix)]
        return found


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k, client("kb", "viewer") as viewer:
        bases = [
            data(k.post("/v1/knowledge-bases", json={"name": run.name(n), "owner": person("builder")}))["id"]
            for n in ("payments", "branch-desk")
        ]
        src = data(k.post("/v1/sources", json={"type": "text", "name": run.name("payment-pages"), "kbIds": bases}))
        fees = [data(k.post(f"/v1/sources/{src['id']}/items", json=p))["item"]["id"] for p in PAGES][0]
        refused = viewer.delete(f"/v1/items/{fees}")
        before = {b: titles(k, b, "domestic wire costs") for b in bases}
        check(
            "1 a viewer cannot delete the document, and both bases still find it",
            refused.status_code == 403 and all("Wire fees" in t for t in before.values()),
            {"status": refused.status_code, "before": before},
        )
        if OPS_ENV == "local":
            # The staging role accounts all sit in one team, so another team's admin can only be signed in on a local stack.
            with client("kb", "security") as outsider:
                blocked = outsider.delete(f"/v1/items/{fees}")
            kept = {b: titles(k, b, "domestic wire costs") for b in bases}
            check(
                "2 a person in another team cannot delete the document, and both bases still find it",
                blocked.status_code in (403, 404) and all("Wire fees" in t for t in kept.values()),
                {"status": blocked.status_code, "kept": kept},
            )
        else:
            print("SKIP 2 another team's person: no second-team role account on staging, run it on a local stack", flush=True)
        gone = k.delete(f"/v1/items/{fees}")
        after = {b: titles(k, b, "domestic wire costs") for b in bases}
        check(
            "3 the builder deletes it and it leaves search in both bases it was in",
            gone.status_code == 204 and all("Wire fees" not in t for t in after.values()),
            {"status": gone.status_code, "text": gone.text[:200], "after": after},
        )
        data(k.post(f"/v1/sources/{src['id']}/sync"))
        held = {i["title"] for i in data(k.get(f"/v1/sources/{src['id']}/items"))["data"]}
        check(
            "4 a sync of its source does not bring it back, and the other page stays",
            held == {"Card limits"} and all("Wire fees" not in titles(k, b, "domestic wire costs") for b in bases),
            held,
        )
        again = k.get(f"/v1/items/{fees}")
        check("5 opening the deleted document answers not found", again.status_code == 404, again.status_code)
    # The sweep runs when the scratch block ends, so what is left is read after it, from a fresh client.
    check("everything the run made is gone from the roles team", not left_behind(run.prefix), left_behind(run.prefix))
    finish()


if __name__ == "__main__":
    main()
