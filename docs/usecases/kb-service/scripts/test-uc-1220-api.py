# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1220, api layer: docs/usecases/knowledge/a-bad-source-rule-is-refused.md. The knowledge service of the stack
`make up` started, as the builder; no model is called. `scratch()` deletes what the run makes."""

from __future__ import annotations

import time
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


def ended(k: Any, run_id: str) -> dict[str, Any]:
    """The sync run once it is over: a run still queued or running proves nothing about the sync."""
    run: dict[str, Any] = {}
    for _ in range(120):
        run = data(k.get(f"/v1/sync-runs/{run_id}"))
        if run.get("status") not in ("queued", "running"):
            break
        time.sleep(0.5)
    return run


BAD = (("modifiedAfter", "next week"), ("sizeUnder", "big"), ("title", ""))


def main() -> None:
    with scratch() as run, client("kb", "builder", run) as k:
        kb = new_base(k, run, "depot-notices")
        src = data(k.post("/v1/sources", json={"type": "text", "name": run.name("notices"), "kbIds": [kb]}))
        notice = {"name": "gate", "title": "Gate hours", "text": "The north gate opens at five in the morning."}
        data(k.post(f"/v1/sources/{src['id']}/items", json=notice))
        # 1 Each rule nobody could apply is refused, and the message names the rule's field.
        for field, value in BAD:
            rule = {"id": "r1", "kind": "exclude", "field": field, "value": value}
            res = k.patch(f"/v1/sources/{src['id']}", json={"rules": [rule]})
            error = (res.json().get("error") or {}) if res.status_code == 400 else {}
            check(
                f"1 a rule on {field} with the value {value!r} is refused, naming the field",
                error.get("code") == "invalid_settings" and field in str(error.get("message")),
                res.text[:200],
            )
        # 2 Nothing of the refused saves is kept.
        rules = data(k.get(f"/v1/sources/{src['id']}"))["rules"]
        check("2 no rule is saved", rules == [], rules)
        # 3 The next sync runs and the document still answers.
        synced = ended(k, data(k.post(f"/v1/sources/{src['id']}/sync"))["id"])
        found = search(k, kb, "north gate opens")
        check(
            "3 the sync run ends in success and the document still answers",
            synced.get("status") == "success" and any("north gate" in p["text"] for p in found),
            {"sync": synced.get("status"), "found": [p["text"][:80] for p in found[:2]]},
        )
        # 4 A rule that can be applied is saved.
        good = {"id": "r2", "kind": "exclude", "field": "title", "value": "draft"}
        k.patch(f"/v1/sources/{src['id']}", json={"rules": [good]}).raise_for_status()
        kept = [r["id"] for r in data(k.get(f"/v1/sources/{src['id']}"))["rules"]]
        check("4 a rule with a real value is saved", kept == ["r2"], kept)
        # 5 The document is named "gate" and titled "Gate hours": a rule on either word takes it out.
        k.patch(f"/v1/sources/{src['id']}", json={"rules": [{**good, "value": "hours"}]}).raise_for_status()
        synced = ended(k, data(k.post(f"/v1/sources/{src['id']}/sync"))["id"])
        left = data(k.get(f"/v1/sources/{src['id']}/items"))["data"]
        check(
            "5 a rule on a word of the document's title leaves it out, and the run says so",
            synced.get("counts", {}).get("excluded") == 1
            and any("title contains" in line for line in synced.get("log", []))
            and left == [],
            {"counts": synced.get("counts"), "log": synced.get("log"), "left": left},
        )
    finish()


main()
