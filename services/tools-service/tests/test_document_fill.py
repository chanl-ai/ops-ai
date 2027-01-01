# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Filling a document made from a template by chat. By failure mode: values are typed over `{name}` and the other
places stay empty (V1); a made-up name makes a new fact nobody sees (V2); a typed replacement is refused with the wrong
way out (V3); a part is rewritten as plain words and loses its links to the facts (V4); the assistant is not told how
to fill, or what is still empty, and says it is all done (V5).

Both services run as processes (document_stack.py), on the shipped Loan proposal as composing makes it."""

from __future__ import annotations

import json
import re
from collections.abc import Generator
from pathlib import Path
from typing import Any, cast

import pytest

from ops_document_model import templates

from .document_stack import WRITTEN, Stack, document_stack


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Generator[Stack]:
    with document_stack(tmp_path_factory.mktemp("fill")) as running:
        yield running


LOAN = Path(__file__).parents[3] / "scripts/sample-team/templates/loan-proposal.json"


def _proposal(stack: Stack, tenant: str) -> dict[str, Any]:
    """The loan proposal as it is made with its own choices."""
    made = templates.compose(templates.checked(json.loads(LOAN.read_text())))
    body = {name: made[name] for name in ("kind", "title", "pieces", "ops")}
    return stack.files(tenant, "POST", WRITTEN, json={**body, "threadId": "thr_review", "turnId": "turn_0"})


def _of(doc: dict[str, Any], kind: str) -> dict[str, Any]:
    return next(p for p in doc["pieces"] if p["kind"] == kind)


VALUES = {"client": "Alder Street Bakery LLC", "amount": "$480,000", "lender": "Harbor Bank", "rate": "7.5%"}


def _written(given: object) -> Any:
    """The piece as a person would finish it: every [passage] written."""
    value = cast("Any", given)
    if isinstance(value, str):
        return re.sub(r"\[[^\[\]]+\]", "x", value)
    if isinstance(value, list):
        return [_written(x) for x in cast("list[object]", value)]
    if isinstance(value, dict):
        held = cast("dict[str, object]", value)
        return {k: _written(v) for k, v in held.items() if k not in ("id", "origin", "toConfirm") and v is not None}
    return value


def _every(pieces: list[dict[str, Any]]) -> Generator[dict[str, Any]]:
    for piece in pieces:
        yield piece
        for column in cast("list[list[dict[str, Any]]]", piece.get("parts") or []):
            yield from _every(column)


def test_one_read_and_one_edit_fill_the_whole_document(stack: Stack, tenant: str) -> None:
    """V1, V5. The read lists all that is empty and how each is filled; one edit of values, tables, charts and
    sentences leaves only the note, which is the person's to delete."""
    doc = _proposal(stack, tenant)
    seen = stack.call(tenant, "view_document", {"id": doc["id"]}).said
    left = seen["toFill"]
    assert left["count"] == doc["toFill"]["count"] and "more" not in left, left
    assert left["values"]["client"] == "Borrower. The business's legal name" and "amount" in left["values"], left
    tables = {p["table"]: p for p in left["places"] if "table" in p}
    assert "1 [item]: Item, This loan, Your own money, Total cost" in tables["Costs and who pays"]["rows"], tables
    charts = [p for p in left["places"] if "chart" in p]
    assert charts and all("values" in c["needs"] for c in charts), left
    held = {p["id"]: p for p in _every(seen["pieces"])}
    ops: list[dict[str, Any]] = []
    for n, place in enumerate(p for p in left["places"] if "note" not in p):
        piece = _written(held[place["replace"]])
        if "chart" in place:
            piece |= {"categories": ["2025", "2026"], "series": [{**s, "values": [1, n + 2]} for s in piece["series"]]}
        ops.append({"op": "replace", "id": place["replace"], "piece": piece})
    values = dict.fromkeys(left["values"], "x") | VALUES
    stack.edge.sent.clear()
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "values": values, "ops": ops})
    assert said.ok, said.text
    assert len([s for s in stack.edge.sent if s.path == f"{WRITTEN}/{doc['id']}/edits"]) == 1, stack.edge.asked
    stored = stack.stored(tenant, doc["id"])
    assert {name: stored["fields"].get(name) for name in VALUES} == VALUES
    assert (_of(stored, "cover"), stored["page"]) == (_of(doc, "cover"), doc["page"]), "the names stay where they were"
    after = said.said["toFill"]
    assert after["count"] == stored["toFill"]["count"] == 1, after
    assert [set(p) for p in after["places"]] == [{"note", "leave"}], after
    assert "1 still to fill" in after["say"], after


