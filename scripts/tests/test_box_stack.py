"""scripts/box-stack.sh: the one place a box decides whether its `make up` stack is up, and starts it."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "box-stack.sh"

# Only the fakes in the test's bin dir and the system tools: a psql, make or pg_isready installed on the machine
# that runs the tests must never answer for the box's.
SYSTEM_PATH = "/usr/bin:/bin"

SERVICES = "  platform  8100  ok (200)\n  console  3016  ok (200)\n"
UP = SERVICES + "  worker   -      -   running   pid 41\n"
LOOPS_ERROR = UP + "  agents   outbox_relay       error          4 s ago (first tick met a migrating database)\n"
DOWN = "  platform  8100  refused\n  console  3016  ok (200)\n  worker   -      -   running   pid 41\n"
WORKER_DOWN = SERVICES + "  worker   -      -   DOWN   -\n"


def stack(
    tmp_path: Path, mode: str, before: str, after_up: str = UP, up_rc: int = 0, *, side: str | None = None
) -> tuple[int, str, list[str]]:
    """Runs box-stack.sh the way the box gets it (on stdin) against a make that logs each target it is asked for.
    `health` prints the current rows and exits 1 unless every row is ok or running; `up` prints a log line, leaves
    the stack with the rows in `after_up` and exits with `up_rc`. With `side` ("down" or "up") the box also has
    sprite-env and its side services, postgres and opa: `up` then refuses PostgreSQL, as on the box, while postgres
    is stopped."""
    bin_dir, calls, state = tmp_path / "bin", tmp_path / "calls", tmp_path / "state"
    for d in (bin_dir, tmp_path / "ops-ai", tmp_path / "box"):
        d.mkdir(parents=True)
    state.write_text(before)
    (tmp_path / "after-up").write_text(after_up)
    pg, ready = tmp_path / "running-postgres", tmp_path / "postgres-ready"
    (bin_dir / "make").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" | tr " " "\\n" | grep -E "^(health|up)$" >> "{calls}"\n'
        'case " $* " in\n'
        f'  *" health "*) cat "{state}"; grep -v " running " "{state}" | grep -qv " ok (" && exit 1; exit 0 ;;\n'
        f'  *" up "*) [ -z "{side or ""}" ] || [ -f "{ready}" ] || {{ echo "ConnectionRefusedError 5432"; exit 2; }}\n'
        f'    echo "migrate: relation does not exist"; cp "{tmp_path / "after-up"}" "{state}"\n'
        f"    exit {up_rc} ;;\n"
        "esac\n"
    )
    if side:
        for name in ("postgres", "opa"):
            if side == "up":
                (tmp_path / f"running-{name}").touch()
        if side == "up":
            ready.touch()
        (bin_dir / "sprite-env").write_text(
            "#!/bin/sh\n"
            '[ "$1" = services ] || exit 1\n'
            'case "$2" in\n'
            '  list) printf \'[{"name": "postgres"}, {"name": "opa"}]\\n\' ;;\n'
            f'  get) [ -f "{tmp_path}/running-$3" ] && echo \'{{"status":"running"}}\' \\\n'
            '    || echo \'{"status":"stopped"}\' ;;\n'
            f'  start) echo "start-$3" >> "{calls}"; touch "{tmp_path}/running-$3" ;;\n'
            "esac\n"
        )
        # A started postgres answers only from the second ask: a start that does not wait runs `make up` too early.
        (bin_dir / "pg_isready").write_text(
            "#!/bin/sh\n"
            f'n=$(cat "{tmp_path}/asks" 2>/dev/null || echo 0); n=$((n + 1)); echo $n >"{tmp_path}/asks"\n'
            f'[ -f "{pg}" ] && [ "$n" -ge 2 ] && touch "{ready}"\n'
            f'[ -f "{ready}" ]\n'
        )
        for exe in ("sprite-env", "pg_isready"):
            (bin_dir / exe).chmod(0o755)
    (bin_dir / "psql").write_text("#!/bin/sh\nexit 2\n")  # `ensure` asks the database about fsync; no connection here
    for exe in ("make", "psql"):
        (bin_dir / exe).chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_dir}{os.pathsep}{SYSTEM_PATH}"}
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
    # make up's own health check runs while the loops' first tick still fails; once they settle, nothing to warn of.
    rc, out, made = stack(tmp_path / "settled", "start", DOWN, after_up=UP, up_rc=2)
    assert rc == 0 and made == ["up", "health"] and "background loops" not in out, (out, made)


def test_a_stack_whose_worker_is_down_is_started(tmp_path: Path) -> None:
    """The worker's row has no port, so a rule that reads only port rows called the stack up without its worker, and
    use cases ran with nothing claiming their background work."""
    rc, out, made = stack(tmp_path / "ensure", "ensure", WORKER_DOWN)
    assert rc == 0 and made == ["health", "up"] and "stack: down, starting it" in out, (out, made)
    rc, out, made = stack(tmp_path / "start", "start", DOWN, after_up=WORKER_DOWN, up_rc=2)
    assert rc == 1 and made == ["up", "health"], (out, made)


def test_setup_starts_the_stack_through_box_stack_up(tmp_path: Path) -> None:
    """Runs box-setup.sh's stack step with box_stack_up recording its call: the step must start the stack through it,
    and stop setup when it fails."""
    setup = (ROOT / "scripts" / "box-setup.sh").read_text()
    body = setup[setup.index("# ---- the stack") : setup.index('step "demo data"')]
    repo, calls = tmp_path / "repo", tmp_path / "calls"
    (repo / "apps" / "console" / ".next").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for exe in ("make", "sed"):  # sed: the box has GNU sed, whose -i differs from the BSD one on a Mac
        (bin_dir / exe).write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / exe).chmod(0o755)
    head = (
        "set -euo pipefail\n"
        'step() { :; }; done_step() { echo "step done"; }; die() { echo "died: $*"; exit 1; }\n'
        f'box_stack_up() {{ echo "$*" >> "{calls}"; return "${{STACK_RC:-0}}"; }}\n'
        f'REPO="{repo}"; BOX="{tmp_path}"; SERVICES_CHANGED=0; OPS_PUBLIC_ORIGIN=https://b.example\n'
    )
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    ok = subprocess.run(["bash", "-c", head + body], env=env, capture_output=True, text=True, check=False)
    assert ok.returncode == 0 and "step done" in ok.stdout, ok.stdout + ok.stderr
    assert calls.read_text().split() == ["start"]
    env["STACK_RC"] = "1"
    failed = subprocess.run(["bash", "-c", head + body], env=env, capture_output=True, text=True, check=False)
    assert failed.returncode == 1 and "died: make up failed" in failed.stdout, failed.stdout + failed.stderr


def test_a_service_that_stays_down_fails_the_start_with_the_end_of_its_log(tmp_path: Path) -> None:
    rc, out, made = stack(tmp_path, "start", DOWN, after_up=DOWN, up_rc=2)
    assert rc == 1 and made == ["up", "health"] and "relation does not exist" in out, (out, made)


def test_side_services_stopped_with_the_stack_are_started_before_it(tmp_path: Path) -> None:
    """`make box-stop` stops the side services too. The start then ran `make up` with no PostgreSQL, which refused
    the connection, and the box's stack never came up."""
    rc, out, made = stack(tmp_path / "down", "ensure", DOWN, side="down")
    assert rc == 0 and "stack: up" in out, (out, made)
    assert made == ["health", "start-postgres", "start-opa", "up"], (out, made)
    # Running side services are left alone.
    rc, out, made = stack(tmp_path / "up", "ensure", DOWN, side="up")
    assert rc == 0 and made == ["health", "up"], (out, made)


