"""`make requeue` asks the review gate before it enables auto-merge: auto-merge enqueues with no review check, so a head
whose `reviewed` label or review verdict no longer held went back in and failed `ready` alone in the queue's own run."""

import os
import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "requeue.sh"


def requeue(tmp_path: Path, gate_exit: int) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """requeue.sh for pull request 12 with a fake gh (open, not queued, not a draft) and a pr_status.py whose
    `review-gate` exits `gate_exit`; returns the run and every gh call."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(SCRIPT, scripts / "requeue.sh")
    (scripts / "pr_status.py").write_text(
        f"import sys\nsys.exit({gate_exit} if sys.argv[1:2] == ['review-gate'] else 2)\n"
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    log = tmp_path / "gh.log"
    gh.write_text(
        f'#!/bin/bash\necho "$*" >> {log}\ncase "$*" in *graphql*) printf "PR_1\\tfalse\\tfalse\\tOPEN\\n";; esac\n'
    )
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    done = subprocess.run(
        ["bash", str(scripts / "requeue.sh"), "12"], capture_output=True, text=True, env=env, check=False
    )
    return done, log.read_text().splitlines() if log.exists() else []


def test_a_head_the_review_gate_refuses_is_not_put_back_in_the_queue(tmp_path: Path) -> None:
    done, calls = requeue(tmp_path, gate_exit=1)
    assert done.returncode != 0, done.stdout
    assert not [c for c in calls if c.startswith("pr merge")], calls


def test_a_head_the_review_gate_clears_is_put_back_with_auto_merge(tmp_path: Path) -> None:
    done, calls = requeue(tmp_path, gate_exit=0)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "pr merge 12 --auto --merge" in calls, calls