def test_a_name_the_document_does_not_have_is_refused_with_the_names_it_has(stack: Stack, tenant: str) -> None:
    """V2, and a null, which setField would read as taking the fact away."""
    doc = _proposal(stack, tenant)
    for step, values in enumerate(({"borrower": "Alder"}, {"client": None}), 1):
        said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "values": values}, step=step)
        assert not said.ok, said.text
        assert ("client" in said.text) and (step == 2 or "openUntil" in said.text), said.text
    assert stack.stored(tenant, doc["id"])["revision"] == 1


def test_typing_over_a_name_is_refused_with_the_way_to_fill_it(stack: Stack, tenant: str) -> None:
    """V3. One batch as the walk sent it: one refusal names every name and every table, and says what is left.
    A refusal from files-service says what is left too: a reply has few calls."""
    doc = _proposal(stack, tenant)
    cover, table = _of(doc, "cover")["id"], _of(doc, "table")["id"]
    ops = [
        {"op": "replaceText", "id": cover, "find": "{client}", "with": "x"},
        {"op": "replaceText", "id": cover, "find": "[Loan amount]", "with": "x"},
        {"op": "replaceText", "id": table, "find": "[item]", "with": "Ovens"},
    ]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": ops})
    assert not said.ok, said.text
    error = said.said["error"]
    assert "values for client, amount" in error and f"replace the whole table {table}" in error, error
    assert "setCells" not in error and said.said["toFill"]["count"] == doc["toFill"]["count"], said.text
    heading = _of(doc, "heading")["id"]
    ops = [{"op": "replaceText", "id": heading, "find": words, "with": "x"} for words in ("no such", "nor this")]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": ops}, step=2)
    assert not said.ok and said.said["toFill"]["count"] == doc["toFill"]["count"], said.text
    assert "ops[0]" in said.said["error"] and "ops[1]" in said.said["error"], said.text
    assert stack.stored(tenant, doc["id"])["revision"] == 1


def test_a_replace_that_drops_an_unfilled_name_is_refused(stack: Stack, tenant: str) -> None:
    """V4. Filled in the same call the name is still dropped; a fact that had a value may be written over on purpose."""
    doc = _proposal(stack, tenant)
    cover = _of(doc, "cover")["id"]
    plain = {"op": "replace", "id": cover, "piece": {"kind": "cover", "title": "Loan proposal", "subtitle": "Alder"}}
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": [plain]})
    assert not said.ok and "{client}" in said.text and "values" in said.text, said.text
    names = dict.fromkeys(("amount", "term", "rate", "officer", "lender", "offerDate", "openUntil"), "x")
    both = {"id": doc["id"], "baseRevision": 1, "values": {**names, "client": "Alder"}, "ops": [plain]}
    said = stack.call(tenant, "edit_document", both, step=2)
    assert said.ok and "{client}" in said.said["notSaved"][0], said.text
    assert "do not send it again" in said.said["notSaved"][0], said.text
    stored = stack.stored(tenant, doc["id"])
    assert stored["fields"]["client"] == "Alder" and _of(stored, "cover") == _of(doc, "cover"), stored["fields"]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 2, "ops": [plain]}, step=4)
    assert said.ok, said.text


