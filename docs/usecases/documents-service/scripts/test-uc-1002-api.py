# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1002 A filled-in form is read without asking the model, api layer:
docs/usecases/files-and-documents/read-a-filled-form-without-the-model.md.

Own services and a scripted model: models-service on the fake OpenAI, files-service with scanning off, platform-service
for the team floor and documents-service. The fake answers every field it is asked as not found, so a read that goes to
the model finds none of the form's typed values and leaves a call in models-service's log; only a read that takes the
values from the form's own fields can pass. The form is the reader's fixture: its answers sit in the form dictionary,
with no appearance streams, so the page text holds only the labels."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any

import httpx
from usecase_harness import (
    ROOT,
    bearer,
    check,
    data,
    every_page,
    fake_openai,
    finish,
    in_team,
    kb,
    models,
    platform,
    service_headers,
    signed_in,
)

FORM = ROOT / "packages" / "ops_ingest" / "tests" / "fixtures" / "form.pdf"
NAME = "harborpine-enrolment-form.pdf"
OPS = in_team("team_ops")
MODELS_ADMIN = service_headers("models")

# What was typed into each of the form's eight fields; the page's own text holds only their labels.
TYPED: dict[str, Any] = {
    "form_id": "WX-4471-B",
    "full_name": "Marisol Okonkwo-Reyes",
    "date_of_birth": "1987-03-14",
    "policy_number": "PL-90385217",
    "phone": "+1 415 555 0142",
    "email": "m.okonkwo@example.org",
    "received_date": "2026-02-19",
    "consent": True,
}
KINDS = {"date_of_birth": "date", "received_date": "date", "consent": "boolean"}
FIELDS: list[dict[str, Any]] = [{"key": k, "type": KINDS.get(k, "text")} for k in TYPED]
# A read that names three of the form's fields and one the form has nothing for.
SOME = ("full_name", "policy_number", "email")
NICKNAME: dict[str, Any] = {"key": "nickname", "type": "text"}
NOT_FOUND = {"value": None, "quote": None, "page": None}


def model_rules(into: Path) -> Path:
    """The scripted model: any ask that lists form_id or nickname is answered with every field not found."""
    answer = dict.fromkeys([*TYPED, NICKNAME["key"]], NOT_FOUND)
    rules = {"rules": [{"when": r"^Fields:.*- (form_id|nickname) \(", "tool": "final_result", "arguments": answer}]}
    into.mkdir(parents=True, exist_ok=True)
    (into / "script.json").write_text(json.dumps(rules))
    return into


def upload(files: httpx.Client) -> str:
    body = FORM.read_bytes()
    meta = {"name": NAME, "size": len(body), "mime": "application/pdf", "purpose": "case_attachment"}
    ticket = data(files.post("/v1/files/uploads", json={**meta, "digest": hashlib.sha256(body).hexdigest()}))
    files.put(ticket["uploadUrl"], headers=ticket.get("headers") or {}, content=body).raise_for_status()
    return str(data(files.post(f"/v1/files/uploads/{ticket['fileId']}/complete"))["file"]["id"])


def read(documents: httpx.Client, file_id: str, fields: list[dict[str, Any]]) -> dict[str, Any]:
    """Reads the file into `fields`, then fetches the stored read, which is what the console opens."""
    asked = documents.post("/v1/documents/extractions", json={"fileId": file_id, "fields": fields, "ocr": False})
    started: dict[str, Any] = data(asked) or {"error": asked.text[:300]}
    if "id" not in started:
        return started
    return data(documents.get(f"/v1/documents/extractions/{started['id']}")) or started


def values(read_: dict[str, Any]) -> dict[str, Any]:
    return {k: (f or {}).get("value") for k, f in (read_.get("fields") or {}).items()}


def citations(read_: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {k: (f or {}).get("citation") or {} for k, f in (read_.get("fields") or {}).items()}


def model_calls(model_admin: httpx.Client, run_id: str) -> list[dict[str, Any]]:
    """Every call models-service logged for one read: a read's model calls carry its extraction id as their run."""
    logged = every_page(model_admin, "/v1/models/calls", headers=MODELS_ADMIN)
    return [c for c in logged if c.get("runId") == run_id]


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="uc1002-") as tmp,
        platform() as (people, _inner),
        fake_openai(model_rules(Path(tmp) / "fake-model")) as fake,
        models({"OPS_MODELS_FAKE_OPENAI_URL": fake}) as models_url,
        kb(
            Path(tmp) / "files",
            models_url=models_url,
            platform_url=str(people.base_url).rstrip("/"),
            document_types=True,
        ) as knowledge,
        httpx.Client(base_url=models_url, timeout=30) as model_admin,
        httpx.Client(base_url=knowledge.files_url, headers=OPS, timeout=60) as files,
        httpx.Client(base_url=knowledge.documents_url, headers=OPS, timeout=180) as documents,
    ):
        # A team that sets nothing sees personal data masked, which would show the phone and the email as placeholders
        # and hide whether each value came from the form; this case proves the source, so the team shows them in full.
        james = bearer(signed_in(people, "j.richardson@harborpine.example"), "team_ops")
        shown = people.put("/v1/policies/aiStepsMaskPersonalData", json={"value": False}, headers=james)
        check(
            "0 the team shows personal data in full, so a value read is the value typed",
            shown.status_code == 200,
            shown.text[:200],
        )

        file_id = upload(files)

        whole = read(documents, file_id, FIELDS)
        found = {k: (f or {}).get("status") for k, f in (whole.get("fields") or {}).items()}
        check(
            "1 every value typed into the form is found, and the read took the form's path",
            whole.get("status") == "done"
            and whole.get("path") == "form"
            and values(whole) == TYPED
            and found == dict.fromkeys(TYPED, "found"),
            {"status": whole.get("status"), "path": whole.get("path"), "values": values(whole), "found": found},
        )

        cited = citations(whole)
        policy = cited.get("policy_number") or {}
        check(
            "2 each value names the form field it came from, with the file and page",
            {k: c.get("kind") for k, c in cited.items()} == dict.fromkeys(TYPED, "form_field")
            and (policy.get("name"), policy.get("page"), policy.get("fileId")) == ("policy_number", 1, file_id),
            {"policy_number": policy, "kinds": {k: c.get("kind") for k, c in cited.items()}},
        )

        asked_whole = model_calls(model_admin, str(whole.get("id")))
        check(
            "3 the model was asked nothing for a form whose fields fill every field wanted",
            whole.get("id") is not None and asked_whole == [],
            {"calls": [(c.get("alias"), c.get("outcome")) for c in asked_whole]},
        )

        partly = read(documents, file_id, [*(f for f in FIELDS if f["key"] in SOME), NICKNAME])
        asked_partly = model_calls(model_admin, str(partly.get("id")))
        partly_values = values(partly)
        check(
            "4 a form that fills only some of the fields gives those from the form and asks the model for the rest",
            partly.get("status") == "done"
            and partly_values == {**{k: TYPED[k] for k in SOME}, "nickname": None}
            and all((citations(partly).get(k) or {}).get("kind") == "form_field" for k in SOME)
            and len(asked_partly) >= 1,
            {"status": partly.get("status"), "values": partly_values, "calls": len(asked_partly)},
        )
        finish()


if __name__ == "__main__":
    main()
