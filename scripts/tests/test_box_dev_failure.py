"""A box-dev that fails halfway must not leave the box serving a dev console that never came up."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_box_stack import DOWN, UP, stack


def test_a_dev_mode_that_fails_puts_the_production_lines_back_and_prod_mode_is_a_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BOX_LOCAL_PORT", "5200")
    env_file = tmp_path / "ops-ai" / ".env"
    rc, out, _ = stack(tmp_path, "dev", DOWN, after_up=DOWN, up_rc=1)  # the stack cannot be started, so dev mode fails
    assert rc != 0, out
    lines = env_file.read_text().splitlines()
    assert "OPS_CONSOLE_MODE=prod" in lines and not [x for x in lines if "localhost" in x or "CONSOLE_POLL" in x], lines
    rc, out, _ = stack(tmp_path / "again", "prod", UP)
    assert rc == 0, out