def test_the_document_is_read_with_how_to_fill_it(stack: Stack, tenant: str) -> None:
    """V5. Every empty fact with its label, type and hint, however long the document; the tool says `values` first."""
    doc = _proposal(stack, tenant)
    said = stack.call(tenant, "view_document", {"id": doc["id"]}).said
    assert "values" in said["fill"], said
    missing = {name for name, known in doc["fieldInfo"].items() if known["missing"]}
    assert missing == {name for name, fact in said["facts"].items() if fact.get("missing")}
    client = said["facts"]["client"]
    assert (client["label"], client["type"], client["hint"]) == ("Borrower", "text", "The business's legal name")
    edit = stack.tools(tenant)["edit_document"]
    assert "values" in edit["description"].split(".")[0], edit["description"]
    assert "values" in edit["inputSchema"]["properties"]


def _named(doc: dict[str, Any], kind: str, title: str) -> dict[str, Any]:
    return next(p for p in _every(doc["pieces"]) if p["kind"] == kind and p.get("title") == title)


def _rows(table: dict[str, Any], *cells: list[str]) -> dict[str, Any]:
    """A replace of the table with these rows after each row's first cell; rows not given stay as they are."""
    rows = [list(row) for row in table["rows"]]
    for row, given in zip(rows, cells, strict=False):
        row[1:] = given
    kept = {k: v for k, v in table.items() if k not in ("id", "origin", "toConfirm") and v is not None}
    return {"op": "replace", "id": table["id"], "piece": {**kept, "rows": rows}}


def _drawn(chart: dict[str, Any], values: list[float]) -> dict[str, Any]:
    series = [{**s, "values": values} for s in chart["series"]]
    piece = {k: chart[k] for k in ("kind", "type", "title")} | {"categories": ["a", "b"], "series": series}
    return {"op": "replace", "id": chart["id"], "piece": piece}


def test_figures_nobody_gave_are_refused_row_by_row_and_chart_by_chart(stack: Stack, tenant: str) -> None:
    """V6. Zeros and stand-ins in place of unfilled numbers, as the first real run wrote them: one refusal names them
    all."""
    doc = _proposal(stack, tenant)
    history = _named(doc, "table", "Three years of results")
    ops = [
        _rows(history, ["0", "0", "0"], ["TBD", "-", "n/a"], ["0.00", "[amount]", "[amount]"]),
        _rows(_named(doc, "table", "Payments by year"), ["$0", "$0", "$0", "$0"]),
        _drawn(_named(doc, "chart", "Sales by year"), [0, 0]),
        _drawn(_named(doc, "chart", "What is left to repay"), [0, 0]),
    ]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": ops})
    assert not said.ok, said.text
    error = said.said["error"]
    for name in ("Three years of results", "Sales, Costs, Money left", "Payments by year", "Sales by year", "repay"):
        assert name in error, error
    assert "as they were" in error and stack.stored(tenant, doc["id"])["revision"] == 1, error
    assert "only what the person said" in said.said["toFill"]["say"], said.text


def test_a_table_given_in_part_and_a_true_zero_are_saved(stack: Stack, tenant: str) -> None:
    """V7. A zero beside real amounts is a figure; unknown cells keep their place. A person may still type zeros."""
    doc = _proposal(stack, tenant)
    costs = _named(doc, "table", "Costs and who pays")
    history = _named(doc, "table", "Three years of results")
    ops = [
        _rows(costs, ["$310,000", "$0", "$310,000"], ["$0", "$60,000", "$60,000"]),
        _rows(history, ["$900,000", "[amount]", "[amount]"]),
        _drawn(_named(doc, "chart", "Sales by year"), [0, 4]),
    ]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": ops})
    assert said.ok, said.text
    assert "Three years of results" in [p.get("table") for p in said.said["toFill"]["places"]], said.text
    zeros = _rows(history, ["0", "0", "0"], ["0", "0", "0"], ["0", "0", "0"])
    typed = stack.files(
        tenant, "POST", f"{WRITTEN}/{doc['id']}/edits", json={"baseRevision": 2, "sittingId": "sit_1", "ops": [zeros]}
    )
    assert typed["revision"] == 3, typed


