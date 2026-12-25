"""What a failed tool step tells the case when a name matched several files, by failure mode: the person is told to
name one file by its id and is given no id; and a failure that lists no files gains words it never had."""

from __future__ import annotations

from ops_agent_kernel.ports import ToolOutcome
from ops_agents.graphs.definition import _failure  # pyright: ignore[reportPrivateUsage]

SEVERAL = "Several of the team's files match report.pdf; name one by its id."
MATCHES = [
    {"fileId": "fil_a1", "name": "report.pdf", "type": "application/pdf"},
    {"fileId": "fil_b2", "name": "report.pdf", "type": "application/pdf"},
]


def test_a_name_matching_several_files_names_each_with_its_id() -> None:
    """Two files share the name: the message keeps the tool's sentence and lists each file as `name (fileId)`."""
    failure = _failure(ToolOutcome(False, {"error": SEVERAL, "files": MATCHES}), "read_file")
    message = str(failure["message"])
    assert failure["tool"] == "read_file", failure
    assert message.startswith(SEVERAL), message
    assert "report.pdf (fil_a1)" in message and "report.pdf (fil_b2)" in message, message


def test_a_failure_that_lists_no_files_is_only_the_tools_sentence() -> None:
    """A plain refusal is told as the tool said it, with nothing added."""
    said = "The team has no file named report.pdf."
    assert _failure(ToolOutcome(False, {"error": said}), "read_file") == {
        "tool": "read_file",
        "status": None,
        "code": None,
        "message": said,
    }
    assert _failure(ToolOutcome(False, {"error": said, "files": []}), "read_file")["message"] == said
