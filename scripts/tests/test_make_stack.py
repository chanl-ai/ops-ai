"""One stack per machine (make/env.mk, make/git.mk, scripts/stack.sh), by failure mode: a worktree that keeps its own
pids and state starts a second stack beside the first; an offset stack that shares a port, the compose project or the
state folder with the default one acts on it; a service left running code from another checkout or another commit
serves the wrong branch; a review that checks out over uncommitted work loses it; a test that stops or migrates the
stack breaks it for everyone. `make -n` prints what would run without running it."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

ROOT = Path(__file__).resolve().parents[2]
# Without pytest's marker where a case needs the stack rules themselves, not the rule for tests. Without the caller's
# model key either: a key already in the environment wins over the main checkout's .env, so a run started with a real
# key (make ci-local from a worktree exports it) would read that key where a case expects the file's.
CLEAN = {
    k: v
    for k, v in os.environ.items()
    if k != "OPENAI_API_KEY" and not k.startswith(("OPS_", "MAKE", "PYTEST_CURRENT_TEST", "STACK_"))
}


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True, check=True).stdout


def make(where: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["make", "--no-print-directory", *args],
        cwd=where,
        env={**CLEAN, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


def checkout(dest: Path) -> Path:
    """A git repository holding this one's Makefile and make/, which is all `make ports` and `make review` read."""
    (dest / "make").mkdir(parents=True)
    shutil.copy(ROOT / "Makefile", dest / "Makefile")
    for mk in (ROOT / "make").glob("*.mk"):
        shutil.copy(mk, dest / "make" / mk.name)
    git(dest.parent, "init", "-q", "-b", "main", str(dest))
    git(dest, "add", "-A")
    git(dest, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "make")
    return dest


def ports_line(where: Path, **env: str) -> str:
    return make(where, "-s", "ports", env=env).stdout.splitlines()[0]


def test_a_worktree_keeps_its_stack_state_in_the_main_checkout(tmp_path: Path) -> None:
    main = checkout(tmp_path / "repo")
    git(main, "worktree", "add", "-q", "--detach", str(tmp_path / "repo-review"))
    assert f"state in {main.resolve()}/.run" in ports_line(tmp_path / "repo-review")
    assert f"state in {main.resolve()}/.run" in ports_line(main)


def test_a_worktree_stack_reads_the_main_checkouts_model_key_and_nothing_else(tmp_path: Path) -> None:
    """A worktree has no .env, so its stack's models-service had no key and every real-model turn answered
    provider_key_missing. Only the key comes over: the rest of that file names the default stack's ports."""
    main = checkout(tmp_path / "repo")
    (main / ".env").write_text('OPENAI_API_KEY="sk-main"\nOPS_AGENTS_PORT=1\n')
    lane = tmp_path / "repo-lane"
    git(main, "worktree", "add", "-q", "--detach", str(lane))
    show = 'show:\n\t@echo "key=$(OPENAI_API_KEY) agents=$(OPS_AGENTS_PORT)"\n'
    run = ["make", "-s", "--no-print-directory", "-f", "Makefile", "-f", "/dev/stdin", "show", "OPS_PORT_OFFSET=30000"]
    out = subprocess.run(run, cwd=lane, input=show, env=CLEAN, capture_output=True, text=True, check=True).stdout
    key, agents = out.split()
    # The message leaves the key's value out: a failure in a run that holds a real key would print it into a kept log.
    read_main_key = key == "key=sk-main"
    assert read_main_key and agents == "agents=38700", f"read the main checkout's key: {read_main_key}; {agents}"
    own = {**CLEAN, "OPENAI_API_KEY": "sk-own"}
    given = subprocess.run(run, cwd=lane, input=show, env=own, capture_output=True, text=True, check=True).stdout
    assert given.startswith("key=sk-own "), given


def stack_values(*args: str, env: dict[str, str]) -> dict[str, str]:
    """Every OPS_*_PORT and the models addresses as the root Makefile sets them for `args`."""
    show = "show:\n\t@$(foreach v,$(sort $(filter OPS_%_PORT OPS_MODELS_URL OPS_MODELS_FAKE_OPENAI_URL,$(.VARIABLES))),"
    show += 'echo "$(v)=$($(v))";)\n'
    out = subprocess.run(
        ["make", "-s", "--no-print-directory", "-f", "Makefile", "-f", "/dev/stdin", "show", *args],
        cwd=ROOT,
        input=show,
        env={**CLEAN, **env},
        capture_output=True,
        text=True,
        check=True,
    )
    return dict(line.split("=", 1) for line in out.stdout.splitlines())


def test_an_offset_stack_shares_no_port_compose_project_or_state_with_the_default_one() -> None:
    default, offset = stack_values(env={}), stack_values("OPS_PORT_OFFSET=30000", env={})
    ports = {n: p for n, p in default.items() if n.endswith("_PORT") and n != "OPS_GATEWAY_PORT"}
    clash = {n: p for n, p in offset.items() if n in ports and p in ports.values()}
    assert not clash, clash
    plain, shifted = ports_line(ROOT), ports_line(ROOT, OPS_PORT_OFFSET="30000")
    assert "compose project ops-runtime," in plain and "compose project ops-runtime-30000," in shifted, shifted
    assert shifted.endswith("/.run/offset-30000"), shifted


