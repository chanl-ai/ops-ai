"""What a failed step's reason reads as on the run: a step whose output carries a reason object (an unreadable file's
code and fixed words) says the words, not the object's Python text."""

from __future__ import annotations

from ops_engine.worker import step_failure_words


def test_a_reason_with_a_message_is_said_by_its_message() -> None:
    out = {"reason": {"code": "ocr_unavailable", "message": "A page needs text recognition and it is not available."}}
    assert step_failure_words(out, None, "error") == "A page needs text recognition and it is not available"
