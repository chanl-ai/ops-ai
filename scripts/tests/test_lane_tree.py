"""scripts/lane.sh (`make lane`): one tree per item, named after its branch, under one cap of 6 open trees. A lane's
tree was reused for every later item, so its name went stale (the tree named knowledge held an access branch), and
the cap counted only trees the command made after 2026-12-08 and never scratch trees, so 35 trees stood open."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "lane.sh"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(cwd: Path, *args: str) -> str:
    env = {**os.environ, **GIT_ENV}
    return subprocess.run(["git", "-C", str(cwd), *args], env=env, capture_output=True, text=True, check=True).stdout


def setup(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A main checkout, stand-ins for uv, pnpm and the planning checkout's lane list, and the env lane.sh runs with."""
    main, bin_dir, plat = tmp_path / "main", tmp_path / "bin", tmp_path / "plat"
    subprocess.run(["git", "init", "-q", "-b", "develop", str(main)], check=True)
    git(main, "commit", "-q", "--allow-empty", "-m", "a")
    bin_dir.mkdir()
    for tool in ("uv", "pnpm"):
        (bin_dir / tool).write_text("#!/bin/sh\nmkdir -p .venv/bin node_modules\n")
        (bin_dir / tool).chmod(0o755)
    (plat / "scripts" / "pm").mkdir(parents=True)
    (plat / "scripts" / "pm" / "lane-gate.py").write_text("print('ci')\nprint('knowledge')\n")
    (plat / "config" / "pm").mkdir(parents=True)
    (plat / "config" / "pm" / "kept-trees.txt").write_text("# standing trees\nreview\nqa-check\nops-ai-gate\n")
    env = {
        **os.environ,
        **GIT_ENV,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "LANE_PLATFORM": str(plat),
        "LANE_BASE": "HEAD",
        "LANE_DIR": str(tmp_path / "wt"),
    }
    env.pop("LANE_CAP", None)
    return main, env


def lane(main: Path, env: dict[str, str], name: str, branch: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), name, branch], cwd=main, env=env, capture_output=True, text=True, check=False
    )


def trees(main: Path) -> list[str]:
    out = git(main, "worktree", "list", "--porcelain")
    return [line[9:] for line in out.splitlines() if line.startswith("worktree ")][1:]


def test_a_new_tree_is_named_after_its_branch(tmp_path: Path) -> None:
    main, env = setup(tmp_path)
    out = lane(main, env, "ci", "fix/ci-thing")
    assert out.returncode == 0, out.stdout + out.stderr
    tree = tmp_path / "wt" / "fix-ci-thing"
    assert git(tree, "branch", "--show-current").strip() == "fix/ci-thing"
    assert not (tmp_path / "wt" / "ci").exists()


def test_a_second_item_of_one_lane_gets_its_own_tree_and_the_first_is_untouched(tmp_path: Path) -> None:
    main, env = setup(tmp_path)
    assert lane(main, env, "ci", "fix/ci-one").returncode == 0
    out = lane(main, env, "ci", "fix/ci-two")
    assert out.returncode == 0, out.stdout + out.stderr
    assert git(tmp_path / "wt" / "fix-ci-one", "branch", "--show-current").strip() == "fix/ci-one"
    assert git(tmp_path / "wt" / "fix-ci-two", "branch", "--show-current").strip() == "fix/ci-two"


def test_a_branch_another_tree_holds_is_refused_naming_that_tree(tmp_path: Path) -> None:
    main, env = setup(tmp_path)
    git(main, "worktree", "add", "-q", "-b", "fix/ci-held", str(tmp_path / "elsewhere"), "HEAD")
    out = lane(main, env, "ci", "fix/ci-held")
    assert out.returncode != 0 and "elsewhere" in out.stdout + out.stderr, out.stdout + out.stderr
    assert not (tmp_path / "wt" / "fix-ci-held").exists()


def test_a_seventh_tree_is_refused_and_the_six_are_named_scratch_and_hand_made_trees_included(tmp_path: Path) -> None:
    main, env = setup(tmp_path)
    # Made by hand, with no lane marker, and two under throwaway folders: every one of them counts.
    made = [
        tmp_path / "scratchpad" / "s1",
        tmp_path / "x" / ".cl" / "tmp" / "s2",
        tmp_path / "hand1",
        tmp_path / "hand2",
    ]
    for i, path in enumerate(made):
        git(main, "worktree", "add", "-q", "-b", f"fix/ci-h{i}", str(path), "HEAD")
    assert lane(main, env, "ci", "fix/ci-five").returncode == 0
    assert lane(main, env, "ci", "fix/ci-six").returncode == 0
    out = lane(main, env, "ci", "fix/ci-seven")
    assert out.returncode != 0, out.stdout + out.stderr
    text = out.stdout + out.stderr
    assert "limit 6" in text and all(str(p.name) in text for p in made) and "fix-ci-six" in text, text
    assert not (tmp_path / "wt" / "fix-ci-seven").exists()
    assert len(trees(main)) == 6


def test_the_kept_trees_and_the_queue_gate_copy_do_not_count(tmp_path: Path) -> None:
    main, env = setup(tmp_path)
    git(main, "worktree", "add", "-q", "--detach", str(tmp_path / "review"), "HEAD")
    git(main, "worktree", "add", "-q", "--detach", str(tmp_path / "wt" / "qa-check"), "HEAD")
    git(main, "worktree", "add", "-q", "--detach", str(tmp_path / "cache" / "ops-ai-gate"), "HEAD")
    for i in range(5):
        git(main, "worktree", "add", "-q", "-b", f"fix/ci-h{i}", str(tmp_path / f"hand{i}"), "HEAD")
    out = lane(main, env, "ci", "fix/ci-sixth")
    assert out.returncode == 0, out.stdout + out.stderr
