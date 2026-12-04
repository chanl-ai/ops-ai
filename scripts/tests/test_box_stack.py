"""scripts/box-stack.sh: the one place a box decides whether its `make up` stack is up, and starts it."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "box-stack.sh"

UP = "  platform  8100  ok (200)\n  console  3016  ok (200)\n"
LOOPS_ERROR = UP + "  outbox  -  error (first tick met a migrating database)\n"
DOWN = "  platform  8100  refused\n  console  3016  ok (200)\n"


def stack(tmp_path: Path, mode: str, before: str, after_up: str = UP, up_rc: int = 0) -> tuple[int, str, list[str]]:
    """Runs box-stack.sh the way the box gets it (on stdin) against a make that logs each target it is asked for.
    `health` prints the current rows and exits 1 unless every row is ok; `up` prints a log line, leaves the stack
    with the rows in `after_up` and exits with `up_rc`."""
    bin_dir, calls, state = tmp_path / "bin", tmp_path / "calls", tmp_path / "state"
    for d in (bin_dir, tmp_path / "ops-ai", tmp_path / "box"):
        d.mkdir(parents=True)
    state.write_text(before)
    (tmp_path / "after-up").write_text(after_up)
    (bin_dir / "make").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" | tr " " "\\n" | grep -E "^(health|up)$" >> "{calls}"\n'
        'case " $* " in\n'
        f'  *" health "*) cat "{state}"; grep -qv " ok (" "{state}" && exit 1; exit 0 ;;\n'
        f'  *" up "*) echo "migrate: relation does not exist"; cp "{tmp_path / "after-up"}" "{state}"\n'
        f"    exit {up_rc} ;;\n"
        "esac\n"
    )
    (bin_dir / "make").chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    env["BOX_STACK_SETTLE"] = "0"
    with SCRIPT.open() as script:
        out = subprocess.run(["bash", "-s", mode], stdin=script, env=env, capture_output=True, text=True, check=False)
    made = calls.read_text().split() if calls.exists() else []
    return out.returncode, out.stdout + out.stderr, made


def test_a_stack_that_answers_is_left_running(tmp_path: Path) -> None:
    rc, out, made = stack(tmp_path, "ensure", UP)
    assert rc == 0 and "stack: up" in out and made == ["health"], (out, made)


def test_a_stack_that_is_down_is_started(tmp_path: Path) -> None:
    rc, out, made = stack(tmp_path, "ensure", DOWN)
    assert rc == 0 and made == ["health", "up"], (out, made)
    assert out.index("stack: down, starting it") < out.index("stack: up"), out


def test_background_loops_still_reporting_an_error_do_not_count_against_the_stack(tmp_path: Path) -> None:
    """`make health` exits 1 while a background loop's first tick still reports an error, though every service
    answers. Setup counted that as up; the use-case start counted it as down and restarted a running stack."""
    rc, out, made = stack(tmp_path / "ensure", "ensure", LOOPS_ERROR)
    assert rc == 0 and made == ["health"], (out, made)
    rc, out, made = stack(tmp_path / "start", "start", DOWN, after_up=LOOPS_ERROR, up_rc=2)
    assert rc == 0 and made == ["up", "health"] and "background loops" in out, (out, made)


def test_a_service_that_stays_down_fails_the_start_with_the_end_of_its_log(tmp_path: Path) -> None:
    rc, out, made = stack(tmp_path, "start", DOWN, after_up=DOWN, up_rc=2)
    assert rc == 1 and made == ["up", "health"] and "relation does not exist" in out, (out, made)
