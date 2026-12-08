from typing import get_args

from ops_engine.journal import StepStatus


def test_withdrawn_is_a_declared_step_status() -> None:
    # RunStore.cancel writes "withdrawn" for a step that was waiting on a person; the declared statuses are the
    # list every reader of a step's status (run page, canvas, SDK) is typed against.
    assert "withdrawn" in get_args(StepStatus)
