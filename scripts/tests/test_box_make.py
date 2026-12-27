"""make/box.mk hands what the caller typed to scripts/sprite-lane.sh as data, never as shell text."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAYLOAD = '/work" ; touch pwned ; echo "'


def run_make_box(tmp_path: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Runs a box target against a sprite-lane.sh that only writes down the arguments it got, one per line, and the
    flags it was handed in its environment (OPS_FLAGS, OPS_RISK_SOURCE) in tmp_path/env."""
    stub = tmp_path / "scripts" / "sprite-lane.sh"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(
        f'printf "%s\\n" "$@" > "{tmp_path / "args"}"\n'
        'printf "OPS_FLAGS=%s\\nOPS_RISK_SOURCE=%s\\n" "${OPS_FLAGS:-}" "${OPS_RISK_SOURCE:-}" '
        f'> "{tmp_path / "env"}"\n'
    )
    return subprocess.run(
        ["make", "-s", "-f", str(ROOT / "make" / "box.mk"), f"ROOT={tmp_path}", *args],
        cwd=tmp_path,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


def make_box(tmp_path: Path, *args: str, env: dict[str, str] | None = None) -> list[str]:
    """run_make_box for a target that must succeed; returns the arguments the box script got."""
    out = run_make_box(tmp_path, *args, env=env)
    assert out.returncode == 0, out.stdout + out.stderr
    return (tmp_path / "args").read_text().splitlines()


def test_a_quote_in_a_value_reaches_the_box_script_as_text_and_runs_nothing(tmp_path: Path) -> None:
    """ROUTES, AS, WIDTHS, UC and the rest were pasted into the recipe inside quotes, so a `"` in a value closed the
    quote and the rest ran in the caller's shell."""
    walked = make_box(tmp_path, "box-walk", "NAME=ops-ai-box-1", f"ROUTES={PAYLOAD}", f"AS={PAYLOAD}")
    assert walked == ["walk", "ops-ai-box-1", PAYLOAD, PAYLOAD, "1440,390"], walked
    ran = make_box(tmp_path, "box-usecases", "NAME=ops-ai-box-1", f"UC={PAYLOAD}", f"BRANCH={PAYLOAD}")
    assert ran == ["usecases", "ops-ai-box-1", PAYLOAD, PAYLOAD, ""], ran
    assert not (tmp_path / "pwned").exists()


def test_flags_typed_to_box_branch_and_box_walk_reach_the_box_script_as_text(tmp_path: Path) -> None:
    """FLAGS= and RISK_SOURCE= travel in OPS_FLAGS and OPS_RISK_SOURCE, the names the box writes into its .env, and the
    arguments of both verbs stay as they are. A quote or `;` in a value must not reach the caller's shell."""
    flags, source = 'risk_area" ; touch pwned ; echo "', "stored' ; touch pwned ; echo '"
    typed = (f"FLAGS={flags}", f"RISK_SOURCE={source}")
    branch = make_box(tmp_path, "box-branch", "NAME=ops-ai-box-1", "BRANCH=feat/x", *typed)
    assert branch == ["branch", "ops-ai-box-1", "feat/x"], branch
    assert (tmp_path / "env").read_text().splitlines() == [f"OPS_FLAGS={flags}", f"OPS_RISK_SOURCE={source}"]
    walked = make_box(tmp_path, "box-walk", "NAME=ops-ai-box-1", "ROUTES=/risk", *typed)
    assert walked == ["walk", "ops-ai-box-1", "/risk", "admin,member", "1440,390"], walked
    assert (tmp_path / "env").read_text().splitlines() == [f"OPS_FLAGS={flags}", f"OPS_RISK_SOURCE={source}"]
    assert not (tmp_path / "pwned").exists()


def test_flags_in_the_callers_environment_do_not_reach_the_box_when_none_are_typed(tmp_path: Path) -> None:
    """make/env.mk exports every key of the checkout's .env into the recipes, and .env.example names OPS_FLAGS. A
    developer's own flags would otherwise be written into the box's .env by any verb that sets up or walks the box:
    each one hands sprite-lane.sh the flags it was typed, or none."""
    ambient = {"OPS_FLAGS": "mcp_gateway", "OPS_RISK_SOURCE": "stored"}
    verbs = (
        ("box-up",),
        ("box-reset",),
        ("box-base",),
        ("box-branch", "BRANCH=feat/x"),
        ("box-walk", "ROUTES=/work"),
        ("box-usecases",),
    )
    leaked = {}
    for verb, *rest in verbs:
        make_box(tmp_path, verb, "NAME=ops-ai-box-1", *rest, env=ambient)
        flags = (tmp_path / "env").read_text().splitlines()
        if flags != ["OPS_FLAGS=", "OPS_RISK_SOURCE="]:
            leaked[verb] = flags
    assert not leaked, leaked


def test_a_make_function_typed_as_flags_runs_nothing_on_the_callers_machine(tmp_path: Path) -> None:
    """make expands a variable it exports into a recipe's environment, so `$(shell ...)` in a FLAGS= or RISK_SOURCE=
    value runs before the recipe, and before any check the box script makes, has a chance to refuse it. A value ends up
    refused or kept as text; the exit code is not asserted because either is right."""
    ran = {}
    for verb, *rest in (("box-branch", "BRANCH=feat/x"), ("box-walk", "ROUTES=/work")):
        for typed in ("FLAGS", "RISK_SOURCE"):
            marker = tmp_path / f"{verb}-{typed}"
            run_make_box(tmp_path, verb, "NAME=ops-ai-box-1", *rest, f"{typed}=a$(shell touch {marker})")
            if marker.exists():
                ran[f"{verb} {typed}"] = "the command in the value ran"
    assert not ran, ran


def test_the_new_box_targets_reach_their_verbs_with_the_box_name_and_typed_values_as_text(tmp_path: Path) -> None:
    """box-open, box-dev, box-sync, box-uc and box-commit are the verbs of the lane box workflow. Each hands the box
    script its verb and the box name first, a typed UC= or MSG= as one argument whatever quotes it holds, and refuses
    to start without NAME."""
    for target, verb in (("box-open", "open"), ("box-dev", "dev"), ("box-sync", "sync")):
        got = make_box(tmp_path, target, "NAME=ops-ai-box-2")
        assert got[:2] == [verb, "ops-ai-box-2"], (target, got)
    ran = make_box(tmp_path, "box-uc", "NAME=ops-ai-box-2", f"UC={PAYLOAD}")
    assert ran[:2] == ["uc", "ops-ai-box-2"] and PAYLOAD in ran, ran
    committed = make_box(tmp_path, "box-commit", "NAME=ops-ai-box-2", f"MSG={PAYLOAD}")
    assert committed[:2] == ["commit", "ops-ai-box-2"] and PAYLOAD in committed, committed
    for target in ("box-open", "box-dev", "box-sync", "box-uc", "box-commit"):
        bare = run_make_box(tmp_path, target)
        assert bare.returncode != 0 and "NAME" in bare.stdout + bare.stderr, (target, bare.stdout, bare.stderr)
    assert not (tmp_path / "pwned").exists()
