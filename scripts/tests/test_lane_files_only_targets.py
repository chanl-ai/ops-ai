"""Every make target that would start a stack, a use case or a test database refuses in a files-only lane tree."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ("uv", "pnpm", "docker", "node", "npx", "npm")


def test_use_case_runs_batches_uc_db_up_and_test_refuse_and_name_the_box_command(tmp_path: Path) -> None:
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
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OPS_", "PYTEST"))}
    env["PATH"] = f"{bin_dir}{os.pathsep}/usr/bin:/bin:/usr/sbin:/sbin"
    wanted = {
        "usecase-run UC=uc-1": "box-uc",
        "usecase-batch UCS=uc-1": "box-uc",
        "usecase-watch UC=uc-1": "box-uc",
        "uc UC=uc-1": "box-uc",
        "db-up": "box-commit",
        "test PKG=packages/x": "box-commit",
    }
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
    assert not calls.exists(), calls.read_text()
