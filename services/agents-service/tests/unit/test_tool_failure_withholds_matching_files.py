"""What a failed tool step tells the case when a name matched several files, by failure mode: the case, which people
who may not open the team's files read, names those files or their ids, counts them, or repeats the name as it was
typed; the files are lost to the service's log too; a failure that lists no files loses the tool's sentence; and
another tool's failure that lists files loses its own sentence to the file tools' fixed one."""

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
ASK_BY_ID = "Several files match this name. Ask for the file by its id."
WITHHELD = "tool_failure_files_withheld"
# The two built-in tools that read a team's file by name; only their failures list files a name matched.
FILE_TOOLS = ("read_file", "read_document")


def _logged(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    """The service's log lines about withheld files; a structured record's message is its fields."""
    messages: list[object] = [r.msg for r in caplog.records]
    fields = [cast(dict[str, Any], m) for m in messages if isinstance(m, dict)]
    return [f for f in fields if f.get("event") == WITHHELD]


@pytest.mark.parametrize(
    "output",
    [
        pytest.param({"files": MATCHES}, id="two-files"),
        pytest.param({"files": MATCHES, "more": True}, id="more-may-match"),
        pytest.param({"files": MATCHES[:1]}, id="one-file"),
        pytest.param({"files": MATCHES[:1], "more": True}, id="one-file-more-may-match"),
    ],
)
@pytest.mark.parametrize("tool", FILE_TOOLS)
def test_a_name_matching_several_files_is_told_in_one_fixed_sentence(tool: str, output: dict[str, Any]) -> None:
    """Failure mode: the message gives a count of the files, says "At least", or differs by how many are listed or
    by whether more may match, so it tells of files held back. Failure mode: it names a file, gives an id, or
    repeats the tool's sentence with the name as typed. Failure mode: only one of the two file tools is covered."""
    failure = _failure(ToolOutcome(False, {"error": SEVERAL, **output}), tool)
    assert failure == {"tool": tool, "status": None, "code": None, "message": ASK_BY_ID}, failure
    whole = json.dumps(failure)
    for kept_out in ("fil_a1", "fil_b2", "Report.PDF", "report.pdf", "At least", "1", "2"):
        assert kept_out not in whole, whole


def test_the_files_a_name_matched_are_written_to_the_services_log(caplog: pytest.LogCaptureFixture) -> None:
    """Failure mode: the names and ids kept out of the case are written nowhere, so nobody can tell which files the
    name matched."""
    with caplog.at_level(logging.DEBUG):
        _failure(ToolOutcome(False, {"error": SEVERAL, "files": MATCHES}), "read_file")
    lines = _logged(caplog)
    assert len(lines) == 1, caplog.text
    assert lines[0]["tool"] == "read_file", lines[0]
    assert lines[0]["files"] == [
        {"fileId": "fil_a1", "name": "Report.PDF"},
        {"fileId": "fil_b2", "name": "report.pdf.bak"},
    ], lines[0]


@pytest.mark.parametrize(
    "output",
    [
        pytest.param({"error": "The team has no file named report.pdf."}, id="no-files-key"),
        pytest.param({"error": "The team has no file named report.pdf.", "files": []}, id="empty-list"),
    ],
)
def test_a_failure_that_lists_no_files_is_only_the_tools_sentence(
    output: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Failure mode: a failure that lists no files loses the tool's own sentence to the fixed one, or gains words it
    never had, or writes a line about withheld files."""
    with caplog.at_level(logging.DEBUG):
        failure = _failure(ToolOutcome(False, output), "read_file")
    assert failure == {"tool": "read_file", "status": None, "code": None, "message": output["error"]}, failure
    assert _logged(caplog) == [], caplog.text


def test_another_tools_failure_that_lists_files_keeps_its_own_sentence(caplog: pytest.LogCaptureFixture) -> None:
    """Failure mode: a tool that is not a file tool fails with an output that happens to hold a `files` list, and the
    step loses the tool's own sentence to the file tools' fixed one, or a line about withheld files is written."""
    closed = "The archive is closed."
    output = {"error": closed, "files": [{"fileId": "f_1", "name": "a.txt"}, {"fileId": "f_2", "name": "b.txt"}]}
    with caplog.at_level(logging.DEBUG):
        failure = _failure(ToolOutcome(False, output), "search_archive")
    assert failure == {"tool": "search_archive", "status": None, "code": None, "message": closed}, failure
    assert _logged(caplog) == [], caplog.text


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