def run_with_psql(tmp_path: Path, mode: str, fsync: str = "on", alter_rc: str = "0") -> tuple[int, list[str]]:
    """box-stack.sh against a fake psql and a make that logs each call and the OPS_HEALTH_BACKGROUND it sees. psql
    answers `show fsync` with `fsync` (empty: no connection) and exits `alter_rc` for any other statement."""
    bin_dir, calls = tmp_path / "bin", tmp_path / "calls"
    for d in (bin_dir, tmp_path / "ops-ai", tmp_path / "box"):
        d.mkdir(parents=True)
    (bin_dir / "psql").write_text(
        '#!/bin/sh\nfor a in "$@"; do case "$a" in *" "*) echo "psql $a" >>"$CALLS" ;; esac; done\n'
        'case "$*" in *"show fsync"*) [ -n "$FSYNC" ] && echo "$FSYNC" || exit 2 ;; *) exit "$ALTER_RC" ;; esac\n'
    )
    (bin_dir / "make").write_text(
        f'#!/bin/sh\necho "make $* bg=$OPS_HEALTH_BACKGROUND" >>"$CALLS"\ncat <<\'ROWS\'\n{UP}ROWS\n'
    )
    for exe in ("psql", "make"):
        (bin_dir / exe).chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_dir}{os.pathsep}{SYSTEM_PATH}"}
    env.update({"CALLS": str(calls), "FSYNC": fsync, "ALTER_RC": alter_rc, "BOX_STACK_SETTLE": "0"})
    with SCRIPT.open() as script:
        out = subprocess.run(["bash", "-s", mode], stdin=script, env=env, capture_output=True, text=True, check=False)
    return out.returncode, calls.read_text().splitlines() if calls.exists() else []


