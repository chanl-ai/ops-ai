"""scripts/box-stack.sh: the one place a box decides whether its `make up` stack is up, and starts it."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "box-stack.sh"

# The system tools a run needs. On a box /usr/bin also holds the real psql and pg_isready: box_path puts fakes first.
SYSTEM_PATH = "/usr/bin:/bin"
# What reaches the machine's own database and services; no run here may start the real one.
REAL_TOOLS = ("psql", "pg_isready", "sprite-env")

SERVICES = "  platform  8100  ok (200)\n  console  3016  ok (200)\n"
UP = SERVICES + "  worker   -      -   running   pid 41\n"
LOOPS_ERROR = UP + "  agents   outbox_relay       error          4 s ago (first tick met a migrating database)\n"
DOWN = "  platform  8100  refused\n  console  3016  ok (200)\n  worker   -      -   running   pid 41\n"
WORKER_DOWN = SERVICES + "  worker   -      -   DOWN   -\n"


def box_path(home: Path) -> str:
    """The PATH of every run in this file, on a box whose home is `home`: the fakes the test wrote to its box/bin, one
    that prints its name and fails for each of REAL_TOOLS it wrote none for, then the system tools. The fakes are in
    that folder because box-stack.sh puts it, and then PostgreSQL's own, in front of the PATH it is given."""
    bin_dir = home / "box" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for tool in REAL_TOOLS:
        if not (bin_dir / tool).exists():
            (bin_dir / tool).write_text(f'#!/bin/sh\necho "{tool}: this test gave no fake for it" >&2\nexit 1\n')
            (bin_dir / tool).chmod(0o755)
    return f"{bin_dir}{os.pathsep}{SYSTEM_PATH}"


def stack(
    tmp_path: Path, mode: str, before: str, after_up: str = UP, up_rc: int = 0, *, side: str | None = None
) -> tuple[int, str, list[str]]:
    """Runs box-stack.sh the way the box gets it (on stdin) against a make that logs each target it is asked for.
    `health` prints the current rows and exits 1 unless every row is ok or running; `up` prints a log line, leaves
    the stack with the rows in `after_up` and exits with `up_rc`. With `side` ("down" or "up") the box also has
    sprite-env and its side services, postgres and opa: `up` then refuses PostgreSQL, as on the box, while postgres
    is stopped."""
    bin_dir, calls, state = tmp_path / "box" / "bin", tmp_path / "calls", tmp_path / "state"
    for d in (bin_dir, tmp_path / "ops-ai"):
        d.mkdir(parents=True, exist_ok=True)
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
    fakes = ["make", "psql"]
    if mode == "dev":  # the dev console's second proxy is a service, and its first answer the proof it serves
        fakes += ["sprite-env", "curl"]
        for exe in fakes[2:]:
            (bin_dir / exe).write_text("#!/bin/sh\nexit 0\n")
    for exe in fakes:
        (bin_dir / exe).chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": box_path(tmp_path)}
    env["BOX_STACK_SETTLE"] = "0"
    with SCRIPT.open() as script:
        out = subprocess.run(["bash", "-s", mode], stdin=script, env=env, capture_output=True, text=True, check=False)
    made = calls.read_text().split() if calls.exists() else []
    return out.returncode, out.stdout + out.stderr, made


def test_a_run_finds_no_real_database_or_service_tool_and_one_not_asked_for_fails_by_name(tmp_path: Path) -> None:
    """On a box a run that finds the real psql switches off the disk syncs of that box's own database. Asked from the
    make box-stack.sh calls, so with the folders the script itself puts in front."""
    bin_dir, seen = tmp_path / "box" / "bin", tmp_path / "seen"
    env = {**os.environ, "HOME": str(tmp_path), "PATH": box_path(tmp_path), "BOX_STACK_SETTLE": "0"}
    (tmp_path / "ops-ai").mkdir()
    (bin_dir / "make").write_text(
        f'#!/bin/sh\nexec >"{seen}" 2>&1\n'
        f'for t in {" ".join(REAL_TOOLS)}; do command -v $t; $t; echo "exit $?"; done\nexit 1\n'
    )
    (bin_dir / "make").chmod(0o755)
    with SCRIPT.open() as script:
        subprocess.run(["bash", "-s", "start"], stdin=script, env=env, capture_output=True, check=False)
    wanted = [line for t in REAL_TOOLS for line in (f"{bin_dir}/{t}", f"{t}: this test gave no fake for it", "exit 1")]
    assert seen.read_text().splitlines() == wanted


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
    bin_dir = tmp_path / "box" / "bin"
    bin_dir.mkdir(parents=True)
    for exe in ("make", "sed"):  # sed: the box has GNU sed, whose -i differs from the BSD one on a Mac
        (bin_dir / exe).write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / exe).chmod(0o755)
    head = (
        f'source "{SCRIPT}"\n'  # the functions box-stack.sh sends in front of box-setup.sh, which the step may call
        "set -euo pipefail\n"
        'step() { :; }; done_step() { echo "step done"; }; die() { echo "died: $*"; exit 1; }\n'
        f'box_stack_up() {{ echo "$*" >> "{calls}"; return "${{STACK_RC:-0}}"; }}\n'
        f'REPO="{repo}"; BOX="{tmp_path}"; SERVICES_CHANGED=0; OPS_PUBLIC_ORIGIN=https://b.example\n'
    )
    env = {**os.environ, "PATH": box_path(tmp_path)}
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
    bin_dir, calls = tmp_path / "box" / "bin", tmp_path / "calls"
    for d in (bin_dir, tmp_path / "ops-ai"):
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
    env = {**os.environ, "HOME": str(tmp_path), "PATH": box_path(tmp_path)}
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


