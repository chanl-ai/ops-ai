"""scripts/box-stack.sh dev and prod: the console mode of a lane box. Dev serves the console from the dev server with a
polling file watcher at the local address; prod is the box's normal mode. A box left in dev would serve a broken preview
to the next run, so prod must undo everything dev wrote."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_box_stack import UP, stack


def test_dev_mode_writes_the_dev_console_lines_and_prod_mode_takes_every_one_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BOX_LOCAL_PORT", "5200")
    env_file = tmp_path / "ops-ai" / ".env"
    rc, out, _ = stack(tmp_path, "dev", UP)
    assert rc == 0, out
    dev = env_file.read_text().splitlines()
    assert {"OPS_CONSOLE_MODE=dev", "OPS_CONSOLE_POLL=1", "OPS_PUBLIC_ORIGIN=http://localhost:5200"} <= set(dev), dev
    rc, out, _ = stack(tmp_path, "prod", UP)
    assert rc == 0, out
    prod = env_file.read_text().splitlines()
    assert "OPS_CONSOLE_MODE=prod" in prod and not [line for line in prod if "localhost" in line], prod
    assert not [line for line in prod if line.startswith("OPS_CONSOLE_POLL=")], prod
