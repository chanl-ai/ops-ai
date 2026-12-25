# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1016, api layer: docs/usecases/kb-service/a-source-moved-to-another-collection.md. The knowledge service of the
stack `make up` started, as the builder; no model is called. `scratch()` deletes what the run makes."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, scratch


def search(k: Any, kb_id: str, question: str, conditions: list[dict[str, str]] | None = None) -> list[dict[str, Any]]:
    ask: dict[str, Any] = {"kbIds": [kb_id], "question": question}
    if conditions:
        ask["filters"] = {"match": "all", "conditions": conditions}
    return (data(k.post("/v1/knowledge-bases/search", json=ask)) or {}).get("passages") or []


def new_base(k: Any, run: Any, name: str) -> str:
    made = k.post("/v1/knowledge-bases", json={"name": run.name(name), "owner": person("builder")})
    return data(made)["id"]


ASK = "windscreen claim repair invoice"


def titles(k: Any, kb: str, key: str, value: str) -> list[str]:
    return [p["title"] for p in search(k, kb, ASK, [{"key": key, "op": "is", "value": value}])]


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k:
        kb = new_base(k, run, "claims")
        body = {"type": "push", "name": run.name("handbooks"), "kbIds": [kb]}
        src = data(k.post("/v1/sources", json={**body, "collection": "claims", "sensitivity": "internal"}))
        handbook = {
            "name": "claims-handbook",
            "title": "Claims handbook",
            "text": "A windscreen claim is paid within five working days of the repair invoice.",
        }
        data(k.post(f"/v1/sources/{src['id']}/items", json=handbook))
        first = titles(k, kb, "department", "claims")
        check("1 a condition on the source's collection finds its passage", first == ["Claims handbook"], first)
        # 2 The source moves to another collection; nothing is pushed or split again.
        k.patch(f"/v1/sources/{src['id']}", json={"collection": "underwriting"}).raise_for_status()
        new, old = titles(k, kb, "department", "underwriting"), titles(k, kb, "department", "claims")
        check("2 the passage is found under the new collection", new == ["Claims handbook"], new)
        check("3 the passage is no longer found under the old collection", old == [], old)
        # 4 The same for the sensitivity.
        k.patch(f"/v1/sources/{src['id']}", json={"sensitivity": "confidential"}).raise_for_status()
        new, old = titles(k, kb, "sensitivity", "confidential"), titles(k, kb, "sensitivity", "internal")
        check(
            "4 after a change of sensitivity the passage is found under the new one only",
            (new, old) == (["Claims handbook"], []),
            {"confidential": new, "internal": old},
        )
    finish()


main()