def test_only_the_person_removes_the_note(stack: Stack, tenant: str) -> None:
    """V8. The first real run reworded the warning, so nothing told the person to delete it."""
    doc = _proposal(stack, tenant)
    note = next(p for p in doc["pieces"] if "starting point" in str(p.get("text")))
    reworded = {"kind": "text", "text": "Please read the full document carefully."}
    ops = [
        {"op": "replace", "id": note["id"], "piece": reworded},
        {"op": "replaceText", "id": note["id"], "find": "Then delete this note.", "with": ""},
    ]
    for step, op in enumerate(ops, 1):
        said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": [op]}, step=step)
        assert not said.ok and "note" in said.said["error"], said.text
    gone = {"id": doc["id"], "baseRevision": 1, "ops": [{"op": "delete", "id": note["id"]}]}
    said = stack.call(tenant, "edit_document", gone, step=3)
    assert not said.ok and "Delete note" in said.said["error"], said.text
    description = stack.tools(tenant)["edit_document"]["description"]
    assert "only what the person said" in description, description


def _set(table: dict[str, Any], rows: list[list[str]]) -> dict[str, Any]:
    op = _rows(table)
    op["piece"]["rows"] = rows
    return op


def test_padding_is_left_out_and_the_rest_is_saved(stack: Stack, tenant: str) -> None:
    """V9. The second real run: blank tables and a chart with no figures had the whole edit refused."""
    doc = _proposal(stack, tenant)
    costs = _named(doc, "table", "Costs and who pays")
    history = _named(doc, "table", "Three years of results")
    payments = _named(doc, "table", "Payments by year")
    spent = [["Fit-out", "$310,000", "0", "$310,000"], ["Ovens", "$170,000", "", "$170,000"]]
    spent += [["Stock", "0", "$60,000", "$60,000"], ["Total", "$480,000", "$60,000", "$540,000"]]
    years = [[year, "", "", "", ""] for year in ("Year 1", "Year 2", "Year 3", "Total")]
    undrawn = _drawn(_named(doc, "chart", "What is left to repay"), [])
    undrawn["piece"]["categories"] = []
    ops = [
        _set(costs, spent),
        _rows(history, ["", "", ""], ["", "", ""], ["", "", ""]),
        _set(payments, years),
        _drawn(_named(doc, "chart", "Sales by year"), [4, 5]),
        undrawn,
    ]
    edit = {"id": doc["id"], "baseRevision": 1, "values": VALUES, "ops": ops}
    said = stack.call(tenant, "edit_document", edit)
    assert said.ok, said.text
    left = ["Three years of results", "Payments by year", "What is left to repay"]
    assert said.said["leftAsWas"] == left, said.text
    assert all(name in said.said["toFill"]["say"] for name in left), said.text
    stored = stack.stored(tenant, doc["id"])
    assert stored["fields"]["client"] == VALUES["client"]
    assert _named(stored, "table", "Costs and who pays")["rows"] == spent
    for was in (history, payments):
        assert _named(stored, "table", was["title"])["rows"] == was["rows"]
    assert _named(stored, "chart", "What is left to repay")["categories"] == []
    assert _named(stored, "chart", "Sales by year")["series"][0]["values"] == [4, 5]


