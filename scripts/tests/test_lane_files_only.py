"""scripts/lane.sh with FILES_ONLY=1: a tree for a builder that edits on the Mac and runs everything on a lane box. It
has the branch and the files and nothing installed, and it counts in the same cap of lane trees as any other."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from test_lane_ready import setup

ROOT = Path(__file__).resolve().parents[2]


def lane(main: Path, env: dict[str, str], name: str, branch: str) -> subprocess.CompletedProcess[str]:
    cmd = ["bash", str(main / "scripts" / "lane.sh"), name, branch]
    return subprocess.run(cmd, cwd=main, env={**env, "FILES_ONLY": "1"}, capture_output=True, text=True, check=False)


def test_a_files_only_lane_has_the_branch_and_no_installs_and_counts_toward_the_cap(tmp_path: Path) -> None:
    main, env = setup(tmp_path, 0)
    gate = tmp_path / "plat" / "scripts" / "pm" / "lane-gate.py"
    gate.write_text("print('ci')\nprint('models')\n")
    first = lane(main, {**env, "LANE_CAP": "1"}, "ci", "fix/ci-a")
    tree = tmp_path / "wt" / "ci"
    assert first.returncode == 0, first.stdout + first.stderr
    branch = subprocess.run(
        ["git", "-C", str(tree), "branch", "--show-current"], capture_output=True, text=True, check=True
    )
    assert branch.stdout.strip() == "fix/ci-a"
    # The stand-in uv and pnpm leave .venv and node_modules when they run, so their absence is the proof they did not.
    assert not (tree / ".venv").exists() and not (tree / "node_modules").exists(), list(tree.iterdir())
    git_dir = Path(
        subprocess.run(
            ["git", "-C", str(tree), "rev-parse", "--absolute-git-dir"], capture_output=True, text=True, check=True
        ).stdout.strip()
    )
    assert (git_dir / "lane-files-only").exists()
    second = lane(main, {**env, "LANE_CAP": "1"}, "models", "fix/models-b")
    assert second.returncode != 0 and "limit 1" in second.stdout + second.stderr, second.stdout + second.stderr
    assert not (tmp_path / "wt" / "models").exists()


# Tools that a stack, a preview or a use case would need. Every one logs its call and fails, so an unguarded target
# stops at its first one instead of starting anything on the machine running the test.
TOOLS = ("uv", "pnpm", "docker", "node", "npx", "npm")


def test_up_wt_and_usecase_test_in_a_files_only_tree_refuse_and_name_the_box_command(tmp_path: Path) -> None:
    tree, bin_dir, calls = tmp_path / "tree", tmp_path / "bin", tmp_path / "calls"
    tree.mkdir()
    bin_dir.mkdir()
    for name in ("Makefile", "make", "scripts"):
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, tree / name, ignore=shutil.ignore_patterns("tests", "__pycache__", ".venv"))
        else:
            shutil.copy(src, tree / name)
    subprocess.run(["git", "init", "-q", str(tree)], check=True)
    (tree / ".git" / "lane-files-only").write_text("")
    for tool in TOOLS:
        (bin_dir / tool).write_text(f'#!/bin/sh\necho "{tool} $*" >> "{calls}"\nexit 99\n')
        (bin_dir / tool).chmod(0o755)
    # make/env.mk refuses `up` under a test runner, which would hide the refusal under test.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OPS_", "PYTEST"))}
    env["PATH"] = f"{bin_dir}{os.pathsep}/usr/bin:/bin:/usr/sbin:/sbin"
    wanted = {"up": "box-dev", "wt BRANCH=feat/x": "box-dev", "usecase-test UC=uc-1": "box-uc"}
    wrong = {}
    for target, command in wanted.items():
        out = subprocess.run(
            ["make", "-C", str(tree), *target.split()],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        said = out.stdout + out.stderr
        if out.returncode == 0 or command not in said:
            wrong[target] = (out.returncode, said[-300:])
    assert not wrong, wrong
    assert not calls.exists(), calls.read_text()  # refused before any install or stack tool ran