def sql(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("psql ")]


def test_a_use_case_run_turns_the_boxs_disk_syncs_off_before_the_stack_check(tmp_path: Path) -> None:
    """Disk syncs on the box cost 13 s per CREATE DATABASE for data a reset rebuilds, so `ensure` switches them off
    before it looks at the stack, one statement per -c, and only while they are on. `start` (setup, box-base) leaves
    them alone."""
    code, calls = run_with_psql(tmp_path / "on", "ensure")
    assert code == 0 and sql(calls) == [
        "psql show fsync",
        "psql ALTER SYSTEM SET fsync = off",
        "psql ALTER SYSTEM SET synchronous_commit = off",
        "psql ALTER SYSTEM SET full_page_writes = off",
        "psql SELECT pg_reload_conf()",
    ], calls
    assert calls.index("psql SELECT pg_reload_conf()") < calls.index("make -s health bg=warn"), calls
    _, off = run_with_psql(tmp_path / "off", "ensure", fsync="off")
    assert sql(off) == ["psql show fsync"], off
    _, started = run_with_psql(tmp_path / "start", "start")
    assert sql(started) == [], started


def test_a_database_that_cannot_be_reached_or_changed_leaves_the_stack_check_to_say_so(tmp_path: Path) -> None:
    for n, broken in enumerate(({"alter_rc": "1"}, {"fsync": ""})):
        code, calls = run_with_psql(tmp_path / f"broken-{n}", "ensure", **broken)
        assert code == 0 and "make -s health bg=warn" in calls, (broken, code, calls)


def test_a_box_whose_loops_are_late_is_checked_and_started_with_background_failures_as_warnings(tmp_path: Path) -> None:
    """After the box slept every service answered and the loops read `late`: health exited 1 and the stack was taken
    for down. The check, the start and the retry all run with OPS_HEALTH_BACKGROUND=warn."""
    _, calls = run_with_psql(tmp_path / "ensure", "ensure")
    assert [c for c in calls if c.startswith("make ")] == ["make -s health bg=warn"], calls
    _, started = run_with_psql(tmp_path / "start", "start")
    assert [c for c in started if c.startswith("make ")] == ["make -s up AUTH=platform DEMO_MODEL=fake bg=warn"], (
        started
    )