def test_an_empty_row_goes_back_and_an_added_one_is_not_added(stack: Stack, tenant: str) -> None:
    """V10. Row by row: rows matched one to one go back as they were; in a table of another length they are left
    out."""
    doc = _proposal(stack, tenant)
    costs = _named(doc, "table", "Costs and who pays")
    history = _named(doc, "table", "Three years of results")
    real = [["Fit-out", "$310,000", "0", "$310,000"], ["Ovens", "$170,000", "", "$170,000"]]
    total = ["Total", "$480,000", "$0", "$480,000"]
    ops = [
        _set(costs, [*real, ["Stock", "0", "-", "TBD"], ["", "", "", ""], total]),
        _rows(history, ["$900,000", "$1,000,000", "$1,100,000"], ["0", "0", "0"]),
    ]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": ops})
    assert said.ok, said.text
    assert said.said["leftAsWas"] == ["Costs and who pays", "Three years of results"], said.text
    stored = stack.stored(tenant, doc["id"])
    assert _named(stored, "table", "Costs and who pays")["rows"] == [*real, total]
    rows = _named(stored, "table", "Three years of results")["rows"]
    assert rows[0][1] == "$900,000" and rows[1:] == history["rows"][1:], rows


def test_the_note_is_left_for_the_person_and_each_value_says_its_hint(stack: Stack, tenant: str) -> None:
    """V11. A rewording of the note costs nothing else; with nothing else to save the call is refused. The hint
    says in what words a value is wanted."""
    doc = _proposal(stack, tenant)
    seen = stack.call(tenant, "view_document", {"id": doc["id"]}).said
    assert seen["toFill"]["values"]["project"] == (
        'What the loan pays for, for example: "a second shop", not "open a second shop"'
    ), seen["toFill"]
    note = next(p for p in doc["pieces"] if "starting point" in str(p.get("text")))
    reworded = {"op": "replace", "id": note["id"], "piece": {"kind": "text", "text": "Read it carefully."}}
    edit = {"id": doc["id"], "baseRevision": 1, "values": VALUES, "ops": [reworded]}
    said = stack.call(tenant, "edit_document", edit)
    assert said.ok and any("note" in name for name in said.said["leftAsWas"]), said.text
    stored = stack.stored(tenant, doc["id"])
    assert stored["fields"]["client"] == VALUES["client"]
    assert next(p for p in stored["pieces"] if p["id"] == note["id"])["text"] == note["text"]
    nothing = [reworded, _rows(_named(doc, "table", "Three years of results"), ["0", "0", "0"])]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 2, "ops": nothing}, step=2)
    assert not said.ok and "Nothing was saved" in said.said["error"], said.text
    assert stack.stored(tenant, doc["id"])["revision"] == 2


def test_a_series_that_is_mostly_zeros_is_left_and_so_are_a_rows_zeros(stack: Stack, tenant: str) -> None:
    """V12. The third real run drew the loan falling to 0 in its second year: one real figure and six zeros."""
    doc = _proposal(stack, tenant)
    balance = _named(doc, "chart", "What is left to repay")
    history = _named(doc, "table", "Three years of results")
    costs = _named(doc, "table", "Costs and who pays")
    sales = _named(doc, "chart", "Sales by year")

    def chart(of: dict[str, Any], values: list[float]) -> dict[str, Any]:
        op = _drawn(of, values)
        op["piece"]["categories"] = [f"Year {n}" for n in range(1, len(values) + 1)]
        return op

    ops = [
        chart(balance, [480000, 0, 0, 0, 0, 0, 0]),
        chart(sales, [4, 0]),
        _rows(history, ["$900,000", "0", "-"]),
        _rows(costs, ["$0", "$60,000", "$60,000"]),
    ]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": ops})
    assert said.ok, said.text
    left = ["What is left to repay (two or more zeros are typed in the chart itself)", "Three years of results"]
    assert said.said["leftAsWas"] == left, said.text
    stored = stack.stored(tenant, doc["id"])
    assert _named(stored, "chart", "What is left to repay")["categories"] == []
    assert _named(stored, "chart", "Sales by year")["series"][0]["values"] == [4, 0]
    assert _named(stored, "table", "Three years of results")["rows"][0] == ["Sales", "$900,000", "[amount]", "[amount]"]
    assert _named(stored, "table", "Costs and who pays")["rows"][0][1:] == ["$0", "$60,000", "$60,000"]
    again = {"id": doc["id"], "baseRevision": 2, "ops": [chart(sales, [0, 0, 5])]}
    said = stack.call(tenant, "edit_document", again, step=2)
    assert said.ok and "leftAsWas" not in said.said, said.text
    assert "every point" in stack.call(tenant, "view_document", {"id": doc["id"]}, step=3).said["fill"]


