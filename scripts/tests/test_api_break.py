"""The API break check: what breaks a caller of the last release fails, additions pass, and a break passes only with
its line in the list."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api_break

Doc = dict[str, Any]


def _document() -> Doc:
    def shape(properties: Doc, required: list[str]) -> Doc:
        return {"type": "object", "additionalProperties": False, "properties": properties, "required": required}

    def body(schema: Doc) -> Doc:
        return {"content": {"application/json": {"schema": schema}}}

    def read(name: str, mark: str) -> Doc:
        return {"get": {"operationId": name, "x-ops-public": mark, "responses": {"200": {"description": "ok"}}}}

    text = {"type": "string"}
    take = shape({"name": text, "mode": {**text, "enum": ["x", "y"]}, "note": text}, ["name"])
    give = shape({"id": text, "extra": {"anyOf": [text, {"type": "null"}]}}, ["id"])
    write = {
        "operationId": "things_create",
        "x-ops-public": "sdk",
        "requestBody": {"required": True, **body(take)},
        "responses": {"200": {"description": "ok", **body(give)}, "409": {"description": "no"}},
    }
    return {
        "openapi": "3.1.0",
        "info": {"title": "t", "version": "1"},
        "paths": {"/things": {"post": write}, "/others": read("others", "sdk"), "/inner": read("inner", "internal")},
    }


def _request(doc: Doc) -> Doc:
    return doc["paths"]["/things"]["post"]["requestBody"]["content"]["application/json"]["schema"]


def _answer(doc: Doc) -> Doc:
    return doc["paths"]["/things"]["post"]["responses"]["200"]["content"]["application/json"]["schema"]


def _changed(change: Callable[[Doc], object]) -> list[str]:
    after = _document()
    change(after)
    return api_break.compare("thing-service", _document(), after)[0]


@pytest.mark.parametrize(
    ("change", "names"),
    [
        (lambda d: d["paths"].pop("/others"), "/others"),
        (lambda d: _answer(d)["properties"].pop("extra"), "extra"),
        (lambda d: _request(d)["properties"].pop("note"), "note"),
        (lambda d: _request(d)["properties"]["mode"]["enum"].remove("y"), "mode"),
        (lambda d: _request(d)["required"].append("note"), "note"),
        (lambda d: d["paths"]["/things"]["post"]["responses"].pop("409"), "409"),
    ],
    ids=["route", "answer field", "request field", "allowed value", "now required", "status code"],
)
def test_what_breaks_a_caller_is_found_and_named(change: Callable[[Doc], object], names: str) -> None:
    found = _changed(change)

    assert len(found) == 1 and found[0].startswith("thing-service ") and names in found[0], found


def test_additions_pass() -> None:
    def add(doc: Doc) -> None:
        _request(doc)["properties"]["colour"] = {"type": "string"}
        _answer(doc)["properties"]["seen"] = {"type": "string"}
        _answer(doc)["properties"]["kept"] = {"type": "boolean"}
        _answer(doc)["required"].append("kept")
        doc["paths"]["/more"] = copy.deepcopy(doc["paths"]["/others"])
        doc["paths"]["/more"]["get"]["operationId"] = "more"

    assert _changed(add) == []


def test_a_new_value_passes_and_an_answers_is_named_for_the_release() -> None:
    def add(doc: Doc) -> None:
        _request(doc)["properties"]["mode"]["enum"].append("z")
        _answer(doc)["properties"]["state"] = {"type": "string", "enum": ["on", "off"]}

    before = _document()
    add(before)
    after = copy.deepcopy(before)
    _request(after)["properties"]["mode"]["enum"].append("w")
    _answer(after)["properties"]["state"]["enum"].append("paused")

    breaks, values = api_break.compare("thing-service", before, after)

    assert breaks == [] and len(values) == 1 and "paused" in values[0], (breaks, values)


def test_an_answers_value_taken_away_is_a_break_and_a_property_turned_nullable_is_one_not_many() -> None:
    state = {"type": "string", "enum": ["on", "off"]}
    before = _document()
    _answer(before)["properties"]["state"] = state
    fewer, nullable = copy.deepcopy(before), copy.deepcopy(before)
    _answer(fewer)["properties"]["state"] = {"type": "string", "enum": ["on"]}
    _answer(nullable)["properties"]["state"] = {"anyOf": [state, {"type": "null"}]}

    assert [("off" in b) for b in api_break.compare("thing-service", before, fewer)[0]] == [True]
    found = api_break.compare("thing-service", before, nullable)[0]
    assert len(found) == 1 and "nullable" in found[0], found


def test_a_route_a_customer_could_call_and_is_now_internal_is_a_break() -> None:
    def hide(doc: Doc) -> None:
        doc["paths"]["/others"]["get"]["x-ops-public"] = "internal"

    assert len(_changed(hide)) == 1


def _tree(repo: Path, documents: dict[str, Doc]) -> None:
    for service, document in documents.items():
        (repo / "services" / service).mkdir(parents=True, exist_ok=True)
        (repo / "services" / service / "openapi.json").write_text(json.dumps(document))


def test_the_check_compares_the_tree_with_the_release_and_names_what_broke(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(tmp_path, "init", "-q")
    _tree(tmp_path, {"thing-service": _document(), "gone-service": _document()})
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "release")
    _git(tmp_path, "tag", "v1.0.0")
    assert api_break.main(tmp_path) == 0

    shutil.rmtree(tmp_path / "services/gone-service")
    _tree(tmp_path, {"new-service": _document()})
    capsys.readouterr()

    assert api_break.main(tmp_path) == 1
    said = capsys.readouterr().out
    assert "new-service is new since v1.0.0" in said
    assert "new break, not in the list: gone-service GET /others" in said, said


def test_a_route_no_customer_calls_is_not_compared() -> None:
    assert _changed(lambda d: d["paths"].pop("/inner")) == []


def test_a_break_passes_only_with_its_line_naming_the_release_and_a_reason() -> None:
    found = _changed(lambda d: d["paths"].pop("/others"))

    assert api_break.problems(found, "", "v1.3.0") == [
        f"new break, not in the list: {found[0]}. Bring the old shape back, or add the line "
        f"`{found[0]} | v1.3.0 | <reason>` to config/api-breaks.txt"
    ]
    assert api_break.problems(found, f"{found[0]} | v1.3.0 | the route had no callers", "v1.3.0") == []
    table = (
        ("v1.4.0", "which is newer than the compared v1.3.0: {what}. Fetch the release tags: `git fetch --tags`"),
        (
            "next",
            "which excuses nothing against v1.3.0: {what}. If the break is still meant, change the release on "
            "its line to v1.3.0",
        ),
    )
    for later, says in table:
        said = api_break.problems(found, f"{found[0]} | {later} | the route had no callers", "v1.3.0")
        assert said == [f"listed against {later}, " + says.format(what=found[0])]
    # The old release holds no sign of the newer line's break, and the line is still a good one.
    said = api_break.problems([], f"{found[0]} | v1.4.0 | the route had no callers", "v1.3.0")
    assert said == [
        f"listed against v1.4.0, which is newer than the compared v1.3.0: {found[0]}. Fetch the release "
        "tags: `git fetch --tags`"
    ]
    for line in (found[0], f"{found[0]} | v1.3.0 |", f"{found[0]} |  | gone"):
        assert any("release and a reason" in p for p in api_break.problems(found, line, "v1.3.0")), line


def test_a_listed_break_that_is_gone_has_to_leave_the_list() -> None:
    line = "thing-service GET /old api-path-removed | v1.3.0 | gone"

    assert api_break.problems([], line, "v1.3.0") == [
        "no longer a break, delete the line: thing-service GET /old api-path-removed"
    ]


def _git(repo: Path, *args: str) -> None:
    quiet = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false")
    subprocess.run(["git", "-C", str(repo), *quiet, *args], check=True, capture_output=True)


def test_the_newest_final_release_is_compared_with_and_none_at_all_fails(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "one")
    # A dated tag sorts above every version and a release candidate is nobody's contract.
    for tag in ("v2026-11-11.3", "v2.0.0-rc.2"):
        _git(tmp_path, "tag", tag)

    with pytest.raises(SystemExit) as none:
        api_break.release_tag(tmp_path)
    # A fork may not have the tags at all, so the line names where they are.
    assert "git fetch" in str(none.value) and "https://github.com/chanl-ai/ops-ai.git" in str(none.value)

    for tag in ("v1.3.0", "v1.10.0", "v1.9.2"):
        _git(tmp_path, "tag", tag)
    assert api_break.release_tag(tmp_path) == "v1.10.0"


def test_a_shape_an_answer_may_no_longer_be_is_a_break() -> None:
    def shape(name: str) -> Doc:
        return {"type": "object", "properties": {name: {"type": "string"}}, "required": [name]}

    for word in ("oneOf", "anyOf"):
        before, after = _document(), _document()
        _answer(before)["properties"]["extra"] = {word: [shape("a"), shape("b")]}
        _answer(after)["properties"]["extra"] = {word: [shape("a")]}

        assert api_break.compare("thing-service", before, after)[0], word


@pytest.mark.parametrize(
    "kind",
    [{"type": "string", "enum": ["x", "y"]}, {"type": "object", "properties": {"k": {"type": "string"}}}],
    ids=["a named list of values", "a named object"],
)
def test_a_named_shape_that_may_now_be_null_loses_nothing(kind: Doc) -> None:
    before, after = _document(), _document()
    for doc, value in ((before, {"$ref": "#/components/schemas/Kind"}), (after, None)):
        doc["components"] = {"schemas": {"Kind": kind}}
        sent = value or {"anyOf": [{"$ref": "#/components/schemas/Kind"}, {"type": "null"}]}
        _request(doc)["properties"]["kind"] = sent
        _answer(doc)["properties"]["kind"] = sent

    breaks = api_break.compare("thing-service", before, after)[0]

    # A request takes more than before; an answer that may now be null is the one break.
    assert len(breaks) == 1 and "nullable" in breaks[0], breaks


def test_an_older_line_excuses_through_the_hotfixes_of_its_release_and_no_further() -> None:
    """A hotfix tag holds none of the newer changes, so the run after it must not turn red with nothing changed. A
    later release does hold them: what goes away again after it breaks that release's callers."""
    what = "thing-service GET /old api-path-removed"
    line = f"{what} | v1.3.0 | gone"

    assert api_break.problems([what], line, "v1.3.1") == []
    for later in ("v1.4.0", "v2.0.0"):
        assert api_break.problems([what], line, later), later
    # A line nothing needs any more is named and does not fail.
    assert api_break.problems([], line, "v2.0.0") == []
    assert api_break.spent(line, "v2.0.0") == [what]
    assert api_break.problems([], line, "v1.3.0") != []