def test_an_offset_stack_reaches_its_own_models_service_whatever_the_env_names() -> None:
    named = {"OPS_MODELS_URL": "http://127.0.0.1:8730", "OPS_MODELS_FAKE_OPENAI_URL": "http://127.0.0.1:8746/v1"}
    values = stack_values("OPS_PORT_OFFSET=30000", env=named)
    assert values["OPS_MODELS_URL"] == f"http://127.0.0.1:{values['OPS_MODELS_PORT']}" != named["OPS_MODELS_URL"]
    assert values["OPS_MODELS_FAKE_OPENAI_URL"] == f"http://127.0.0.1:{values['OPS_FAKE_OPENAI_PORT']}/v1"


def test_a_test_cannot_stop_migrate_or_move_the_stack() -> None:
    for goal in ("db-down", "down", "migrate", "reset-db", "review"):
        out = subprocess.run(
            ["make", "-n", goal, "CONFIRM=yes", "BRANCH=main"],
            cwd=ROOT,
            env={**CLEAN, "PYTEST_CURRENT_TEST": "probe"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert out.returncode != 0 and "refused" in out.stderr, (goal, out.stdout + out.stderr)
        assert "compose" not in out.stdout and "worktree" not in out.stdout, (goal, out.stdout)


def test_review_never_checks_out_over_uncommitted_work_in_the_review_worktree(tmp_path: Path) -> None:
    origin = checkout(tmp_path / "origin")
    git(origin, "switch", "-q", "-c", "feat/x")
    (origin / "notes.txt").write_text("branch\n")
    git(origin, "add", "-A")
    git(origin, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x")
    main = tmp_path / "repo"
    git(tmp_path, "clone", "-q", "-b", "main", str(origin), str(main))
    review = tmp_path / "repo-review"
    git(main, "worktree", "add", "-q", "--detach", str(review), "origin/main")
    (review / "Makefile").write_text((review / "Makefile").read_text() + "# a reviewer's edit\n")
    out = make(main, "review", "BRANCH=feat/x")
    assert out.returncode != 0 and "uncommitted changes" in out.stdout + out.stderr, out.stdout + out.stderr
    assert "a reviewer's edit" in (review / "Makefile").read_text()
    assert not (review / "notes.txt").exists() and git(main, "branch", "--show-current").strip() == "main"


@pytest.fixture
def stack_repo(tmp_path: Path):
    """A repository with scripts/stack.sh and an agents-service folder changed by its second commit, and a process
    recorded as the running agents-service the way `start` records one."""
    repo = tmp_path / "stack"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts/stack.sh", repo / "scripts/stack.sh")
    (repo / "services/agents-service").mkdir(parents=True)
    (repo / "services/agents-service/app.py").write_text("one\n")
    git(tmp_path, "init", "-q", str(repo))
    for text in ("one\n", "two\n"):
        (repo / "services/agents-service/app.py").write_text(text)
        git(repo, "add", "-A")
        git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", text.strip())
    (repo / ".run").mkdir()
    serve(repo, repo)
    yield repo
    for process in SERVED.pop(repo, []):
        process.kill()
        process.wait()


SERVED: dict[Path, list[subprocess.Popen[bytes]]] = {}


def serve(repo: Path, where: Path, name: str = "agents", command: str = "python -m ops_agents.api") -> Path:
    """Runs a process that reads as the service `name` (agents-service unless told) from `where` and records it as the
    stack's, the way `start` does; a pid counts as the service only while it runs that command from the tree its stamp
    names."""
    where.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(["bash", "-c", f'exec -a "{command}" sleep 60'], cwd=where)
    SERVED.setdefault(repo, []).append(process)
    (repo / f".run/{name}.pid").write_text(f"{process.pid}\n")
    return where


def fresh(repo: Path, root: Path | str, rev: str) -> subprocess.CompletedProcess[str]:
    (repo / ".run/agents.rev").write_text(f"{root} {rev}\n")
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
    return subprocess.run(
        ["bash", "scripts/stack.sh", "check-fresh"], cwd=repo, env=env, capture_output=True, text=True, check=False
    )


def test_a_service_still_running_another_commits_code_is_stale(stack_repo: Path) -> None:
    older, head = git(stack_repo, "rev-parse", "HEAD~1").strip(), git(stack_repo, "rev-parse", "HEAD").strip()
    assert fresh(stack_repo, stack_repo, head).returncode == 0
    out = fresh(stack_repo, stack_repo, older)
    assert out.returncode == 1 and "its code differs" in out.stderr, out.stderr


def test_a_service_started_from_another_checkout_is_stale(stack_repo: Path) -> None:
    head = git(stack_repo, "rev-parse", "HEAD").strip()
    elsewhere = serve(stack_repo, stack_repo.parent / "elsewhere/ops-ai")
    out = fresh(stack_repo, elsewhere, head)
    assert out.returncode == 1 and f"runs from {elsewhere}" in out.stderr, out.stderr


def test_health_warns_for_a_service_whose_recorded_commit_is_not_head(stack_repo: Path) -> None:
    older, head = git(stack_repo, "rev-parse", "HEAD~1").strip(), git(stack_repo, "rev-parse", "HEAD").strip()
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}

    def health() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "scripts/stack.sh", "health", "agents"],
            cwd=stack_repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    (stack_repo / ".run/agents.rev").write_text(f"{stack_repo} {head}\n")
    assert "WARNING" not in health().stdout
    (stack_repo / ".run/agents.rev").write_text(f"{stack_repo} {older}\n")
    out = health()
    assert (
        f"WARNING: agents runs {older[:8]}, tree is at {head[:8]}; restart with make restart SVC=agents" in out.stdout
    )


Health = Callable[..., "subprocess.CompletedProcess[str]"]


@pytest.fixture
def stack_health(stack_repo: Path, tmp_path: Path) -> Health:
    """`stack.sh health` over the whole stack, with stand-ins for what a machine supplies: curl answers 200 for every
    service (000 for a URL holding `down`) and lists one late background loop, nc accepts so the database and the fake
    bank's address need no network, and docker reads no disk. The worker row needs a live process, as `serve` makes."""
    serve(stack_repo, stack_repo, "worker", "python -m ops_agents.api.worker")
    bin_dir = tmp_path / "stand-ins"
    bin_dir.mkdir()
    late = '{"processes":[{"key":"memory_cleanup","state":"late","lastRunAt":1}]}'
    shims = {
        "curl": "for url; do :; done\n"
        'case "$url" in */health/background) [ -z "$FAKE_LOOPS" ] || { printf \'{"processes":[%s]}\' "$FAKE_LOOPS"; '
        "exit 0; } ;; esac\n"
        f"case \"$url\" in */health/background) printf '%s' '{late}'; exit 0 ;; esac\n"
        'code=200\n[ -z "$FAKE_DOWN" ] || case "$url" in *"$FAKE_DOWN"*) code=000 ;; esac\n'
        'case "$*" in *http_code*) printf %s "$code" ;; esac\n',
        "nc": "exit 0\n",
        "docker": "exit 1\n",
    }
    for name, body in shims.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}")
        (bin_dir / name).chmod(0o755)

    def health(down: str = "", **extra: str) -> subprocess.CompletedProcess[str]:
        # OPS_FILES_PORT: another stack's worker on this machine names the default files port and would count as ours.
        env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HOME": os.environ["HOME"], "OPS_FILES_PORT": "1"}
        return subprocess.run(
            ["bash", "scripts/stack.sh", "health"],
            cwd=stack_repo,
            env={**env, "FAKE_DOWN": down, **extra},
            capture_output=True,
            text=True,
            check=False,
        )

    return health


