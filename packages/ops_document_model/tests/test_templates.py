# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The two templates a team starts with and how a document is composed from one. By failure mode: a new document asks
for more than a person fills in at one sitting; a passage left out is still there, or a fact only it used is still asked
for; the note is missing, or a template stores it; a template holds a picture, a value or another private thing of the
document it came from; a shipped template's words change under the version teams already hold.

A template is read here as the design's keys: `id`, `version`, `kind`, `name`, `parts` (`key`, `piece`), `page`,
`theme`, `needs` and `options` (`id`, `label`, `on`, `parts`). `compose` answers the body a create takes: `kind`,
`title`, `typeVersion`, `pieces` and `ops`. `checked` takes a template as sent and answers one `compose` takes."""

from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path
from typing import Any

import pytest

from ops_contracts import pieces as p
from ops_document_model.slides import refusal

SAMPLE = Path(__file__).parents[3] / "scripts" / "sample-team"
# Every file in the folder, so a starter that is added is checked without being named here.
STARTERS = tuple(sorted(file.stem for file in (SAMPLE / "templates").glob("*.json")))
# One line a version of each, added when its words change and never changed afterwards: the SHA-256 of the template
# as JSON with sorted keys and no spaces. An import goes by the version, so words that change under a version never
# reach the teams that hold it.
DIGESTS = SAMPLE / "template-digests.json"
LOAN_FACTS = ["amount", "client", "lender", "offerDate", "officer", "openUntil", "project", "rate", "term"]
PAYMENT_FACTS = ["fee", "firstPayment", "payment"]
PICTURE = "fil_00000000000000000000000000000000"


def _templates() -> Any:
    return importlib.import_module("ops_document_model.templates")


def _places() -> Any:
    return importlib.import_module("ops_document_model.places")


def _wire(answer: Any) -> Any:
    return answer.model_dump(mode="json", by_alias=True, exclude_none=True) if hasattr(answer, "model_dump") else answer


def _starter(name: str) -> tuple[Any, dict[str, Any]]:
    """A shipped template as a team holds it, and as its keys."""
    held = _templates().checked(json.loads((SAMPLE / "templates" / f"{name}.json").read_text()))
    return held, _wire(held)


def _composed(template: Any, **given: Any) -> dict[str, Any]:
    body = _wire(_templates().compose(template, **given))
    p.PIECES.validate_python(body["pieces"])
    return body


def _option(template: dict[str, Any], label: str) -> str:
    return next(o["id"] for o in template["options"] if o["label"] == label)


def _as_they_come(template: dict[str, Any]) -> list[str]:
    return [o["id"] for o in template["options"] if o["on"]]


def _facts(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        op["name"]: {k: v for k, v in op.items() if k not in ("op", "name")}
        for op in body["ops"]
        if op["op"] == "setField"
    }


def _left(body: dict[str, Any]) -> list[str]:
    """The kind of each thing a document made from this body has left to fill in."""
    pages: list[Any] = [op["page"] for op in body["ops"] if op["op"] == "setPage"]
    page: Any = pages[0] if pages else {}
    facts = {name: p.Fact.model_validate(fact) for name, fact in _facts(body).items()}
    said = _wire(
        _places().to_fill(p.PIECES.validate_python(body["pieces"]), facts, p.PageSettings.model_validate(page))
    )
    return [i["kind"] for i in said["items"]]


def _normal(piece: dict[str, Any]) -> dict[str, Any]:
    return p.PIECES.validate_python([piece])[0].model_dump(mode="json", by_alias=True, exclude_none=True)


def test_every_starter_asks_for_little() -> None:
    for name in STARTERS:
        held, template = _starter(name)
        left = _left(_composed(held))
        facts, others = left.count("fact"), len([k for k in left if k not in ("fact", "note")])
        notes = 0 if template["kind"] == "deck" else 1
        assert (facts <= 12, others <= 7, left.count("note")) == (True, True, notes), (name, left)
        assert len([n for n in template["needs"] if n["required"]]) <= 9, name
        assert len(template["needs"]) <= 50 and all(n["label"] for n in template["needs"]), name
    held, loan = _starter("loan-proposal")
    new = _composed(held)
    assert _as_they_come(loan) == [o["id"] for o in loan["options"]], "what the chat is told has a place to stand"
    assert sorted(_facts(new)) == sorted([*LOAN_FACTS, *PAYMENT_FACTS])
    assert sorted(name for name, fact in _facts(new).items() if fact["required"]) == LOAN_FACTS
    assert not any(fact.get("value") for fact in _facts(new).values())
    left = _left(new)
    assert (len(left), left.count("fact"), left.count("note")) == (20, 12, 1), left
    unsecured = _composed(held, options=[o for o in _as_they_come(loan) if o != _option(loan, "Security")])
    assert len(_left(unsecured)) == 19, "the passage on security holds one place"


def test_composing_keeps_what_was_ticked_and_typed() -> None:
    is_note = _places().is_note
    for name in STARTERS:
        held, template = _starter(name)
        stored = p.PIECES.validate_python([part["piece"] for part in template["parts"]])
        assert not any(is_note(piece) for piece in stored), f"{name} stores the note"
        optional = {key: o["id"] for o in template["options"] for key in o["parts"]}
        assert set(optional) <= {part["key"] for part in template["parts"]}, name
        choices = [_as_they_come(template), [], [o["id"] for o in template["options"]]]
        choices += [[o["id"] for o in template["options"] if o["id"] != off["id"]] for off in template["options"]]
        for kept in choices:
            body = _composed(held, options=kept)
            at = 1 if body["pieces"][0]["kind"] == "cover" else 0
            notes = [n for n, piece in enumerate(p.PIECES.validate_python(body["pieces"])) if is_note(piece)]
            deck = template["kind"] == "deck"
            assert notes == ([] if deck else [at]), (name, kept, "the note stands once, after the cover or first")
            # Everything else is the template's parts in their order, without the passages left out.
            wanted = [part["piece"] for part in template["parts"] if optional.get(part["key"], "") in ("", *kept)]
            rest = body["pieces"] if deck else body["pieces"][:at] + body["pieces"][at + 1 :]
            assert [_normal(x) for x in rest] == [_normal(x) for x in wanted], (name, kept)
            assert body["typeVersion"] == template["version"] and body["kind"] == template["kind"]
        assert _composed(held)["pieces"] == _composed(held, options=_as_they_come(template))["pieces"], name

    held, loan = _starter("loan-proposal")
    note = _composed(held)["pieces"][1]
    assert (note["kind"], note["attrs"]["style"]) == ("text", "callout")
    assert note["text"] == (
        "This text is a starting point. Read every sentence and have the terms checked before you send it. "
        "Then delete this note."
    )
    # A whole page left out takes its page break with it.
    breaks = [
        [x["kind"] for x in _composed(held, options=kept)["pieces"]].count("pageBreak")
        for kept in (
            _as_they_come(loan),
            [o for o in _as_they_come(loan) if o != _option(loan, "Your business today")],
            [],
        )
    ]
    assert breaks == [5, 4, 3], "six pages as it comes, one fewer for each page left out"
    # A fact only a passage uses is asked for with that passage alone.
    no_fee = _composed(held, options=[o for o in _as_they_come(loan) if o != _option(loan, "Payments and fee")])
    assert sorted(set(_facts(_composed(held))) - set(_facts(no_fee))) == PAYMENT_FACTS
    # What was typed is kept: the title, and a value under the fact's own label and type.
    typed = _composed(held, title="Loan proposal for Alder Street Bakery", fields={"client": "Alder Street Bakery LLC"})
    client = next(n for n in loan["needs"] if n["name"] == "client")
    said = _facts(typed)["client"]
    assert (typed["title"], said["value"], said["label"], said["required"]) == (
        "Loan proposal for Alder Street Bakery",
        "Alder Street Bakery LLC",
        client["label"],
        True,
    )
    assert _composed(held)["title"] == loan["name"]
    kinds = [op["op"] for op in typed["ops"]]
    assert set(kinds) == {"setPage", "setTheme", "setField"} and len(kinds) <= 60, kinds
    for unknown in ({"fields": {"nobody": "x"}}, {"options": ["no-such-passage"]}):
        with pytest.raises(ValueError):
            _templates().compose(held, **unknown)

    # A template without a cover starts with the note.
    plain = _templates().checked(
        {
            "id": "tpl_plain",
            "version": 1,
            "kind": "document",
            "name": "Plain",
            "description": "",
            "parts": [{"key": "opening", "piece": {"kind": "text", "text": "Dear {client},"}}],
            "needs": [{"name": "client", "label": "Client", "type": "text", "required": True, "hint": None}],
            "options": [],
        }
    )
    assert [is_note(x) for x in p.PIECES.validate_python(_composed(plain)["pieces"])] == [True, False]


def _small(**changed: Any) -> dict[str, Any]:
    place = "[Say what secures the loan.]"
    return {
        "id": "tpl_small",
        "version": 1,
        "kind": "document",
        "name": "Small",
        "description": "One page.",
        "parts": [
            {"key": "cover", "piece": {"kind": "cover", "title": "Offer", "subtitle": "{client}"}},
            {"key": "security", "piece": {"kind": "text", "text": f"Security. {place}", "toConfirm": [place]}},
        ],
        "page": {"size": "Letter", "footer": {"left": [[{"kind": "text", "text": "For {client}"}]]}},
        "theme": {"chart": ["1B8060", "C98412", "2F6FA8"]},
        "needs": [{"name": "client", "label": "Borrower", "type": "text", "required": True, "hint": None}],
        "options": [{"id": "security", "label": "Security", "hint": None, "on": False, "parts": ["security"]}],
        **changed,
    }


def test_a_deck_template_makes_slides_and_puts_no_note_on_them() -> None:
    """A deck holds slides alone, and a note on one would be shown to the client, so no deck could be made at all."""
    place = "[Say what you heard.]"
    points = {"kind": "list", "ordered": False, "items": [place], "toConfirm": [place], "slot": "points"}
    title = {"kind": "heading", "level": 1, "text": "For {client}", "slot": "title"}
    slide = {"kind": "slide", "layout": "message", "elements": [title, points]}
    deck = _small(kind="deck", parts=[{"key": "heard", "piece": slide}], page=None, options=[])
    held = _templates().checked({k: v for k, v in deck.items() if v is not None})
    body = _composed(held)
    assert (body["kind"], [x["kind"] for x in body["pieces"]]) == ("deck", ["slide"])
    assert _left(body) == ["fact", "place"]
    assert [x["id"] for x in _templates().shown(held)] == ["heard"]


def test_a_starter_is_checked_and_versioned() -> None:
    checked = _templates().checked
    checked(_small())
    cover, security = (part["piece"] for part in _small()["parts"])
    client = _small()["needs"][0]
    picture = [[{"kind": "image", "fileId": PICTURE, "widthMm": 40, "alt": "Logo"}]]
    refused: dict[str, dict[str, Any]] = {
        "a picture part": _small(parts=[{"key": "p", "piece": {"kind": "image", "fileId": PICTURE, "alt": "Ovens"}}]),
        "a cover's picture": _small(parts=[{"key": "cover", "piece": {**cover, "pictureFileId": PICTURE}}]),
        "a cover's logo": _small(parts=[{"key": "cover", "piece": {**cover, "logoFileId": PICTURE}}]),
        **{f"a picture in {zone}": _small(page={zone: {"left": picture}}) for zone in ("header", "footer")},
        **{
            f"a picture in {zone}": _small(page={"differentFirstPage": True, zone: {"left": picture}})
            for zone in ("firstHeader", "firstFooter")
        },
        "where a part came from": _small(parts=[{"key": "s", "piece": {**security, "origin": {"kind": "chat"}}}]),
        "sources": _small(sources=[{"pieceId": "security", "fileId": PICTURE}]),
        "a value in needs": _small(needs=[{**client, "value": "Alder Street Bakery LLC"}]),
        "an unknown key in needs": _small(needs=[{**client, "source": "crm"}]),
        "two facts of one name": _small(needs=[client, {**client, "label": "Buyer"}]),
        "an entry without brackets": _small(parts=[{"key": "s", "piece": {**security, "toConfirm": ["Security"]}}]),
        "an unknown key": _small(madeFrom="fil_1"),
        "an unknown key in a part": _small(parts=[{"key": "s", "piece": security, "locked": True}]),
        "two options of one id": _small(options=[_small()["options"][0]] * 2),
        "an option naming no part": _small(options=[{**_small()["options"][0], "parts": ["nowhere"]}]),
    }
    kept: list[str] = []
    for name, template in refused.items():
        try:
            checked(template)
        except ValueError:
            continue
        kept.append(name)
    assert not kept, f"a template was taken with: {kept}"

    # Each starter passes the same check, and its words are those its version was given.
    digests = json.loads(DIGESTS.read_text())
    for name in STARTERS:
        _, template = _starter(name)
        checked(template)
        assert template["id"] == f"tpl_{name}", name
        # files-service refuses a slide with more on it than its layout takes, and with it the whole import.
        slides = [x for x in p.PIECES.validate_python([y["piece"] for y in template["parts"]]) if x.kind == "slide"]
        assert [said for x in slides if (said := refusal(x))] == [], name
        versions = digests[name]
        assert sorted(versions, key=int) == [str(n) for n in range(1, template["version"] + 1)], (name, versions)
        words = json.dumps(template, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        assert versions[str(template["version"])] == hashlib.sha256(words).hexdigest(), (
            f"{name} changed under version {template['version']}: raise its version and add the line to {DIGESTS.name}"
        )


def test_a_value_still_typed_in_a_document_is_found_where_it_stands() -> None:
    """A document saved as a template keeps its typed words, so its maker is told which of them are a fact's value."""
    series = [{"name": "Oak Clinic", "values": [1]}]
    costs = [
        ["Ovens", "$170,000", "7.25%", "Fixed by {client}"],
        ["2 vans", "(1,200.50)", "1.4x", "Within 30 days"],
        ["Total", "**USD 480,000**", "", "{rate}"],
    ]
    pieces: list[dict[str, Any]] = [
        {"id": "p1", "kind": "text", "text": "Dear {client}, the rate is {rate}."},
        {"id": "p2", "kind": "text", "text": "We thank **Oak** Clinic for its trust."},
        {"id": "p3", "kind": "table", "columns": ["Rate"], "rows": [["17.25%"], ["7.251"], ["7.25 percent"]]},
        {"id": "p4", "kind": "chart", "type": "bar", "categories": ["Oak Clinic"], "series": series},
        {"id": "p5", "kind": "text", "text": "Fixed for the whole term, 70 months."},
        {"id": "p6", "kind": "image", "fileId": PICTURE, "alt": "Oak Clinic"},
        {"id": "p7", "kind": "table", "columns": ["Item", "2026", "Share", "Note"], "rows": costs},
    ]
    footer = {"left": [[{"kind": "text", "text": "For Oak Clinic"}]]}
    facts = {
        "client": {"value": "Oak Clinic", "label": "Client"},
        "rate": {"value": "7.25%", "label": "Rate", "hint": "As agreed with Oak Clinic"},
        "kind": {"value": "Fixed", "label": "Kind", "options": ["Fixed", "Variable"]},
        "years": {"value": "7", "label": "Years"},
    }
    taken = _templates().snapshot(
        "document",
        p.PIECES.validate_python(pieces),
        page=p.PageSettings.model_validate({"footer": footer}),
        theme=None,
        facts={name: p.Fact.model_validate(fact) for name, fact in facts.items()},
    )
    found = [(x.name, x.piece_id) for x in taken.typed]
    assert found == [("client", "p2"), ("rate", "p3"), ("client", "p4"), ("client", "page"), ("client", None)], found
    assert "7.25 percent" in taken.typed[1].words

    # The figures of a table stay behind, so none of them is typed any more; its words and names go along.
    table = next(x["piece"] for x in taken.body["parts"] if len(x["piece"].get("columns", [])) == 4)
    assert table["columns"] == ["Item", "2026", "Share", "Note"]
    assert table["rows"] == [
        ["Ovens", "[amount]", "[amount]", "Fixed by {client}"],
        ["2 vans", "[amount]", "[amount]", "Within 30 days"],
        ["Total", "[amount]", "", "{rate}"],
    ]
    assert table["toConfirm"] == ["[amount]"], "an emptied table is left to fill in"