def test_figures_copied_into_two_charts_and_a_line_of_one_point_are_left(stack: Stack, tenant: str) -> None:
    """V13. A real run with no sales given drew the costs as the sales and as the money left, and one balance as a line.
    Nothing then asked for the true figures."""
    doc = _proposal(stack, tenant)
    names = ["Sales by year", "Money left by year", "What is left to repay"]
    sales, money, balance = (_named(doc, "chart", name) for name in names)
    ops = [_drawn(sales, [310000, 170000]), _drawn(money, [310000, 170000]), _drawn(balance, [480000])]
    ops[2]["piece"]["categories"] = ["Apr 1, 2027"]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "values": VALUES, "ops": ops})
    assert said.ok, said.text
    same = "(the same figures were sent for another chart)"
    left = [f"{names[0]} {same}", f"{names[1]} {same}", f"{names[2]} (a line needs two points or more)"]
    assert said.said["leftAsWas"] == left, said.text
    stored = stack.stored(tenant, doc["id"])
    assert [_named(stored, "chart", name)["categories"] for name in names] == [[], [], []]
    true = [_drawn(sales, [1182000, 1314000]), _drawn(money, [118400, 131900])]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 2, "ops": true}, step=2)
    assert said.ok and "leftAsWas" not in said.said, said.text


def _year(n: int, interest: str, paid: str, balance: str) -> list[str]:
    return [f"Year {n}", "$87,639", interest, paid, balance]


YEARS = [
    _year(1, "$33,008", "$54,631", "$425,369"),
    _year(2, "$28,913", "$58,726", "$366,643"),
    _year(3, "$24,511", "$63,128", "$303,514"),
    _year(4, "$19,779", "$67,860", "$235,654"),
    _year(5, "$14,692", "$72,947", "$162,707"),
    _year(6, "$9,225", "$78,414", "$84,293"),
    _year(7, "$3,346", "$84,293", "$0"),
]
REPAID = ["Total", "$613,476", "$133,476", "$480,000", "$0"]


def test_a_total_its_rows_do_not_add_up_to_is_told(stack: Stack, tenant: str) -> None:
    """V13. Seven years were given and three saved, the template's example rows taken for its shape."""
    doc = _proposal(stack, tenant)
    seen = stack.call(tenant, "view_document", {"id": doc["id"]}).said
    tables = {p["table"]: p for p in seen["toFill"]["places"] if "table" in p}
    assert "examples" in tables["Payments by year"]["examples"] and "examples" in seen["fill"], tables
    assert "examples" not in tables["Three years of results"], tables
    payments = _named(doc, "table", "Payments by year")
    ops = [_set(payments, [*YEARS[:3], REPAID])]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": ops})
    assert said.ok, said.text
    told = {t["column"]: t for t in said.said["check"]["totals"]}
    assert told["Payments"] == {
        "table": "Payments by year",
        "column": "Payments",
        "rowsAddUpTo": "262,917",
        "total": "$613,476",
    }, said.text
    assert "missing rows" in said.said["check"]["say"], said.text
    results = [["$1,182,000", "$1,314,000", "$1,468,000"], ["$1,063,600", "$1,182,100", "$1,318,400"]]
    costs = [["Fit-out", "$310,000", "$0", "$310,000"], ["Ovens", "$170,000", "$0", "$170,000"]]
    costs += [["Stock", "$0", "$60,000", "$60,000"], ["Total", "$480,000", "$60,000", "$540,000"]]
    ops = [
        _set(payments, [*YEARS, REPAID]),
        _rows(_named(doc, "table", "Three years of results"), *results, ["$118,400", "$131,900", "$149,600"]),
        _set(_named(doc, "table", "Costs and who pays"), costs),
    ]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 2, "ops": ops}, step=2)
    assert said.ok and "check" not in said.said, said.text