def test_a_late_background_loop_fails_health_unless_the_switch_makes_it_a_warning(stack_health: Health) -> None:
    """A cloud box that had slept came back with every service answering and its loops hours late, and health ended
    `make up` with exit 1 on them. OPS_HEALTH_BACKGROUND=warn keeps the rows and leaves them out of the verdict."""
    strict = stack_health()
    assert strict.returncode == 1 and " late " in strict.stdout, strict.stdout
    warn = stack_health(OPS_HEALTH_BACKGROUND="warn")
    assert warn.returncode == 0, warn.stdout
    assert "memory_cleanup" in warn.stdout and " late " in warn.stdout, warn.stdout


def test_a_service_that_is_down_still_fails_health_when_background_loops_only_warn(stack_health: Health) -> None:
    """The switch covers the background rows alone: a service that does not answer is a stack that is down."""
    out = stack_health(down=":8740/", OPS_HEALTH_BACKGROUND="warn")  # kb answers at 8740
    kb = [line for line in out.stdout.splitlines() if line.split()[:1] == ["kb"]]
    assert out.returncode == 1 and kb and "DOWN" in kb[0], out.stdout
    assert " late " in out.stdout, "the switch was on, so the late rows were read and let through"


def fake_secrets(tmp_path: Path, *, fail: bool = False) -> dict[str, str]:
    """OPS_SECRETS_CMD naming a fake export on PATH: dotenv lines, or a failure."""
    tool = tmp_path / "fake-export"
    tool.write_text("#!/bin/sh\n" + ("exit 1\n" if fail else "echo SEC_KEY=v1\necho 'SEC_TWO=\"v2\"'\n"))
    tool.chmod(0o755)
    return {"PATH": f"{tmp_path}:{os.environ['PATH']}", "OPS_SECRETS_CMD": "fake-export --format dotenv"}


