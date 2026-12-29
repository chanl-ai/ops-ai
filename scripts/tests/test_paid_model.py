"""A local stack calls a paid model only when one is asked for by name: a key in the environment is not asking. Read
from make's own dry run, so nothing starts and no call is made."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# A made-up value: nothing here reaches a provider.
KEY = "sk-made-up-for-this-test"


def dry_run(*args: str) -> str:
    # The caller's stack settings and make flags stay out, and the mark that stops a test running a stack target:
    # a dry run runs none.
    drop = ("DEMO_", "OPS_", "STACK_", "MAKE", "MFLAGS", "PYTEST_CURRENT_TEST")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)} | {"OPENAI_API_KEY": KEY}
    for env_file in (ROOT / ".env", ROOT / ".devcontainer" / ".env.local"):
        if env_file.is_file() and re.search(r"^DEMO_\w*MODEL=", env_file.read_text(), re.M):
            pytest.skip(f"this checkout's {env_file.name} names a model")
    command = ["make", "-n", "--no-print-directory", *args]
    done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr[-600:]
    return done.stdout


def pointed(output: str) -> list[tuple[str, str]]:
    """(alias, model) for each call of scripts/demo_model.py, however the recipe passes them."""
    calls = re.findall(r"(?:ALIAS=(\S+) )?MODEL=(\S+?) (?:VIA=\S* )?uv run [^&;|]*demo_model\.py", output)
    return [(alias or "default", model.strip("'")) for alias, model in calls]


def test_a_key_alone_leaves_every_alias_on_the_scripted_model() -> None:
    calls = pointed(dry_run("up"))
    assert {"default", "bank-standard", "extract"} <= {alias for alias, _ in calls}, calls
    assert [c for c in calls if c[1] != "fake"] == []


def test_a_model_named_on_purpose_is_used_and_up_says_which_aliases_are_paid() -> None:
    up = dry_run("up", "DEMO_MODEL=gpt-5.4-mini")
    assert ("default", "gpt-5.4-mini") in pointed(up)
    said = next(line for line in up.splitlines() if "demo_model.py --paid" in line)
    for alias in ("default", "guardrail-check", "gpt-5.5", "memory-extract", "extract"):
        assert alias in said, said
    assert "--paid" not in dry_run("up")


@pytest.mark.parametrize(
    "args",
    [
        ("DEMO_MODEL=fake  ",),
        ('DEMO_MODEL="fake"',),
        ("DEMO_MODEL='fake'",),
        ("DEMO_MODEL=",),
        ("DEMO_FAST_MODEL=gpt-4.1-mini", "DEMO_CHAT_MODEL=gpt-5.5"),
    ],
)
def test_a_scripted_run_takes_no_paid_model_from_a_blank_or_from_the_other_two_names(args: tuple[str, ...]) -> None:
    calls = pointed(dry_run("up", *args))
    assert calls and [c for c in calls if c[1] != "fake"] == []


def test_up_refuses_a_missing_key_before_it_touches_the_stack_and_starts_the_worker_last() -> None:
    up = dry_run("up", "DEMO_MODEL=gpt-5.4-mini")
    assert up.index("--need-key") < up.index("stop-stale")
    assert up.index("start worker") > up.rindex("ALIAS=extract")
    # This run's key is saved once, before the first alias moves; the alias steps are told it is there.
    assert up.index("demo_model.py --key 'gpt-5.4-mini'") < up.index("MODEL='gpt-5.4-mini' uv run")
    assert "KEY_IS_SET=1" in up
    assert "--need-key" not in dry_run("up")


def test_a_blank_fast_or_chat_name_beside_a_named_model_takes_its_default() -> None:
    calls = dict(pointed(dry_run("up", "DEMO_MODEL=gpt-5.4-mini", "DEMO_FAST_MODEL=  ", "DEMO_CHAT_MODEL=")))
    assert (calls["guardrail-check"], calls["gpt-5.5"]) == ("gpt-4.1-mini", "gpt-5.4-nano"), calls


@pytest.mark.parametrize("args", [(), ("DEMO_MODEL=gpt-5.4-mini",)])
def test_up_ends_by_saying_what_may_be_paid(args: tuple[str, ...]) -> None:
    up = dry_run("up", *args)
    report, check = [line for line in up.splitlines() if not line.lstrip().startswith("#")][-2:]
    assert re.search(r"^uv run .*demo_model\.py --report", report), report
    assert re.search(r"^uv run .*model_check\.py --warn$", check), check
    assert "REPORT_AT_END=1" in up and "RUN_ALIASES=" in up


def test_up_checks_all_three_named_models_before_it_touches_the_stack() -> None:
    up = dry_run("up", "DEMO_MODEL=gpt-5.4-mini", "DEMO_FAST_MODEL=gpt-4.1-nano")
    assert "--need-key 'gpt-5.4-mini' 'gpt-4.1-nano' 'gpt-5.4-nano'" in up, up[:900]


@pytest.mark.parametrize("args", [(), ("DEMO_MODEL=gpt-5.4-mini",)])
def test_up_still_says_what_may_be_paid_when_an_alias_or_the_worker_fails(args: tuple[str, ...]) -> None:
    up = dry_run("up", *args)
    aliases = up[up.index("KEEP_ADMIN_CHOICE=1 REPORT_AT_END=1") : up.index("start worker")]
    worker = next(line for line in up.splitlines() if "start worker" in line)
    assert "demo_model.py --report" in aliases and "demo_model.py --report" in worker, up[-900:]
    assert "model_check.py --warn" in aliases and "model_check.py --warn" in worker, up[-900:]


@pytest.mark.parametrize(
    "step",
    [
        "dev_admin.py",
        "stop-stale",
        "does not match this checkout",
        "a migration failed",
        "up --no-worker",
        "plugins-check",
        "dev_egress.py",
        "dev_mailbox_secrets.py",
        "--paid",
    ],
)
def test_every_step_that_can_stop_up_says_what_may_be_paid_first(step: str) -> None:
    lines = dry_run("up", "DEMO_MODEL=gpt-5.4-mini").splitlines()
    found = [line for line in lines if step in line and not line.lstrip().startswith("#")]
    # The last such line is `up`'s own; an earlier one is a prerequisite's. Both stops of old processes are `up`'s.
    own = found if step == "stop-stale" else found[-1:]
    assert own and all("demo_model.py --report" in line for line in own), found or lines[-20:]


@pytest.mark.parametrize(("args", "env"), [(["--paid", "default"], {}), ([], {"ALIAS": "builder", "MODEL": "fake"})])
def test_a_stack_that_is_down_is_named_in_one_line(args: list[str], env: dict[str, str], tmp_path: Path) -> None:
    (tmp_path / "dev-admin.env").write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=admin@ops.example\n")
    # Port 1 answers nothing, so no service of a running stack is asked.
    env |= {"OPS_RUN_DIR": str(tmp_path), "OPS_PLATFORM_URL": "http://127.0.0.1:1", "PATH": os.environ["PATH"]}
    command = [sys.executable, str(ROOT / "scripts/demo_model.py"), *args]
    done = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 1 and done.stderr.count("\n") == 1, done.stderr[-600:]
    assert "does not answer" in done.stderr and "make health" in done.stderr, done.stderr


def test_an_error_nobody_planned_for_is_told_without_its_own_words(tmp_path: Path) -> None:
    (tmp_path / "dev-admin.env").write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=admin@ops.example\n")
    env = {"OPS_RUN_DIR": str(tmp_path), "OPS_PLATFORM_URL": "http://ana:made-up@127.0.0.1:made-up", "MODEL": "fake"}
    command = [sys.executable, str(ROOT / "scripts/demo_model.py")]
    done = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 1 and done.stderr.startswith("demo-model: stopped by "), done.returncode
    assert done.stderr.count("\n") == 1 and "made-up" not in done.stdout + done.stderr


def test_a_model_name_reaches_the_scripts_as_one_word() -> None:
    """`make sample-team` too; a name is what a person typed or what their env file holds."""
    named = [f"{name}=made;up-{name}" for name in ("DEMO_MODEL", "DEMO_FAST_MODEL", "DEMO_CHAT_MODEL")]
    for target in ("up", "sample-team"):
        said = [line for line in dry_run(target, *named).splitlines() if "made;up" in line]
        assert said and all(line.count("made;up") == line.count("'made;up") for line in said), said


@pytest.mark.parametrize(
    ("own", "taken"), [((), True), (("OPENAI_API_BASE=https://gateway.example.test/v1",), False)], ids=["none", "own"]
)
def test_a_worktree_with_a_server_of_its_own_takes_no_key_from_the_main_checkout(
    own: tuple[str, ...], taken: bool, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={KEY}\n")
    args = ["OPENAI_API_KEY=", f"STACK_HOME={tmp_path}", f"ROOT={ROOT}", *own]
    show = 'include make/env.mk\nshow:\n\t@echo "$(if $(strip $(OPENAI_API_KEY)),taken,none)"\n'
    done = subprocess.run(
        ["make", "-f", "-", "show", *args[1:]], cwd=ROOT, input=show, capture_output=True, text=True, check=False,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
    )  # fmt: skip
    assert done.stdout.split()[-1:] == ["taken" if taken else "none"], done.stdout + done.stderr
