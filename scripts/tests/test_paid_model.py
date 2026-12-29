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


@pytest.fixture(scope="module")
def checkout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """This checkout without the env files a person keeps in it."""
    root = tmp_path_factory.mktemp("checkout")
    for name in ("Makefile", "make", "scripts", "services", "packages", "deploy", "pyproject.toml"):
        (root / name).symlink_to(ROOT / name)
    return root


def dry_run(root: Path, *args: str) -> str:
    # The caller's stack settings and make flags stay out, and the mark that stops a test running a stack target:
    # a dry run runs none.
    drop = ("DEMO_", "OPS_", "STACK_", "MAKE", "MFLAGS", "PYTEST_CURRENT_TEST", "OPENAI_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)} | {"OPENAI_API_KEY": KEY}
    command = ["make", "-n", "--no-print-directory", *args]
    done = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr[-600:]
    return done.stdout


def pointed(output: str) -> dict[str, str]:
    """The model for each alias scripts/demo_model.py is called with, however the recipe passes them."""
    calls = re.findall(r"(?:ALIAS=(\S+) )?MODEL='(\S+?)' (?:VIA=\S* )?uv run [^&;|]*demo_model\.py", output)
    calls += re.findall(r"(ALIAS=\S+) MODEL=(fake) uv run [^&;|]*demo_model\.py", output)
    return {alias.removeprefix("ALIAS=") or "default": model for alias, model in calls}


MINI, FAST, CHAT = "gpt-5.4-mini", "gpt-4.1-mini", "gpt-5.4-nano"
SCRIPTED = dict.fromkeys(
    ("default", "guardrail-check", "gpt-5.5", "memory-extract", "extract", "bank-standard"), "fake"
)
PAID = {"default": MINI, "guardrail-check": FAST, "gpt-5.5": CHAT, "memory-extract": FAST, "extract": MINI}


@pytest.mark.parametrize(
    ("args", "then"),
    [
        ((), SCRIPTED),
        (("DEMO_MODEL=fake  ",), SCRIPTED),
        (('DEMO_MODEL="fake"',), SCRIPTED),
        (("DEMO_MODEL='fake'",), SCRIPTED),
        (("DEMO_MODEL=",), SCRIPTED),
        ((f"DEMO_FAST_MODEL={FAST}", "DEMO_CHAT_MODEL=gpt-5.5"), SCRIPTED),
        ((f"DEMO_MODEL={MINI}",), PAID),
        ((f"DEMO_MODEL={MINI}", "DEMO_FAST_MODEL=  ", "DEMO_CHAT_MODEL="), PAID),
        ((f"DEMO_MODEL={MINI}", "DEMO_CHAT_MODEL=fake"), PAID | {"gpt-5.5": "fake"}),
        ((f"DEMO_MODEL={MINI}", "DEMO_FAST_MODEL=fake"), PAID | {"guardrail-check": "fake", "memory-extract": "fake"}),
    ],
)
def test_up_points_each_alias_at_the_fake_unless_a_model_is_named(
    checkout: Path, args: tuple[str, ...], then: dict[str, str]
) -> None:
    up = dry_run(checkout, "up", *args)
    assert pointed(up) == then
    # The aliases the script is told go together: all of them, or those on a named model.
    together = {alias for alias, model in then.items() if then == SCRIPTED or model != "fake"}
    run = re.search(r'RUN_ALIASES="([^"]*)"', up)
    assert run and set(run[1].split()) == together, run
    assert ("--need-key" in up, "--paid" in up) == (then != SCRIPTED,) * 2


def test_up_tries_the_named_models_before_it_touches_the_stack(checkout: Path) -> None:
    up = dry_run(checkout, "up", f"DEMO_MODEL={MINI}", "DEMO_FAST_MODEL=gpt-4.1-nano")
    assert up.index(f"--need-key '{MINI}' 'gpt-4.1-nano' '{CHAT}'") < up.index("stop-stale")
    # This run's key is saved once, before the first alias moves; the alias steps are told it is there.
    assert up.index(f"demo_model.py --key '{MINI}'") < up.index(f"MODEL='{MINI}' uv run") and "KEY_IS_SET=1" in up
    assert up.index("start worker") > up.rindex("ALIAS=extract")
    paid = next(line for line in up.splitlines() if "demo_model.py --paid" in line)
    assert all(alias in paid for alias in PAID), paid
    # A name reaches the scripts as the one word a person typed or their env file holds.
    named = [f"{name}=made;up-{name}" for name in ("DEMO_MODEL", "DEMO_FAST_MODEL", "DEMO_CHAT_MODEL")]
    for target in ("up", "sample-team"):
        said = [line for line in dry_run(checkout, target, *named).splitlines() if "made;up" in line]
        assert said and all(line.count("made;up") == line.count("'made;up") for line in said), said


REPORT, CHECK = "demo_model.py --report", "model_check.py --warn"
STOPS = (
    "dev_admin.py",
    "stop-stale",
    "does not match this checkout",
    "a migration failed",
    "up --no-worker",
    "plugins-check",
    "dev_egress.py",
    "dev_mailbox_secrets.py",
    "KEEP_ADMIN_CHOICE=1",
    "start worker",
)


@pytest.mark.parametrize("args", [(), (f"DEMO_MODEL={MINI}",)], ids=["scripted", "paid"])
def test_up_says_what_may_be_paid_at_its_end_and_at_every_step_that_stops_it(
    checkout: Path, args: tuple[str, ...]
) -> None:
    # A recipe line that goes on over several is one command.
    up = dry_run(checkout, "up", *args).replace("\\\n", " ")
    lines = [line for line in up.splitlines() if not line.lstrip().startswith("#")]
    assert re.search(rf"^uv run .*{re.escape(REPORT)}", lines[-2]), lines[-2]
    assert re.search(rf"^uv run .*{re.escape(CHECK)}$", lines[-1]), lines[-1]
    assert "REPORT_AT_END=1" in up
    for step in (*STOPS, *(["demo_model.py --paid"] if args else [])):
        # The last such line is `up`'s own, an earlier one a prerequisite's; both stops of old processes are `up`'s.
        found = [line for line in lines if step in line]
        own = found if step == "stop-stale" else found[-1:]
        assert own and all(REPORT in line for line in own), (step, found)
        if step in ("KEEP_ADMIN_CHOICE=1", "start worker", "demo_model.py --paid"):
            assert all(CHECK in line for line in own), (step, found)


@pytest.mark.parametrize(
    ("args", "env", "words"),
    [
        (["--paid", "default"], {}, ("does not answer", "make health")),
        ([], {"ALIAS": "builder", "MODEL": "fake"}, ("does not answer", "make health")),
        # An error nobody planned for: its own words can hold an address.
        ([], {"MODEL": "fake", "OPS_PLATFORM_URL": "http://ana:made-up@127.0.0.1:made-up"}, ("stopped by ",)),
    ],
    ids=["paid", "alias", "unplanned"],
)
def test_a_run_that_fails_ends_in_one_line_of_its_own(
    args: list[str], env: dict[str, str], words: tuple[str, ...], tmp_path: Path
) -> None:
    (tmp_path / "dev-admin.env").write_text("OPS_BOOTSTRAP_ADMIN_EMAIL=admin@ops.example\n")
    # Port 1 answers nothing, so no service of a running stack is asked.
    env = {"OPS_RUN_DIR": str(tmp_path), "OPS_PLATFORM_URL": "http://127.0.0.1:1", "PATH": os.environ["PATH"]} | env
    command = [sys.executable, str(ROOT / "scripts/demo_model.py"), *args]
    done = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 1 and done.stderr.count("\n") == 1, done.stderr[-600:]
    assert all(word in done.stderr for word in words) and "made-up" not in done.stdout + done.stderr


@pytest.mark.parametrize(
    ("own", "taken"), [((), True), (("OPENAI_API_BASE=https://gateway.example.test/v1",), False)], ids=["none", "own"]
)
def test_a_worktree_with_a_server_of_its_own_takes_no_key_from_the_main_checkout(
    checkout: Path, own: tuple[str, ...], taken: bool, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text(f"OPENAI_API_KEY={KEY}\n")
    args = ["OPENAI_API_KEY=", f"STACK_HOME={tmp_path}", f"ROOT={checkout}", *own]
    show = 'include make/env.mk\nshow:\n\t@echo "$(if $(strip $(OPENAI_API_KEY)),taken,none)"\n'
    done = subprocess.run(
        ["make", "-f", "-", "show", *args[1:]], cwd=checkout, input=show, capture_output=True, text=True, check=False,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
    )  # fmt: skip
    assert done.stdout.split()[-1:] == ["taken" if taken else "none"], done.stdout + done.stderr