def env_check(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return make(ROOT, "-s", "print-env-check", "KEYS=SEC_KEY SEC_TWO", env=env)


def test_secrets_command_keys_load_below_the_callers_environment(tmp_path: Path) -> None:
    out = env_check({**fake_secrets(tmp_path), "SEC_TWO": ""})
    assert (out.stdout, out.stderr) == ("SEC_KEY: set\nSEC_TWO: not set\n", ""), "the caller's value (even empty) wins"
    assert not (ROOT / ".run" / "secrets.mk").exists(), "the secrets file does not outlive the make run"


def test_secrets_command_is_skipped_when_unset_or_off_without_a_word(tmp_path: Path) -> None:
    on = fake_secrets(tmp_path)
    nothing = ("SEC_KEY: not set\nSEC_TWO: not set\n", "")
    for env in ({**on, "OPS_NO_SECRETS_CMD": "1"}, {**on, "OPS_SECRETS_CMD": ""}, {"PATH": on["PATH"]}):
        out = env_check(env)
        assert (out.stdout, out.stderr) == nothing, env


def test_a_failing_secrets_command_warns_once_and_make_goes_on(tmp_path: Path) -> None:
    out = env_check(fake_secrets(tmp_path, fail=True))
    assert out.returncode == 0 and out.stdout == "SEC_KEY: not set\nSEC_TWO: not set\n"
    assert out.stderr == "OPS_SECRETS_CMD failed; using .env and the environment\n"


def dry(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """`make -n` from the real root: what would run, nothing run."""
    return make(ROOT, "-n", *args, env=env)


def test_a_shared_stack_resets_only_its_own_database_whatever_the_env_names() -> None:
    env = {"OPS_DATABASE_URL": "postgresql+asyncpg://ops:ops@localhost:5477/ops_runtime"}
    out = dry("reset-db", "CONFIRM=yes", "OPS_INFRA=shared", "OPS_PORT_OFFSET=36000", env=env)
    assert out.returncode == 0, out.stderr
    assert '5477/ops_runtime_36000" --reset --confirmed-by-reset-db' in out.stdout, out.stdout
    assert '/ops_runtime" ' not in out.stdout, out.stdout


def test_a_shared_stack_keeps_the_infra_ports_and_moves_the_rest() -> None:
    plain, shared = stack_values(env={}), stack_values("OPS_INFRA=shared", "OPS_PORT_OFFSET=400", env={})
    infra = ("OPS_PG_PORT", "OPS_OPA_PORT", "OPS_GREENMAIL_SMTP_PORT", "OPS_GREENMAIL_IMAP_PORT")
    infra += ("OPS_MAILPIT_SMTP_PORT", "OPS_MAILPIT_HTTP_PORT")
    assert all(shared[n] == plain[n] for n in infra), {n: shared[n] for n in infra}
    assert shared["OPS_AGENTS_PORT"] != plain["OPS_AGENTS_PORT"]


def test_a_shared_stack_starts_and_stops_no_container_and_a_dry_run_writes_no_marker(tmp_path: Path) -> None:
    for goal in ("up", "down"):
        # make -n still runs a line that holds $(MAKE); the sample-install lines must not write their markers then.
        out = dry(goal, "OPS_INFRA=shared", "OPS_PORT_OFFSET=400", f"OPS_RUN_DIR={tmp_path}")
        assert out.returncode == 0, out.stderr
        assert "docker compose" not in out.stdout, (goal, out.stdout)
    assert not list(tmp_path.iterdir()), list(tmp_path.iterdir())


def test_a_real_sample_install_writes_its_markers_whatever_the_command_line_holds(tmp_path: Path) -> None:
    # MAKE=true stands in for the two sample installs; a spaced value with an n must not read as make -n.
    out = make(ROOT, "sample-install", "MAKE=true", f"OPS_RUN_DIR={tmp_path}", "NAME=sample team now")
    assert out.returncode == 0, out.stdout + out.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sample-library.installed", "sample-team.installed"]


def test_a_shared_stacks_service_makefiles_start_and_stop_no_container() -> None:
    shared = ("OPS_INFRA=shared", "OPS_PORT_OFFSET=400")
    runs = [("services/agents-service", "db-up"), ("services/agents-service", "db-down")]
    runs += [("services/tools-service", "test"), ("services/tools-service", "test-gateway")]
    for folder, goal in runs:
        out = make(ROOT / folder, "-n", goal, "T=tests/none.py", *shared)
        assert out.returncode == 0, (folder, goal, out.stderr)
        assert "docker compose" not in out.stdout and "OPS_INFRA=shared" in out.stdout, (folder, goal, out.stdout)


def test_shared_needs_a_plain_numeric_offset_except_for_the_preview_targets() -> None:
    for offset in ("0", "00", "04", "4/5", "4?x", "4 5"):
        out = dry("up", "OPS_INFRA=shared", f"OPS_PORT_OFFSET={offset}")
        assert out.returncode != 0 and "OPS_INFRA=shared" in out.stderr, (offset, out.stderr)
    assert dry("wt", "BRANCH=x", "OPS_INFRA=shared").returncode == 0
    assert dry("wt-stop", "BRANCH=x", "OPS_INFRA=shared").returncode == 0
    mixed = dry("wt-list", "reset-db", "CONFIRM=yes", "OPS_INFRA=shared")
    assert "schema_sync" not in mixed.stdout and "OPS_INFRA=shared" in mixed.stderr, mixed.stdout


def test_a_shared_stacks_shell_and_use_case_reset_reach_the_default_containers() -> None:
    for goal in ("db-shell", "usecase-reset"):
        out = dry(goal, "OPS_INFRA=shared", "OPS_PORT_OFFSET=400")
        assert "-p ops-runtime " in out.stdout and "ops-runtime-400" not in out.stdout, (goal, out.stdout)
    assert "-d ops_runtime_400" in dry("db-shell", "OPS_INFRA=shared", "OPS_PORT_OFFSET=400").stdout


def test_db_move_image_is_refused_on_a_shared_stack() -> None:
    # Run for real: the guard is the recipe's first command, so nothing after it executes.
    out = make(ROOT, "db-move-image", "OPS_INFRA=shared", "OPS_PORT_OFFSET=400")
    assert out.returncode != 0 and "default stack owns the postgres container" in out.stdout, out.stdout + out.stderr


def head_fresh(repo: Path, rev_line: str | None, **extra: str) -> subprocess.CompletedProcess[str]:
    stamp = repo / ".run/agents.rev"
    if rev_line is None:
        stamp.unlink(missing_ok=True)
    else:
        stamp.write_text(rev_line)
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], **extra}
    return subprocess.run(
        ["bash", "scripts/stack.sh", "head-fresh"], cwd=repo, env=env, capture_output=True, text=True, check=False
    )