def test_a_branch_of_an_older_line_is_compared_with_that_lines_release(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A 1.3 hotfix after 2.0.0 is out: everything new in 2.0 would read as removed."""
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "one")
    for tag in ("v1.3.0", "v1.3.1", "v2.0.0", "v2.0.1"):
        _git(tmp_path, "tag", tag)
    version = tmp_path / "deploy/release/version"
    version.parent.mkdir(parents=True)

    skipped = "api-breaks: v2.0.1 is newer than this branch's line and is not compared\n"
    table = (("1.3.2", "v1.3.1", skipped), ("2.0.0", "v2.0.1", ""), ("2.1.0", "v2.0.1", ""), ("1.2.0", None, ""))
    for says, compared, said in table:
        version.write_text(f"{says}\n")
        if compared:
            assert (api_break.release_tag(tmp_path), capsys.readouterr().out) == (compared, said), says
        else:
            with pytest.raises(SystemExit) as none:
                api_break.release_tag(tmp_path)
            assert "1.2" in str(none.value)


def _taking(value: Doc | None, *, required: bool = False) -> Doc:
    """The document with a query parameter `page` of that shape, or none."""
    doc = _document()
    if value is not None:
        parameter = {"name": "page", "in": "query", "required": required, "schema": value}
        doc["paths"]["/things"]["post"]["parameters"] = [parameter]
    return doc


def _field(side: Callable[[Doc], Doc], value: Doc) -> Doc:
    doc = _document()
    side(doc)["properties"]["note"] = value
    return doc


_TEXT: Doc = {"type": "string"}
_NUMBER: Doc = {"type": "integer"}
_OR_NULL: Doc = {"anyOf": [_TEXT, {"type": "null"}]}


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (_field(_answer, _TEXT), _field(_answer, _NUMBER)),
        (_field(_request, _TEXT), _field(_request, _NUMBER)),
        (_field(_request, _OR_NULL), _field(_request, _TEXT)),
        (_taking(_TEXT), _taking(None)),
        (_taking(_TEXT), _taking(_TEXT, required=True)),
        (_taking(None), _taking(_TEXT, required=True)),
        (_taking(_TEXT), _taking(_NUMBER)),
    ],
    ids=[
        "answer field changes type",
        "request field changes type",
        "request stops taking null",
        "parameter goes away",
        "parameter becomes required",
        "new required parameter",
        "parameter changes type",
    ],
)
def test_a_changed_shape_breaks(before: Doc, after: Doc) -> None:
    assert api_break.compare("thing-service", before, after)[0]


@pytest.mark.parametrize(
    ("empty", "says"),
    [
        ("", "Expecting value"),
        ("{}", "GET /others"),
        ('{"openapi": "3.1.0", "info": {"title": "t", "version": "1"}, "paths": {}}', "GET /others"),
    ],
)
def test_a_document_that_is_empty_does_not_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], empty: str, says: str
) -> None:
    _git(tmp_path, "init", "-q")
    _tree(tmp_path, {"thing-service": _document()})
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "release")
    _git(tmp_path, "tag", "v1.0.0")
    # Without this a run that cannot compare at all would count as the failure.
    assert api_break.main(tmp_path) == 0
    (tmp_path / "services/thing-service/openapi.json").write_text(empty)
    capsys.readouterr()

    try:
        code = api_break.main(tmp_path)
        said = capsys.readouterr().out
    except (SystemExit, ValueError) as stopped:
        code, said = 1, str(stopped)
    assert code != 0 and says in said, said


def test_a_program_that_cannot_run_names_the_installer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPS_TOOLS_DIR", str(tmp_path))
    where = subprocess.run(["bash", str(api_break.INSTALL), "--where"], capture_output=True, text=True, check=True)
    program = Path(where.stdout.strip())
    program.parent.mkdir(parents=True)
    program.write_bytes(b"\0 not a program")
    program.chmod(0o755)

    with pytest.raises(SystemExit) as stopped:
        api_break.compare("thing-service", _document(), _document())
    assert "bash scripts/install-oasdiff.sh" in str(stopped.value)
