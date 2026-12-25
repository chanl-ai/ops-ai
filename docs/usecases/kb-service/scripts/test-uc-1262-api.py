# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1262, api layer: docs/usecases/knowledge/form-field-as-a-search-condition.md. Runs on a local stack as the builder: a
file source maps the form field PolicyNumber to the document detail `policy`, a filled motor claim form is added and
synced, and a search with a condition on `policy` must find the form for its own number and nothing for another. What
the run makes carries its own prefix and `scratch()` deletes it at the end. No model is called."""

from __future__ import annotations

from typing import Any

import format_files as made
from usecase_harness import check, client, data, finish, person, put_in_files, scratch

NAME = "motor-claim.pdf"
QUESTION = f"PolicyNumber {made.POLICY}"


def policy_is(value: str) -> dict[str, Any]:
    return {"match": "all", "conditions": [{"key": "policy", "op": "is", "value": value}]}


def main() -> None:
    with scratch() as run, client("files", "builder", run) as fl, client("kb", "builder", run) as k:
        mapping = [{"key": "policy", "from": "field:PolicyNumber"}]
        source = data(k.post("/v1/sources", json={"type": "file", "name": run.name("Claim forms"), "owner": person("builder"), "metadataMapping": mapping}))
        kb = data(k.post("/v1/knowledge-bases", json={"name": run.name("Motor claims"), "owner": person("builder"), "sourceIds": [source["id"]]}))["id"]
        file_id = put_in_files(fl, NAME, made.claim_form_pdf())
        k.post(f"/v1/sources/{source['id']}/files", json={"fileIds": [file_id]}).raise_for_status()
        k.post(f"/v1/sources/{source['id']}/sync").raise_for_status()
        row = made.settled(k, kb, {NAME}).get(NAME, {})

        # 1 The form is read: with no condition, a question in its own words reaches a passage holding the number typed
        # into the field.
        plain = made.search(k, kb, QUESTION)
        check("1 the filled form is indexed and its typed policy number is searchable", row.get("status") == "indexed" and any(made.POLICY in p.get("text", "") for p in plain), {"status": row.get("status"), "error": row.get("error"), "passages": made.shown(plain)})

        # 2 A condition on the mapped detail finds the form by the value typed into its field.
        mine = made.search(k, kb, QUESTION, filters=policy_is(made.POLICY))
        check("2 the condition policy is MC-55820713 finds the claim form's passage", any(NAME in str(p.get("title")) and made.POLICY in p.get("text", "") for p in mine), made.shown(mine))

        # 3 The paired refusal: the same question with another policy's number finds nothing.
        other = made.search(k, kb, QUESTION, filters=policy_is("MC-00000000"))
        check("3 the condition policy is MC-00000000 finds no passage", other == [], made.shown(other))
    finish()


main()
