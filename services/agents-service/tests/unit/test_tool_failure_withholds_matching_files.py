"""What a failed tool step tells the case when a name matched several files, by failure mode: the case, which people
who may not open the team's files read, names those files or their ids; the files are lost to the service's log too;
a file listed without a name or an id is counted or told as "None"; and a failure that lists no files gains words it
never had."""

from __future__ import annotations

import json
import logging
from typing import Any, cast

import pytest

from ops_agent_kernel.ports import ToolOutcome
from ops_agents.graphs.definition import _failure  # pyright: ignore[reportPrivateUsage]

# The person typed report.pdf, so the tool's own sentence says it; the stored names differ from it.
SEVERAL = "Several of the team's files match report.pdf; name one by its id."
MATCHES = [
    {"fileId": "fil_a1", "name": "Report.PDF", "type": "application/pdf"},
    {"fileId": "fil_b2", "name": "report.pdf.bak", "type": "application/pdf"},
]
WITHHELD = "tool_failure_files_withheld"


def _said(count: int) -> str:
    return f"{SEVERAL} {count} files match and are not named here, since people who may not open them can read this."


def _logged(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    """The service's log lines about withheld files; a structured record's message is its fields."""
    messages: list[object] = [r.msg for r in caplog.records]
    fields = [cast(dict[str, Any], m) for m in messages if isinstance(m, dict)]
    return [f for f in fields if f.get("event") == WITHHELD]


def test_a_name_matching_several_files_says_how_many_and_names_none(caplog: pytest.LogCaptureFixture) -> None:
    """Two files match: the message keeps the tool's sentence and says two match, with no stored name and no id
    anywhere in the failure; the service's log holds both files."""
    with caplog.at_level(logging.DEBUG):
        failure = _failure(ToolOutcome(False, {"error": SEVERAL, "files": MATCHES}), "read_file")
    assert failure == {"tool": "read_file", "status": None, "code": None, "message": _said(2)}, failure
    whole = json.dumps(failure)
    for kept_out in ("fil_a1", "fil_b2", "Report.PDF", "report.pdf.bak"):
        assert kept_out not in whole, whole
    lines = _logged(caplog)
    assert len(lines) == 1, caplog.text
    assert lines[0]["tool"] == "read_file", lines[0]
    assert lines[0]["files"] == [
        {"fileId": "fil_a1", "name": "Report.PDF"},
        {"fileId": "fil_b2", "name": "report.pdf.bak"},
    ], lines[0]


def test_a_listed_file_without_a_name_or_an_id_is_not_counted() -> None:
    """Only a file with both a name and an id counts; one missing either is left out, never told as "None"."""
    partial = [*MATCHES, {"fileId": "fil_c3", "name": ""}, {"name": "Report-old.PDF"}, {"fileId": None, "name": None}]
    failure = _failure(ToolOutcome(False, {"error": SEVERAL, "files": partial}), "read_file")
    assert failure["message"] == _said(2), failure
    assert "None" not in json.dumps(failure), failure


@pytest.mark.parametrize("files", [[], None, "Report.PDF", [{"fileId": "fil_c3"}, {"name": "Report.PDF"}, "fil_a1"]])
def test_a_failure_that_lists_no_whole_file_is_only_the_tools_sentence(files: Any) -> None:
    """No file with both a name and an id is listed: the message is the tool's sentence alone."""
    failure = _failure(ToolOutcome(False, {"error": SEVERAL, "files": files}), "read_file")
    assert failure == {"tool": "read_file", "status": None, "code": None, "message": SEVERAL}, failure


def _found(count: int) -> list[dict[str, str]]:
    return [{"fileId": f"fil_{n}", "name": f"report-{n}.pdf", "type": "application/pdf"} for n in range(count)]


NOT_NAMED = "not named here, since people who may not open them can read this."
AT_LEAST_TEN = f"{SEVERAL} At least 10 files match and are {NOT_NAMED}"
AT_LEAST_ONE = f"{SEVERAL} At least 1 file matches and is {NOT_NAMED}"


@pytest.mark.parametrize(
    ("listed", "more", "said"),
    [
        pytest.param(10, {"more": True}, AT_LEAST_TEN, id="stopped-at-its-limit"),
        pytest.param(1, {"more": True}, AT_LEAST_ONE, id="one-readable-file-left"),
        pytest.param(10, {}, _said(10), id="did-not-stop-at-its-limit"),
    ],
)
def test_a_count_from_a_search_that_stopped_at_its_limit_is_told_as_at_least(
    listed: int, more: dict[str, bool], said: str
) -> None:
    """Failure mode: the search stopped at its limit, so more files may match, and the sentence still gives an exact
    count. Failure mode: one readable file is left of a search that stopped at its limit, and the sentence says one
    file matches. Failure mode: a search that did not stop at its limit gains "At least"."""
    failure = _failure(ToolOutcome(False, {"error": SEVERAL, "files": _found(listed), **more}), "read_file")
    assert failure["message"] == said, failure


def test_a_failure_that_lists_no_files_is_only_the_tools_sentence() -> None:
    """A plain refusal is told as the tool said it, with nothing added."""
    said = "The team has no file named report.pdf."
    assert _failure(ToolOutcome(False, {"error": said}), "read_file") == {
        "tool": "read_file",
        "status": None,
        "code": None,
        "message": said,
    }


def test_a_gateway_error_wrapped_twice_still_gives_its_code_status_and_message() -> None:
    """The tool's own error arrives wrapped once more: the failure still says what the bank said, not a blank
    "The call failed."."""
    said = {"code": "insufficient_funds", "status": 422, "side": "upstream", "message": "The balance is 80.00."}
    failure = _failure(ToolOutcome(False, {"error": {"error": said}}), "place_hold")
    assert failure == {
        "tool": "place_hold",
        "status": 422,
        "code": "insufficient_funds",
        "message": "The balance is 80.00.",
    }, failure