def test_a_piece_files_refuses_is_left_out_and_the_rest_is_saved(stack: Stack, tenant: str) -> None:
    """V14. One chart with 8 values for 7 years refused the whole call, and each try after it sent less."""
    doc = _proposal(stack, tenant)
    chart = _drawn(_named(doc, "chart", "What is left to repay"), [8, 7, 6, 5, 4, 3, 2, 1])
    chart["piece"]["categories"] = [f"Year {n}" for n in range(1, 8)]
    alone = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": [chart]})
    assert not alone.ok and "8 values" in alone.said["error"] and "every op" not in alone.text, alone.text
    costs = _named(doc, "table", "Costs and who pays")
    rows = [["Fit-out", "$310,000", "$0", "$310,000"], *costs["rows"][1:]]
    # A delete of the note is left out before anything is sent, so it does not tie the other ops together.
    note = next(p for p in doc["pieces"] if "starting point" in str(p.get("text")))
    ops = [{"op": "delete", "id": note["id"]}, chart, _set(costs, rows)]
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": ops}, step=2)
    assert said.ok, said.text
    (left,) = said.said["notSaved"]
    assert left.startswith("What is left to repay:") and "one category for each value" in left, left
    assert _named(stack.stored(tenant, doc["id"]), "table", "Costs and who pays")["rows"][0] == rows[0]


def test_a_source_that_cannot_be_kept_does_not_lose_the_figures(stack: Stack, tenant: str) -> None:
    """V16. A real run sent back the source as the document showed it, with its pieces, and every figure was refused."""
    doc = _proposal(stack, tenant)
    history = _named(doc, "table", "Three years of results")

    def edit(step: int, sales: str, source: dict[str, Any]) -> Any:
        ops = [_rows(history, [sales, "$1,314,000", "$1,468,000"])]
        sent = {"id": doc["id"], "baseRevision": step, "ops": ops, "sources": [source]}
        return stack.call(tenant, "edit_document", sent, step=step)

    assert edit(1, "$1,000", {"id": "s1", "kind": "app", "label": "The message"}).ok
    (shown,) = stack.call(tenant, "view_document", {"id": doc["id"]}, step=9).said["sources"]
    assert shown["pieces"], shown
    said = edit(2, "$2,000", shown)
    assert said.ok and "notSaved" not in said.said, said.text
    said = edit(3, "$3,000", {"id": "s2", "kind": "person"})
    assert said.ok and said.said["notSaved"][0].startswith("the sources: "), said.text
    stored = stack.stored(tenant, doc["id"])
    assert _named(stored, "table", "Three years of results")["rows"][0][1] == "$3,000"
    assert [s["id"] for s in stored["sources"]] == ["s1"]


def test_rows_already_named_are_still_told_to_be_examples(stack: Stack, tenant: str) -> None:
    """V15. By the second message the example rows had been named Year 1 to 3, and read as the table's shape."""
    doc = _proposal(stack, tenant)
    payments = _named(doc, "table", "Payments by year")
    rows = [list(row) for row in payments["rows"]]
    for n, row in enumerate(rows[:3], 1):
        row[0] = f"Year {n}"
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": [_set(payments, rows)]})
    assert said.ok, said.text
    seen = stack.call(tenant, "view_document", {"id": doc["id"]}, step=2).said
    tables = {p["table"]: p for p in seen["toFill"]["places"] if "table" in p}
    assert "examples" in tables["Payments by year"].get("examples", ""), tables["Payments by year"]
    assert "examples" not in tables["Three years of results"], tables


