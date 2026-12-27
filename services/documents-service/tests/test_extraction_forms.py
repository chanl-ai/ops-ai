"""A fillable PDF form read through `Extractor.ask`, by failure mode: a value typed into the form missed because only
the text layer was read; a field the form fills still sent to the model; fields the form does not fill left unasked
or the mapped ones asked again with them; a value that cannot be told from one the model read; a template that
matches a partly filled form dropping the form's values, or the model asked for what the template reads.

The read needs no database: the extractions table is in memory, files-service is faked and the model is scripted to
answer every field it is asked as not found, keeping the keys it was asked for. The form is the reader's fixture,
whose text layer holds only the labels and the title."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from ops_documents.extraction import Extractor
from ops_documents.files import Files, Who
from ops_documents.store.extractions import ExtractionRow
from ops_extract.boxes import runs, tokens, union
from ops_extract.layout import build_layout
from ops_files_client.testing import FakeFilesService

FORM = (Path(__file__).parents[3] / "packages/ops_ingest/tests/fixtures/form.pdf").read_bytes()
TENANT, TEAM = "t_forms", "team_ops"

# What was typed into each of the form's eight fields, which the text layer does not hold.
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
NICKNAME: dict[str, Any] = {"key": "nickname", "type": "text"}
FILLED = ("full_name", "policy_number", "email")
# A field no form field is named for, whose value is printed on the page: only a template zone over it can read it.
TITLE: dict[str, Any] = {"key": "form_title", "type": "text"}
TITLE_TEXT = "Member enrolment form"


def enrolment_template() -> dict[str, Any]:
    """Anchors at three printed labels and a zone over the printed title, as templates infer them."""
    words = [w for w in build_layout(FORM, filename="form.pdf")["words"] if w["page"] == 1]
    anchors = [{"text": t, "box": union(next(runs(words, tokens(t))))} for t in (TITLE_TEXT, "Policy number", "Email")]
    x0, top, x1, bottom = union(next(runs(words, tokens(TITLE_TEXT))))
    zone = {"field": "form_title", "box": [x0 - 0.01, top - 0.006, min(x1 + 0.02, 0.99), bottom + 0.006]}
    return {"id": "tpl_enrolment", "pages": [{"page": 1, "anchors": anchors, "zones": [zone]}]}


class Rows:
    """The extractions table in memory, as far as a read that runs now touches it."""

    def __init__(self) -> None:
        self.rows: dict[str, ExtractionRow] = {}

    async def insert(self, values: dict[str, Any]) -> ExtractionRow:
        known = {k: v for k, v in values.items() if k in ExtractionRow.model_fields}
        row = ExtractionRow(**known, outcome=None, result=None, error_code=None, error=None, finished_at=None)
        self.rows[row.id] = row
        return row

    async def start(self, extraction_id: str, at: Any) -> bool:
        row = self.rows[extraction_id]
        self.rows[extraction_id] = row.model_copy(update={"status": "running", "attempts": row.attempts + 1})
        return True

    async def finish(
        self, extraction_id: str, *, status: str, at: Any, outcome: str | None = None, result: Any = None,
        error_code: str | None = None, error: str | None = None, tokens: Any = None, fingerprint: str | None = None,
    ) -> None:  # fmt: skip
        row = self.rows[extraction_id]
        self.rows[extraction_id] = row.model_copy(
            update={
                "status": status,
                "outcome": outcome,
                # Saved as text and read back, as the table does, so a value JSON cannot hold fails here too.
                "result": None if result is None else json.loads(json.dumps(result)),
                "error_code": error_code,
                "error": error,
                "finished_at": at,
                "revision": row.revision + 1,
                "layout_fingerprint": fingerprint,
            }
        )

    async def get(self, extraction_id: str) -> ExtractionRow | None:
        return self.rows.get(extraction_id)


class Runner:
    """The job loop, which a read that runs now never uses."""

    def register(self, kind: str, run: Any) -> None:
        return None


class Floor:
    async def floor(self, tenant: str, team: str) -> float:
        return 0.8


class Reader:
    """The model: finds nothing in any field it is asked, and keeps the keys of each ask."""

    def __init__(self) -> None:
        self.asked: list[list[str]] = []

    async def structured(self, system: str, user: str, schema: dict[str, Any], **kw: Any) -> Any:
        keys = [*schema["properties"]]
        self.asked.append(keys)
        return {k: {"value": None, "quote": None, "page": None} for k in keys}


async def read(fields: list[Any], templates: list[Any] | None = None) -> tuple[dict[str, Any], Reader]:
    fake = FakeFilesService()
    stored = await fake.client().write(
        TENANT, TEAM, FORM, name="form.pdf", mime="application/pdf", purpose="case_attachment", uploaded_by="x",
        sensitivity=None,
    )  # fmt: skip
    await fake.client(service="scanner", scopes=["files:decide"]).report_scan(
        TENANT, stored.file.id, status="clean", engine="clamav"
    )
    model = Reader()
    extractor = Extractor(
        Files(fake.client(service="documents", scopes=["files:view", "files:edit"])),
        cast(Any, Rows()),
        model,
        Floor(),
        second_opinion=False,
        runner=cast(Any, Runner()),
    )
    who = Who(tenant_id=TENANT, team=TEAM, actor="usr_dev")
    asked: dict[str, Any] = {"fields": fields, "ocr": False, **({"templates": templates} if templates else {})}
    status, body = await extractor.ask(who, stored.file.id, asked, inline=True)
    # A read that failed would pass every check below that expects nothing, so it is refused here.
    assert (status, body["status"]) == (200, "done"), body
    return cast(dict[str, Any], body), model


async def test_a_value_typed_into_a_form_is_found_though_the_text_layer_does_not_hold_it() -> None:
    body, _ = await read(FIELDS)
    assert {k: body["fields"][k]["value"] for k in TYPED} == TYPED
    assert {k: body["fields"][k]["status"] for k in TYPED} == dict.fromkeys(TYPED, "found")


async def test_a_form_whose_values_fill_every_field_asks_the_model_nothing() -> None:
    body, model = await read(FIELDS)
    assert model.asked == []
    assert body["path"] == "form"


async def test_only_the_fields_the_form_does_not_fill_go_to_the_model() -> None:
    """The other five form fields name no field of this type, so none of them is assigned to a field."""
    body, model = await read([*(f for f in FIELDS if f["key"] in FILLED), NICKNAME])
    assert model.asked == [["nickname"]]
    assert {k: v["value"] for k, v in body["fields"].items()} == {**{k: TYPED[k] for k in FILLED}, "nickname": None}


async def test_a_partly_filled_form_that_matches_a_template_gets_both_its_form_and_template_values() -> None:
    """The template reads the printed title, the form fills the typed fields, and the model is asked nothing: a template
    hit must not drop the typed values, and the typed values must not send the printed title to the model."""
    template = enrolment_template()
    alone, _ = await read([TITLE], templates=[template])
    # The guard: this template matches the file and reads its title on its own, so what fails below is the form's doing.
    assert (alone["path"], alone["fields"]["form_title"]["value"]) == ("template", TITLE_TEXT), alone
    body, model = await read([*(f for f in FIELDS if f["key"] in FILLED), TITLE], templates=[template])
    assert model.asked == []
    expected = {**{k: TYPED[k] for k in FILLED}, "form_title": TITLE_TEXT}
    assert {k: v["value"] for k, v in body["fields"].items()} == expected


async def test_a_value_taken_from_a_form_names_the_form_field_it_came_from() -> None:
    body, _ = await read(FIELDS)
    citation: dict[str, Any] = body["fields"]["policy_number"].get("citation") or {}
    assert {k: citation.get(k) for k in ("kind", "name", "page")} == {
        "kind": "form_field",
        "name": "policy_number",
        "page": 1,
    }
