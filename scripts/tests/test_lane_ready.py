"""scripts/lane.sh --card (`make lane CARD=<id>`): a tree is made only for a card that passes the planning checkout's
ready check (scripts/pm/ready-check.py: plan, files, failure modes, red tests from a test designer, no overlap with
another open lane). Builders received items with none of that and two lanes planned the same files."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "lane.sh"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def setup(tmp_path: Path, verdict: int, failing: str = "") -> tuple[Path, dict[str, str]]:
    """A clone with this lane.sh, uv and pnpm stand-ins (`failing` names one that exits 1), and a planning checkout
    whose ready check exits `verdict`."""
    main, bin_dir, plat = tmp_path / "main", tmp_path / "bin", tmp_path / "plat"
    subprocess.run(["git", "init", "-q", "-b", "develop", str(main)], check=True)
    (main / "scripts").mkdir()
    for name in ("lane.sh", "process-dirs.sh"):
        (main / "scripts" / name).write_text((ROOT / "scripts" / name).read_text())
    env = {**os.environ, **GIT_ENV}
    subprocess.run(["git", "-C", str(main), "add", "scripts"], check=True, env=env)
    subprocess.run(["git", "-C", str(main), "commit", "-q", "-m", "a"], check=True, env=env)
    bin_dir.mkdir()
    for tool in ("uv", "pnpm"):
        # Each records the card link as it stands while it runs: the overlap check reads that link for open lanes.
        link = f"git config --get branch.fix/ci-ready.card >> {tmp_path / 'link-during-install'} || true\n"
        (bin_dir / tool).write_text(
            "#!/bin/sh\nmkdir -p .venv/bin node_modules\n" + link + ("exit 1\n" if tool == failing else "")
        )
        (bin_dir / tool).chmod(0o755)
    (plat / "scripts" / "pm").mkdir(parents=True)
    (plat / "scripts" / "pm" / "lane-gate.py").write_text("print('ci')\n")
    (plat / "scripts" / "pm" / "ready-check.py").write_text(
        "import sys\n"
        f"open({str(tmp_path / 'asked')!r}, 'w').write(' '.join(sys.argv[1:]))\n"
        f"print('c-9: no failure modes written' if {verdict} else 'c-9: ready')\n"
        f"sys.exit({verdict})\n"
    )
    env.update(
        PATH=f"{bin_dir}:{os.environ['PATH']}", LANE_PLATFORM=str(plat), LANE_BASE="HEAD", LANE_DIR=str(tmp_path / "wt")
    )
    env.pop("LANE_CAP", None)
    return main, env


def lane(main: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    cmd = ["bash", str(main / "scripts" / "lane.sh"), "--card", "c-9", "ci", "fix/ci-ready"]
    return subprocess.run(cmd, cwd=main, env=env, capture_output=True, text=True, check=False)


def test_a_card_that_fails_the_ready_check_makes_no_tree_and_prints_the_gaps(tmp_path: Path) -> None:
    main, env = setup(tmp_path, 1)
    out = lane(main, env)
    assert out.returncode != 0 and "no failure modes written" in out.stdout + out.stderr, out.stdout + out.stderr
    assert not (tmp_path / "wt").exists() or not any((tmp_path / "wt").iterdir())
    assert (tmp_path / "asked").read_text().startswith("c-9")


def test_a_ready_card_gets_its_tree_and_its_link(tmp_path: Path) -> None:
    main, env = setup(tmp_path, 0)
    out = lane(main, env)
    assert out.returncode == 0, out.stdout + out.stderr
    assert (tmp_path / "asked").read_text().startswith("c-9")
    link = subprocess.run(
        ["git", "-C", str(main), "config", "branch.fix/ci-ready.card"], capture_output=True, text=True, check=False
    )
    assert link.stdout.strip() == "c-9"
    # Linked before the venv sync and the install, so another lane's ready check sees this card's files meanwhile.
    assert (tmp_path / "link-during-install").read_text().split() == ["c-9", "c-9"]


def test_set_card_runs_the_ready_check_and_links_nothing_when_it_fails(tmp_path: Path) -> None:
    main, env = setup(tmp_path, 1)
    subprocess.run(["git", "-C", str(main), "branch", "fix/ci-ready"], check=True)
    cmd = ["bash", str(main / "scripts" / "lane.sh"), "--set-card", "fix/ci-ready", "c-9"]
    out = subprocess.run(cmd, cwd=main, env=env, capture_output=True, text=True, check=False)
    assert out.returncode != 0 and "no failure modes written" in out.stdout + out.stderr, out.stdout + out.stderr
    link = subprocess.run(
        ["git", "-C", str(main), "config", "branch.fix/ci-ready.card"], capture_output=True, text=True, check=False
    )
    assert link.stdout.strip() == ""


def assert_refused_and_unlinked(main: Path, out: subprocess.CompletedProcess[str]) -> None:
    assert out.returncode != 0, out.stdout + out.stderr
    link = subprocess.run(
        ["git", "-C", str(main), "config", "branch.fix/ci-ready.card"], capture_output=True, text=True, check=False
    )
    assert link.stdout.strip() == "", "no lane, so no link: " + out.stdout + out.stderr


def test_a_failed_uv_sync_fails_the_lane_and_leaves_no_link(tmp_path: Path) -> None:
    main, env = setup(tmp_path, 0, failing="uv")
    assert_refused_and_unlinked(main, lane(main, env))


def test_a_failed_pnpm_install_fails_the_lane_and_leaves_no_link(tmp_path: Path) -> None:
    main, env = setup(tmp_path, 0, failing="pnpm")
    assert_refused_and_unlinked(main, lane(main, env))


def test_a_failed_worktree_add_fails_the_lane_with_no_link_and_no_lane_row(tmp_path: Path) -> None:
    main, env = setup(tmp_path, 0)
    # The branch exists already, so `git worktree add -b` refuses it.
    subprocess.run(["git", "-C", str(main), "branch", "fix/ci-ready"], check=True)
    assert_refused_and_unlinked(main, lane(main, env))
    rows = main / ".git" / "lanes.tsv"
    assert not rows.exists() or "fix/ci-ready" not in rows.read_text()