def test_a_save_that_leaves_places_asks_for_one_more_look_once(stack: Stack, tenant: str) -> None:
    """V16. The fourth real run left out a table whose every figure was in the message, and called it missing."""
    doc = _proposal(stack, tenant)
    costs = _named(doc, "table", "Costs and who pays")
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "values": VALUES})
    say = said.said["toFill"]["say"]
    assert "look again at the person's message" in say and "one more edit now" in say, say
    assert "plain sums" in say and say.index("one more edit now") < say.index("missing"), say
    rows = [["Fit-out", "$310,000", "$0", "$310,000"], *costs["rows"][1:]]
    again = {"id": doc["id"], "baseRevision": 2, "ops": [_set(costs, rows)]}
    say = stack.call(tenant, "edit_document", again, step=2).said["toFill"]["say"]
    assert "do not go round again" in say and "look again at the person's message" not in say, say


def test_a_delete_of_the_note_is_left_out_and_the_rest_is_saved(stack: Stack, tenant: str) -> None:
    """V17. The fourth real run deleted the note unasked, beside the tables, and did not say so. A move too."""
    doc = _proposal(stack, tenant)
    note = next(p for p in doc["pieces"] if "starting point" in str(p.get("text")))
    ops = [{"op": "delete", "id": note["id"]}, {"op": "move", "id": note["id"], "after": doc["pieces"][-1]["id"]}]
    edit = {"id": doc["id"], "baseRevision": 1, "values": VALUES, "ops": ops}
    said = stack.call(tenant, "edit_document", edit)
    assert said.ok and any("Delete note" in name for name in said.said["leftAsWas"]), said.text
    stored = stack.stored(tenant, doc["id"])
    assert stored["fields"]["client"] == VALUES["client"]
    assert [p["id"] for p in stored["pieces"]] == [p["id"] for p in doc["pieces"]]
    gone = {"baseRevision": 2, "sittingId": "sit_2", "ops": [{"op": "delete", "id": note["id"]}]}
    assert stack.files(tenant, "POST", f"{WRITTEN}/{doc['id']}/edits", json=gone)["revision"] == 3


def test_words_put_in_the_security_row_by_find_are_saved(stack: Stack, tenant: str) -> None:
    """V18. A right sentence for the security place was refused, and the costs table beside it was lost with it."""
    doc = _proposal(stack, tenant)
    facts = [p for p in _every(doc["pieces"]) if p.get("kind") == "facts"]
    security = next(p for p in facts if p["rows"][0][0] == "Security")
    words = "A first charge on the ovens."
    put = {"op": "replaceText", "id": security["id"], "find": security["rows"][0][1], "with": words}
    said = stack.call(tenant, "edit_document", {"id": doc["id"], "baseRevision": 1, "ops": [put]})
    assert said.ok and "notSaved" not in said.said, said.text
    stored = next(p for p in _every(stack.stored(tenant, doc["id"])["pieces"]) if p["id"] == security["id"])
    assert stored["rows"] == [["Security", words]] and not stored.get("toConfirm"), stored


def test_a_call_whose_ops_lean_on_each_other_is_kept_whole(stack: Stack, tenant: str) -> None:
    """V19. An insert may stand on another op, and a stale revision is stale for all of them."""
    doc = _proposal(stack, tenant)
    cover = _of(doc, "cover")
    plain = {"op": "replace", "id": cover["id"], "piece": {"kind": "cover", "title": "Loan proposal"}}
    added = {"op": "insert", "after": cover["id"], "piece": {"kind": "text", "text": "Added."}}
    edit = {"id": doc["id"], "baseRevision": 1, "values": {"client": "Alder"}, "ops": [plain, added]}
    said = stack.call(tenant, "edit_document", edit)
    assert not said.ok and "Nothing was saved" in said.said["error"], said.text
    assert stack.stored(tenant, doc["id"])["revision"] == 1
    stale = {"id": doc["id"], "baseRevision": 9, "values": {"client": "Alder"}, "ops": [plain]}
    said = stack.call(tenant, "edit_document", stale, step=2)
    assert not said.ok and said.said["code"] == "stale_piece", said.text