def test_a_run_against_a_stack_not_on_head_prints_fresh_0_and_refuses_when_strict(stack_repo: Path) -> None:
    """A use case or walk ran against a stack serving an older commit, or another checkout's, and passed on code the
    branch no longer has. Any commit counts, not only code folders: the run proves HEAD or it proves nothing."""
    older, head = git(stack_repo, "rev-parse", "HEAD~1").strip(), git(stack_repo, "rev-parse", "HEAD").strip()
    ok = head_fresh(stack_repo, f"{stack_repo} {head}\n")
    assert ok.returncode == 0 and f"FRESH=1 stack serves {head[:9]}" in ok.stdout, ok.stdout
    for line, why in (
        (f"{stack_repo} {older}\n", f"agents runs {older[:8]}, HEAD is {head[:8]}"),
        (None, "agents started with no record of its commit"),
    ):
        warn = head_fresh(stack_repo, line)
        assert warn.returncode == 0 and f"FRESH=0 {why}" in warn.stdout, warn.stdout
        strict = head_fresh(stack_repo, line, OPS_REQUIRE_FRESH="1")
        assert strict.returncode == 1 and "refused" in strict.stderr, strict.stderr


def test_a_stack_started_from_another_tree_is_refused_by_default(stack_repo: Path) -> None:
    """A lane ran use cases against the stack of the main checkout (offset 0) and the run proved that tree's code, not
    the lane's. The stack answering must be the caller's own, so the refusal needs no OPS_REQUIRE_FRESH."""
    head = git(stack_repo, "rev-parse", "HEAD").strip()
    elsewhere = serve(stack_repo, stack_repo.parent / "elsewhere/ops-ai")
    out = head_fresh(stack_repo, f"{elsewhere} {head}\n")
    assert out.returncode == 1, (out.returncode, out.stdout, out.stderr)
    assert f"agents runs from {elsewhere}" in out.stdout
    assert "refused" in out.stderr and "OPS_INFRA=shared" in out.stderr and "OPS_PORT_OFFSET" in out.stderr, out.stderr


def test_a_box_run_in_its_use_case_tree_accepts_the_one_tree_that_owns_the_stack(stack_repo: Path) -> None:
    """On a box the use cases run in ~/uc against the stack started from ~/ops-ai, so the stack always looks foreign.
    sprite-lane.sh names that one tree in OPS_STACK_TREE; any other tree, and a Mac run with it unset, stay refused."""
    head = git(stack_repo, "rev-parse", "HEAD").strip()
    box = serve(stack_repo, stack_repo.parent / "srv/box/ops-ai")
    ok = head_fresh(stack_repo, f"{box} {head}\n", OPS_STACK_TREE=str(box))
    assert ok.returncode == 0, (ok.stdout, ok.stderr)
    elsewhere = serve(stack_repo, stack_repo.parent / "elsewhere/ops-ai")
    other = head_fresh(stack_repo, f"{elsewhere} {head}\n", OPS_STACK_TREE=str(box))
    assert other.returncode == 1 and "refused" in other.stderr, other.stderr


def test_no_running_stack_is_quiet(tmp_path: Path) -> None:
    repo = tmp_path / "bare"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts/stack.sh", repo / "scripts/stack.sh")
    git(tmp_path, "init", "-q", str(repo))
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "OPS_REQUIRE_FRESH": "1"}
    out = subprocess.run(
        ["bash", "scripts/stack.sh", "head-fresh"], cwd=repo, env=env, capture_output=True, text=True, check=False
    )
    assert out.returncode == 0 and out.stdout == "" and out.stderr == "", (out.stdout, out.stderr)


