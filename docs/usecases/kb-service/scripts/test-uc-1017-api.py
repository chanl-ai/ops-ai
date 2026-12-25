# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1017, api layer: docs/usecases/kb-service/a-condition-on-a-mapped-detail.md. The knowledge service of the stack
`make up` started, as the builder; no model is called. `scratch()` deletes what the run makes."""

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


ASK = "brake pads inspection"


def feed(k: Any, run: Any, kb: str, region: str, text: str) -> None:
    """A push source whose passages carry a region and a product line, with one manual in it."""
    mapping = [{"key": "region", "from": f"static:{region}"}, {"key": "product_line", "from": "static:buses"}]
    body = {"type": "push", "name": run.name(f"manuals-{region}"), "kbIds": [kb], "metadataMapping": mapping}
    src = data(k.post("/v1/sources", json=body))
    item = {"name": f"brakes-{region}", "title": f"Brakes {region}", "text": text}
    data(k.post(f"/v1/sources/{src['id']}/items", json=item))


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k:
        kb, plain = new_base(k, run, "fleet-manuals"), new_base(k, run, "depot-notices")
        feed(k, run, kb, "north", "In the north depots the brake pads inspection is every 20,000 km.")
        feed(k, run, kb, "south", "In the south depots the brake pads inspection is every 15,000 km.")
        # 1 Settings reads the fields a condition may name from the base.
        keys = data(k.get(f"/v1/knowledge-bases/{kb}"))["metadataKeys"]
        check("1 the base lists the detail fields its sources map, sorted, each once", keys == ["product_line", "region"], keys)
        none = data(k.get(f"/v1/knowledge-bases/{plain}"))["metadataKeys"]
        check("2 a base with no mapped source lists none", none == [], none)
        # 3 A condition on one of the listed fields narrows the search.
        both = sorted(p["title"] for p in search(k, kb, ASK))
        north = [p["title"] for p in search(k, kb, ASK, [{"key": keys[-1] if keys else "region", "op": "is", "value": "north"}])]
        check(
            "3 a condition on a listed field narrows the search to the matching source",
            (both, north) == (["Brakes north", "Brakes south"], ["Brakes north"]),
            {"all": both, "north": north},
        )
    finish()


main()
