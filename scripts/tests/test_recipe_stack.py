"""What a use case hands an Example folder (docs/usecases/lib/recipe_stack.py): the variables examples/_lib/folder.py
signs in with, and a run of the folder's own tests that a skipped test cannot pass."""

from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "docs" / "usecases" / "lib"))
from recipe_stack import example_tests, recipe_env  # noqa: E402

READY = {"ports": {"platform": 20001, "agents": 20002, "kb": 20003}, "password": "the people's password"}


def test_a_recipe_gets_the_runs_ports_and_a_password_file_only_its_owner_reads(tmp_path: Path) -> None:
    admin_env = tmp_path / "admin.env"
    env = recipe_env(READY, admin_env)
    assert env == {
        "OPS_PLATFORM_PORT": "20001",
        "OPS_AGENTS_PORT": "20002",
        "OPS_KB_PORT": "20003",
        "OPS_BASE_URL": "http://127.0.0.1",
        "OPS_ADMIN_ENV": str(admin_env),
    }
    assert admin_env.read_text() == "OPS_DEMO_PASSWORD=the people's password\n"
    assert stat.S_IMODE(admin_env.stat().st_mode) == 0o600


def test_a_stack_that_names_no_password_stops_the_run(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="no ports or no password"):
        recipe_env({"ports": READY["ports"]}, tmp_path / "admin.env")


PASSING = "def test_it():\n    assert True\n"
SKIPPED = "import pytest\n\npytestmark = pytest.mark.skipif(True, reason='no stack')\n\n" + PASSING


@pytest.mark.parametrize(("body", "passes"), [(PASSING, True), (SKIPPED, False)])
def test_an_example_whose_test_was_skipped_did_not_pass(tmp_path: Path, body: str, passes: bool) -> None:
    (tmp_path / "test_example.py").write_text(body)
    assert (example_tests(tmp_path).returncode == 0) is passes
