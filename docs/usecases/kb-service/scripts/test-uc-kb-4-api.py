# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-4 search several knowledge bases in one call, api layer:
docs/usecases/kb-service/search-several-bases-at-once.md, steps 2, 3 and 5: the one call an agent holding the bases
makes. The knowledge service on the target; keyword search, so no model decides the outcome."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, scratch

QUESTION = "outgoing domestic wire costs"
HALF = "A domestic wire is taken at the branch."
FEES = [f"An outgoing domestic wire costs {n} dollars." for n in (25, 30, 35)]


def main() -> None:
    with scratch() as run, client("kb", "admin", run) as k, client("kb", "viewer") as viewer:

        def base(name: str, retrieval: dict[str, Any], texts: list[str]) -> str:
            made = data(k.post("/v1/knowledge-bases", json={"name": run.name(name), "owner": person("admin")}))
            body = {"type": "text", "name": run.name(f"{name}-pages"), "kbIds": [made["id"]]}
            src = data(k.post("/v1/sources", json=body))
            for n, text in enumerate(texts):
                page = {"name": f"{name}-{n}", "title": f"{name} {n}", "text": f"## {name} {n}\n\n{text}"}
                data(k.post(f"/v1/sources/{src['id']}/items", json=page))
            data(k.patch(f"/v1/knowledge-bases/{made['id']}", json={"retrieval": {"searchMode": "keyword"} | retrieval}))
            return made["id"]

        def search(api: Any, *ids: str) -> list[dict[str, Any]]:
            body = {"kbIds": list(ids), "question": QUESTION}
            return (data(api.post("/v1/knowledge-bases/search", json=body)) or {}).get("passages", [])

        strict = base("strict", {"threshold": 0.9}, [HALF])
        loose = base("loose", {"threshold": 0.0}, [f"{HALF} Ask a teller."])
        alone, both = search(k, strict), search(k, strict, loose)
        check(
            "2 a question the strict base only half matches is answered from the loose base only",
            not alone and {p["kbId"] for p in both} == {loose},
            {"strict alone": alone, "both": [(p["kbId"], p["title"]) for p in both]},
        )
        # One full match and one half match: with tied passages, which one the limit kept would differ between calls.
        one = base("one", {"chunkLimit": 1, "threshold": 0.0}, [FEES[0], HALF])
        many = base("many", {"chunkLimit": 10, "threshold": 0.0}, FEES)
        taken = [p["kbId"] for p in search(k, one, many)]
        check(
            "3 a base set to return one chunk gives at most one passage beside a base that gives three",
            (taken.count(one), taken.count(many)) == (1, 3),
            {"one": taken.count(one), "many": taken.count(many)},
        )
        mine = [(p["kbId"], p["title"]) for p in search(k, one, many)]
        theirs = [(p["kbId"], p["title"]) for p in search(viewer, one, many)]
        check(
            "5 a viewer gets the same passages, each naming its base",
            bool(theirs) and sorted(theirs) == sorted(mine) and {b for b, _ in theirs} == {one, many},
            {"admin": mine, "viewer": theirs},
        )
    finish()


if __name__ == "__main__":
    main()