# The install flags a box walk or branch turns on reach the stack step as OPS_FLAGS and OPS_RISK_SOURCE, the names the
# console and services read them under, and land in the box's .env under the same names.
FLAG_INPUTS = ("OPS_FLAGS", "OPS_RISK_SOURCE", "FLAGS", "RISK_SOURCE", "BOX_RESET", "STACK_RC")


def gnu_sed(bin_dir: Path) -> None:
    """The box has GNU sed, whose -i takes no suffix; a Mac's BSD sed wants one. This stands in only for that
    difference and runs the machine's own sed for everything else."""
    real_sed = shutil.which("sed")
    (bin_dir / "sed").write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = -i ] && ! {real_sed} --version >/dev/null 2>&1; then shift; exec {real_sed} -i "" "$@"; fi\n'
        f'exec {real_sed} "$@"\n'
    )
    (bin_dir / "sed").chmod(0o755)


def stack_step(tmp_path: Path, flags: str | None = None, source: str | None = None) -> list[str]:
    """The stack step as `run_stack_step` runs it, which must end well. Returns this run's calls in order."""
    done, calls = run_stack_step(tmp_path, flags, source)
    assert done.returncode == 0 and "step done" in done.stdout, done.stdout + done.stderr
    return calls


def run_stack_step(
    tmp_path: Path, flags: str | None = None, source: str | None = None
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Runs box-setup.sh's stack step in `tmp_path/repo`, which later calls reuse as the box reuses ~/ops-ai, with
    box-stack.sh's functions loaded as sprite-lane.sh sends them in front of box-setup.sh. `make` logs each call and
    the stack start logs `stack-up <mode>`. `flags` and `source` are OPS_FLAGS and OPS_RISK_SOURCE (None: not set at
    all). Returns the finished run and this run's calls in order. Its `sed` is the machine's real one: see gnu_sed."""
    repo, calls, bin_dir = tmp_path / "repo", tmp_path / "calls", tmp_path / "box" / "bin"
    (repo / "apps" / "console" / ".next").mkdir(parents=True, exist_ok=True)
    bin_dir.mkdir(parents=True, exist_ok=True)
    calls.write_text("")
    (bin_dir / "make").write_text(f'#!/bin/sh\necho "make $*" >> "{calls}"\n')
    (bin_dir / "make").chmod(0o755)
    gnu_sed(bin_dir)
    setup = (ROOT / "scripts" / "box-setup.sh").read_text()
    body = setup[setup.index("# ---- the stack") : setup.index('step "demo data"')]
    head = (
        f'source "{SCRIPT}"\n'
        "set -euo pipefail\n"
        'step() { :; }; done_step() { echo "step done"; }; die() { echo "died: $*"; exit 1; }\n'
        f'box_stack_up() {{ echo "stack-up $*" >> "{calls}"; }}\n'
        f'REPO="{repo}"; BOX="{tmp_path}"; SERVICES_CHANGED=0; OPS_PUBLIC_ORIGIN=https://b.example\n'
    )
    # The values go in through the environment, never into the script text, so a test that is wrong cannot run them.
    env = {k: v for k, v in os.environ.items() if k not in FLAG_INPUTS}
    env["PATH"] = box_path(tmp_path)
    if flags is not None:
        env["OPS_FLAGS"] = flags
    if source is not None:
        env["OPS_RISK_SOURCE"] = source
    done = subprocess.run(
        ["bash", "-c", head + body], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    return done, calls.read_text().splitlines()


def env_lines(tmp_path: Path) -> list[str]:
    return (tmp_path / "repo" / ".env").read_text().splitlines()


def test_flags_and_risk_source_land_in_env_once_and_a_rerun_does_not_repeat_them(tmp_path: Path) -> None:
    """The stack step rewrites only the lines it manages, so a second setup of the same box must leave one of each,
    and the lines of anything else in the file stay."""
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / ".env").write_text("OPENAI_API_KEY=k\n")
    for _ in range(2):
        stack_step(tmp_path, flags="risk_area", source="stored")
    lines = env_lines(tmp_path)
    flagged = sorted(line for line in lines if line.startswith(("OPS_FLAGS", "OPS_RISK_SOURCE")))
    assert flagged == ["OPS_FLAGS=risk_area", "OPS_RISK_SOURCE=stored"], lines
    assert "OPENAI_API_KEY=k" in lines, lines


def test_no_flags_leave_env_and_the_stack_as_they_are_today(tmp_path: Path) -> None:
    """A walk or branch with no FLAGS= and no RISK_SOURCE= reaches the step with both empty, or not at all (a caller
    that predates them). Neither writes an OPS_FLAGS line, not even an empty one, and neither restarts the stack."""
    for n, given in enumerate(({"flags": "", "source": ""}, {})):
        box = tmp_path / str(n)
        calls = stack_step(box, **given)
        lines = env_lines(box)
        assert not [line for line in lines if line.startswith(("OPS_FLAGS", "OPS_RISK_SOURCE"))], (given, lines)
        assert "OPS_CONSOLE_MODE=prod" in lines and "OPS_PG_PORT=5432" in lines, (given, lines)
        assert calls == ["stack-up start"], (given, calls)


def test_a_changed_flag_or_risk_source_restarts_the_stack_and_an_unchanged_one_does_not(tmp_path: Path) -> None:
    """The stack reads .env at start, so a changed value only takes effect once the stack is stopped and started; a
    restart on every setup would drop the box's open connections for nothing."""

    def restarted(flags: str, source: str) -> bool:
        calls = stack_step(tmp_path, flags=flags, source=source)
        assert calls[-1:] == ["stack-up start"], calls
        return any({"down", "restart"} & set(call.split()) for call in calls)

    assert restarted("risk_area", "stored"), "flags set on a box that had none"
    assert not restarted("risk_area", "stored"), "the same values again"
    assert restarted("risk_area", "live"), "only the risk source changed"
    assert restarted("risk_area,mcp_gateway", "live"), "only the flags changed"


def flags_box(
    tmp_path: Path,
    flags: str,
    source: str = "",
    *,
    env_text: str | None = None,
    up_fails: bool = False,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """box-stack.sh's `flags` mode as a walk sends it (on stdin, OPS_FLAGS and OPS_RISK_SOURCE in the environment), in a
    fake box home that later calls reuse: its ~/ops-ai/.env, the stack's state (`stack-state`, up at first) and the
    make calls stay. `make down` takes the stack down, `make up` brings it up unless `up_fails`, and `make health`
    answers by the state. Returns the finished run and the make calls of this run."""
    home, calls, state = tmp_path / "home", tmp_path / "calls", tmp_path / "stack-state"
    bin_dir = home / "box" / "bin"
    for d in (home / "ops-ai", bin_dir):
        d.mkdir(parents=True, exist_ok=True)
    if env_text is not None:
        (home / "ops-ai" / ".env").write_text(env_text)
    if not state.exists():
        state.write_text("up\n")
    calls.write_text("")
    (tmp_path / "up-rows").write_text(UP)
    (tmp_path / "down-rows").write_text(DOWN)
    fails = tmp_path / "up-fails"
    if up_fails:
        fails.touch()
    else:
        fails.unlink(missing_ok=True)
    (bin_dir / "make").write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{calls}"\n'
        'case " $* " in\n'
        f'  *" down "*) echo down > "{state}" ;;\n'
        f'  *" up "*) [ -f "{fails}" ] && exit 2; echo up > "{state}" ;;\n'
        f'  *" health "*) if grep -q up "{state}"; then cat "{tmp_path / "up-rows"}"; '
        f'else cat "{tmp_path / "down-rows"}"; exit 1; fi ;;\n'
        "esac\n"
    )
    (bin_dir / "make").chmod(0o755)
    gnu_sed(bin_dir)
    env = {k: v for k, v in os.environ.items() if k not in FLAG_INPUTS}
    env.update(HOME=str(home), PATH=box_path(home), BOX_STACK_SETTLE="0", BOX_DEV_WAIT="1")
    env.update(OPS_FLAGS=flags, OPS_RISK_SOURCE=source)
    with SCRIPT.open() as script:
        done = subprocess.run(
            ["bash", "-s", "flags"], stdin=script, env=env, capture_output=True, text=True, check=False
        )
    return done, calls.read_text().splitlines()


def make_reads_env(checkout: Path) -> subprocess.CompletedProcess[str]:
    """The real make on `checkout`'s .env, read through a copy of this tree's make/env.mk as every make run reads it,
    with a recipe that prints OPS_FLAGS from its environment. The real make, not the fake that stands in on the box's
    PATH: the fake would let a command in a value go unnoticed."""
    (checkout / "make").mkdir(exist_ok=True)
    shutil.copy(ROOT / "make" / "env.mk", checkout / "make" / "env.mk")
    (checkout / "Makefile").write_text('include make/env.mk\nshow:\n\t@printf "%s" "$$OPS_FLAGS"\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPS_") and k != "PYTEST_CURRENT_TEST"}
    env["PATH"] = box_path(checkout)
    return subprocess.run(
        [shutil.which("make") or "make", "-s", "show"],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_flag_value_that_is_a_make_function_runs_nothing_when_make_reads_the_boxs_env(tmp_path: Path) -> None:
    """make/env.mk includes the box's .env, so each line is a make assignment and `$(shell ...)` in a value runs when
    make exports it to a recipe. A walk's and a branch's FLAGS= value must end up refused or kept as text."""
    flags = "a$(shell touch ran)"
    run_stack_step(tmp_path / "branch", flags=flags)  # box-branch: box-setup.sh's stack step
    flags_box(tmp_path / "walk", flags)  # box-walk: the flags mode
    for entry, checkout in (("branch", tmp_path / "branch" / "repo"), ("walk", tmp_path / "walk" / "home" / "ops-ai")):
        seen = make_reads_env(checkout)
        assert seen.returncode == 0, (entry, seen.stdout, seen.stderr)
        assert list(tmp_path.rglob("ran")) == [], f"{entry}: make ran the command in the value"
        assert seen.stdout in ("", flags), (entry, seen.stdout)


def test_a_flag_value_with_a_newline_or_a_stray_character_is_refused_and_the_boxs_env_is_left_alone(
    tmp_path: Path,
) -> None:
    """The walk path, where box_env_flags is the only writer of .env: a value holding a newline (a second line of the
    file, which make reads as another assignment), `#` (make cuts the value there) or `;` is refused with an error that
    names the setting, the file is byte for byte as it was (an older OPS_FLAGS line included) and the stack is not
    restarted. A refusal that only returns non-zero from box_env_flags would read as `nothing changed` to its callers.
    """
    seed = "OPENAI_API_KEY=k\nOPS_FLAGS=risk_area\n"
    cases = (
        ("OPS_FLAGS", "risk_area\nOPS_DATABASE_URL=postgresql://elsewhere/x", r"flags"),
        ("OPS_FLAGS", "risk_area # rest", r"flags"),
        ("OPS_RISK_SOURCE", "stored;x", r"risk[_ ]source"),
    )
    failures = []
    for n, (name, bad, says) in enumerate(cases):
        box = tmp_path / str(n)
        given = {"OPS_FLAGS": "risk_area", "OPS_RISK_SOURCE": ""}
        given[name] = bad
        done, calls = flags_box(box, given["OPS_FLAGS"], given["OPS_RISK_SOURCE"], env_text=seed)
        said = (done.stdout + done.stderr).lower()
        problems = [
            what
            for what, ok in (
                ("it exits 0", done.returncode != 0),
                ("no error names the setting", re.search(says, said) is not None),
                (".env changed", (box / "home" / "ops-ai" / ".env").read_text() == seed),
                ("the stack was restarted", calls == []),
            )
            if not ok
        ]
        if problems:
            failures.append(f"{name}={bad!r}: {', '.join(problems)}")
    assert not failures, failures


def test_a_walk_whose_flags_restart_fails_ends_failed_and_the_next_walk_does_not_find_the_stack_down(
    tmp_path: Path,
) -> None:
    """The flags are written before the stack is stopped and started. When the start fails, .env already holds them, so
    the next walk with the same flags saw no change, restarted nothing and walked a stack that was still down."""
    first, _ = flags_box(tmp_path, "risk_area", up_fails=True)
    assert first.returncode != 0, first.stdout + first.stderr
    # The file and the stack must not disagree: a failed start leaves the flags written, never the old lines back.
    assert "OPS_FLAGS=risk_area" in (tmp_path / "home" / "ops-ai" / ".env").read_text().split()
    assert "stays in .env" in first.stderr or "stay in .env" in first.stderr, first.stderr
    assert (tmp_path / "stack-state").read_text().strip() == "down", "the failed start should leave the stack down"
    second, calls = flags_box(tmp_path, "risk_area")
    assert second.returncode == 0, second.stdout + second.stderr
    assert (tmp_path / "stack-state").read_text().strip() == "up", ("the second walk found the stack down", calls)