def test_use_case_and_walk_targets_check_the_stack_first() -> None:
    goals = (
        ["usecase-test"],
        ["usecase-run", "UC=uc-1"],
        ["usecase-batch", "UCS=uc-1"],
        ["agent-ui-walk", "ROUTES=/x"],
    )
    for goal in goals:
        dry = make(ROOT, "-n", *goal).stdout
        assert "stack.sh head-fresh" in dry, (goal, dry)
    assert "head-fresh" not in make(ROOT, "-n", "usecase-test", "ENV=staging").stdout


def test_a_docker_that_never_starts_the_disk_check_container_is_cut_off_and_its_container_removed(
    tmp_path: Path,
) -> None:
    """`make up` runs docker_disk; a wedged Docker Desktop never returned from `docker run`."""
    fake = tmp_path / "docker"
    log = tmp_path / "calls.log"
    fake.write_text(
        "#!/bin/sh\n"
        'echo "$@" >> "$LOG"\n'
        'case "$1" in\n'
        "  run) exec sleep 30 ;;\n"
        # Another run's container is listed only when the filter names no pid.
        '  ps) case "$*" in\n'
        "    *label=ops.harness.owner=[0-9]*) echo cid-mine ;;\n"
        "    *) echo cid-mine; echo cid-other ;;\n"
        "  esac ;;\n"
        "esac\n"
    )
    fake.chmod(0o755)
    # macOS scans a script the first time it runs (up to 8 s under load), and the 1 s alarm below starts before that
    # scan ends, so the fake docker never logged `run`. One run here, logged to nowhere, keeps the scan outside it.
    subprocess.run([str(fake)], env={**CLEAN, "LOG": os.devnull}, check=True)
    text = (ROOT / "scripts/stack.sh").read_text()
    body = text[text.index("docker_bounded()") : text.index("# The background processes each service reports")]
    done = subprocess.run(
        ["bash", "-c", f"{body}\ndocker_disk"],
        env={**CLEAN, "PATH": f"{tmp_path}:{os.environ['PATH']}", "LOG": str(log), "OPS_DOCKER_TIMEOUT_S": "1"},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    calls = log.read_text()
    assert "Docker did not start a container within 1 s" in done.stderr
    assert "--label ops.harness.owner=" in calls
    assert "rm -f cid-mine" in calls and "cid-other" not in calls.split("rm -f", 1)[1]


class Gateway(NamedTuple):
    repo: Path
    env: dict[str, str]
    log: Path

    def calls(self) -> str:
        return self.log.read_text() if self.log.exists() else ""


def stub(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


@pytest.fixture
def gateway(tmp_path: Path) -> Gateway:
    """The make files in a throwaway repository whose commit scripts and gateway hub are stubs that log each call, so a
    test can tell that a recipe ran, and with which values, without committing or pushing anything."""
    repo = checkout(tmp_path / "repo")
    (repo / "a.txt").write_text("a\n")
    log = tmp_path / "calls.log"
    paths = (
        """{ printf 'commit-paths message=<%s>\\n' "$(cat "$1")"; shift; printf 'commit-paths path=<%s>\\n' "$@"; }"""
    )
    stub(repo / "scripts/commit-paths.sh", paths + ' >> "$STUB_LOG"\n')
    patch = """printf 'commit-patch message=<%s> patch=<%s>\\n' "$(cat "$1")" "$2" >> "$STUB_LOG"\n"""
    stub(repo / "scripts/commit-patch.sh", patch)
    hub = tmp_path / "hub"
    stub(hub / "scripts/gateway/gw.sh", """printf 'gw %s\\n' "$*" >> "$STUB_LOG"\n""")
    stub(hub / "scripts/pm/pr-ship.sh", """printf 'pr-ship %s\\n' "$*" >> "$STUB_LOG"\n""")
    return Gateway(repo, {"GW_HUB": str(hub), "STUB_LOG": str(log)}, log)


@pytest.mark.parametrize(
    "field",
    ["msg-quote", "msg-backtick", "msg-make-shell", "files-quote"],
)
def test_a_crafted_commit_message_or_file_list_runs_nothing(tmp_path: Path, gateway: Gateway, field: str) -> None:
    """`make commit` takes MSG and FILES from whoever calls it; make pastes `$(MSG)` and `$(FILES)` into the shell
    text of the argument checks, so a quote, a backtick or `$(shell …)` in either value ran as a command. The recipe
    must also be reached (the commit script is called): a make that stops before any recipe passes this vacuously."""
    marker = tmp_path / "pwned"
    crafted = {
        "msg-quote": {"MSG": f'x"; touch {marker}; "', "FILES": "a.txt"},
        "msg-backtick": {"MSG": f"x`touch {marker}`", "FILES": "a.txt"},
        "msg-make-shell": {"MSG": f"x$(shell touch {marker})", "FILES": "a.txt"},
        "files-quote": {"MSG": "test(ci): a message", "FILES": f'a.txt"; touch {marker}; "'},
    }[field]
    done = make(gateway.repo, "commit", env={**gateway.env, **crafted, "NOFIX": "1"})
    assert not marker.exists(), f"{field}: the value ran as a command"
    assert "commit-paths message=<" in gateway.calls(), f"{field}: the recipe never ran: {done.stderr.strip()}"


@pytest.mark.parametrize("field", ["msg", "files"])
def test_a_make_function_in_a_command_line_value_runs_nothing(tmp_path: Path, gateway: Gateway, field: str) -> None:
    """`make commit 'MSG=x$(shell …)'` puts a make function in a command-line variable. Make expands such a value
    when it builds the recipe's environment, so the function ran whatever the recipe says. The crafted-value test above
    passes the same values through the environment, where make leaves them as text. The recipe must also be reached."""
    marker = tmp_path / "pwned"
    values = {"MSG": "test(ci): a message", "FILES": "a.txt"}
    values[field.upper()] += f"$(shell touch {marker})"
    done = make(gateway.repo, "commit", *(f"{k}={v}" for k, v in values.items()), "NOFIX=1", env=gateway.env)
    assert not marker.exists(), f"{field}: the make function in the command-line value ran"
    assert "commit-paths message=<" in gateway.calls(), f"{field}: the recipe never ran: {done.stderr.strip()}"


@pytest.mark.parametrize(
    ("target", "args", "ran"),
    [
        (
            "commit-hunks",
            ["PATCH=mine.patch", "MSG=docs(x): add a row"],
            "commit-patch message=<docs(x): add a row> patch=<mine.patch>",
        ),
        ("whats-mine", ["FILES=a.txt"], None),
    ],
    ids=["commit-hunks", "whats-mine"],
)
def test_the_git_targets_run_their_recipe_under_the_make_on_path(
    gateway: Gateway, target: str, args: list[str], ran: str | None
) -> None:
    """GNU Make 3.81, the stock /usr/bin/make on macOS, reads `target: export VARS` as a rule whose prerequisites are
    named `export` and the variables, and stops with "No rule to make target `export'", so the target does nothing.
    `make commit` has the same line; the crafted-value test above requires its recipe to run."""
    done = make(gateway.repo, target, *args, env=gateway.env)
    assert done.returncode == 0, f"make {target} stopped: {done.stderr.strip()}"
    if ran:
        assert ran in gateway.calls(), gateway.calls()
    else:
        assert "?? a.txt" in done.stdout, done.stdout


@pytest.mark.parametrize(
    "args",
    [
        ["push"],
        ["pr-ship", "PR=1"],
        ["commit", "FILES=a.txt", "MSG=test(ci): a message", "NOFIX=1"],
        ["commit-hunks", "PATCH=mine.patch", "MSG=docs(x): add a row"],
    ],
    ids=["push", "pr-ship", "commit", "commit-hunks"],
)
def test_a_bash_a_target_starts_does_not_run_the_callers_bash_env_file(
    tmp_path: Path, gateway: Gateway, args: list[str]
) -> None:
    """`make push BASH_ENV=f` exports BASH_ENV to the recipe, and a `bash script` that is not started as
    `env -u BASH_ENV -u ENV bash script` runs f before the script, with the caller's rights and ahead of any check the
    script makes (gw.sh unsets BASH_ENV only after bash has read it). The recipe must also be reached."""
    marker = tmp_path / "bash-env-ran"
    hook = tmp_path / "bash-env.sh"
    hook.write_text(f'echo "$0" >> {marker}\n')
    done = make(gateway.repo, *args, f"BASH_ENV={hook}", env=gateway.env)
    ran = marker.read_text().split() if marker.exists() else []
    assert not ran, f"make {args[0]}: BASH_ENV ran before {[Path(r).name for r in ran]}"
    assert gateway.calls(), f"make {args[0]}: the recipe never ran: {done.stderr.strip()}"


@pytest.mark.parametrize(
    ("target", "name", "script"),
    [
        ("requeue", "PR", "scripts/requeue.sh"),
        ("update-from-diff", "FILE", "scripts/update_from_diff.sh"),
        ("mssql-remote-sweep", "HOURS", "deploy/database/mssql_remote.sh"),
    ],
    ids=["requeue-PR", "update-from-diff-FILE", "mssql-remote-sweep-HOURS"],
)
def test_a_shell_substitution_in_a_name_other_targets_paste_into_their_recipe_runs_nothing(
    tmp_path: Path, gateway: Gateway, target: str, name: str, script: str
) -> None:
    """git.mk and gateway.mk keep PR, FILE and HOURS literal text for the git and gateway targets. Every other target
    that pastes `$(PR)`, `$(FILE)` or `$(HOURS)` into its recipe then hands sh the caller's text, so a `$(touch m)` in
    the value ran there; make drops it as an unset variable when the name is not kept literal. Both ways a value
    arrives are tried. The script must also be reached: a make that stops before the recipe passes this vacuously."""
    stub(gateway.repo / script, f'echo "{Path(script).name} $*" >> "$STUB_LOG"\n')
    ran: list[str] = []
    unreached: list[str] = []
    for how in ("command-line", "environment"):
        marker = tmp_path / f"pwned-{how}"
        value = f"1$(touch {marker})"
        gateway.log.write_text("")
        if how == "command-line":
            done = make(gateway.repo, target, f"{name}={value}", "TO=v1", env=gateway.env)
        else:
            done = make(gateway.repo, target, "TO=v1", env={**gateway.env, name: value})
        if marker.exists():
            ran.append(how)
        if Path(script).name not in gateway.calls():
            unreached.append(f"{how}: {done.stderr.strip()}")
    assert not ran, f"make {target} {name}: the substitution ran as a command when given on the {ran}"
    assert not unreached, f"make {target}: the script was never called: {unreached}"


@pytest.mark.parametrize(("target", "name"), [("pr-open", "TITLE"), ("push", "DRY")], ids=["pr-open-TITLE", "push-DRY"])
def test_the_gateway_targets_hand_the_hub_a_make_function_in_their_input_as_text(
    tmp_path: Path, gateway: Gateway, target: str, name: str
) -> None:
    """Make expands a command-line variable when it builds the recipe's environment, so a make function in the value of
    TITLE or DRY ran unless the name is kept literal. Keeping every name literal for the whole make run is what puts a
    substitution into the recipes that paste PR, FILE and HOURS; this holds the other side: the gateway targets still
    receive the value through the environment, as the text it was."""
    stub(Path(gateway.env["GW_HUB"]) / "scripts/gateway/gw.sh", f"""printf 'got=<%s>\\n' "${name}" >> "$STUB_LOG"\n""")
    for how in ("command-line", "environment"):
        marker = tmp_path / f"pwned-{how}"
        value = f"x $(shell touch {marker}) y"
        gateway.log.write_text("")
        if how == "command-line":
            make(gateway.repo, target, f"{name}={value}", env=gateway.env)
        else:
            make(gateway.repo, target, env={**gateway.env, name: value})
        assert not marker.exists(), f"make {target} {name} from the {how}: the make function ran"
        assert gateway.calls() == f"got=<{value}>\n", f"make {target} from the {how}: {gateway.calls()!r}"


def test_a_stopped_loop_beside_a_running_one_says_a_killed_server_shows_for_an_hour(stack_health: Health) -> None:
    """After a box restart health read "stopped 3 s ago" for up to an hour and nothing said why."""
    note = "a server that was killed shows for up to an hour, the new one is running"
    now = int(time.time())
    fresh_beat = f'{{"key":"document_jobs","state":"stopped","lastRunAt":{now}}}'
    silent = '{"key":"document_jobs","state":"stopped","lastRunAt":1}'
    assert note in stack_health(FAKE_LOOPS=fresh_beat).stdout
    assert note not in stack_health(FAKE_LOOPS=silent).stdout


def test_a_killed_document_server_replaced_by_a_beating_one_does_not_fail_health(stack_health: Health) -> None:
    """`make up` ended red for up to an hour after documents-service was killed, on the row whose own note says the new
    server runs. Any other late or stopped row, beside that one too, is a loop that does not run."""

    def row(key: str = "document_jobs", state: str = "stopped", ran: int | None = None, error: str = "") -> str:
        beat = int(time.time()) if ran is None else ran
        return json.dumps({"key": key, "state": state, "lastRunAt": beat, "lastError": error or None})

    killed = stack_health(FAKE_LOOPS=row())
    assert killed.returncode == 0 and "the new one is running" in killed.stdout, killed.stdout
    for name, loops in {
        "no server beats": row(ran=1),
        "one server that hung, stopped after 50 seconds": row(ran=int(time.time()) - 52),
        "the new server's last pass failed": row(error="OSError"),
        "late, not stopped": row(state="late"),
        "another loop, stopped": row(key="memory_cleanup"),
        "another loop is late beside it": f"{row()},{row(key='memory_cleanup', state='late', ran=1)}",
    }.items():
        assert stack_health(FAKE_LOOPS=loops).returncode == 1, name


def test_a_commit_asks_the_gateway_for_nothing_once_it_is_made(gateway: Gateway) -> None:
    env = {**gateway.env, "MSG": "test(ci): a message", "FILES": "a.txt", "NOFIX": "1"}
    done = make(gateway.repo, "commit", env=env)
    calls = gateway.calls()
    assert done.returncode == 0 and "commit-paths message=<" in calls and "gw " not in calls, (calls, done.stderr)


def test_the_sample_markers_of_a_database_that_is_not_the_stacks_own_carry_its_name(tmp_path: Path) -> None:
    url = "OPS_DATABASE_URL=postgresql+asyncpg://ops:ops@localhost:5477/other?ssl=disable"
    out = make(ROOT, "sample-install", "MAKE=true", f"OPS_RUN_DIR={tmp_path}", url)
    assert out.returncode == 0, out.stdout + out.stderr
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["sample-library.installed.other", "sample-team.installed.other"], names


def test_reset_db_removes_the_sample_markers_of_the_database_it_wipes(tmp_path: Path) -> None:
    url = "OPS_DATABASE_URL=postgresql+asyncpg://ops:ops@localhost:5477/other?ssl=disable"
    out = make(ROOT, "-n", "reset-db", "CONFIRM=yes", "MAKE=true", f"OPS_RUN_DIR={tmp_path}", url)
    removed = f'rm -f "{tmp_path}/sample-team.installed.other" "{tmp_path}/sample-library.installed.other"'
    assert out.returncode == 0 and removed in out.stdout, out.stdout + out.stderr
