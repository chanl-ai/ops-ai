"""`make checks-push` (scripts/checks_push.py): the checks that turn most pull requests red, run before a push."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/checks_push.py"

# Stands in for make/checks.mk: one check is red, and the writing run of one generator rewrites its page.
MAKEFILE = """checks:
\t@grep -q new.py $(STAGED_FILES)
\t@echo "== $(CHECKS)"
\t@if [ "$(CHECKS)" = portable-store ]; then echo ERROR boom; exit 1; fi
\t@if [ "$(CHECKS_WRITE)$(CHECKS)" = 1store-inventory ]; then echo $(FRESH) > docs/architecture/data.md; fi
"""


def checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "docs/architecture").mkdir(parents=True)
    (repo / "Makefile").write_text(MAKEFILE)
    (repo / "docs/architecture/data.md").write_text("old\n")

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b.c", "-c", "user.name=a", *args], check=True)

    git("init", "-q", "-b", "develop")
    git("add", ".")
    git("commit", "-qm", "start")
    # Not committed and not added: a push check that reads commits alone would not see it.
    (repo / "new.py").write_text("x = 1\n")
    return repo


def run(repo: Path, fresh: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MAKE", "GIT_"))}
    env |= {"BASE": "develop", "FRESH": fresh, "RUFF": f"{sys.executable} -m ruff"}
    return subprocess.run([sys.executable, str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, check=False)


def test_a_red_check_is_named_with_its_output_and_the_rest_still_run(tmp_path: Path) -> None:
    out = run(checkout(tmp_path), "old")
    assert out.returncode == 1, out.stdout + out.stderr
    assert "ERROR boom" in out.stdout and "failed: portable-store" in out.stdout, out.stdout
    assert "usecase-lint" in out.stdout and "commit these files" not in out.stdout, out.stdout


def test_a_changed_python_file_that_fails_the_lint_is_red(tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    (repo / "scripts").mkdir()
    (repo / "scripts/bad.py").write_text("import os\n")
    out = run(repo, "old")
    assert "scripts/bad.py" in out.stdout and "python-lint" in out.stdout.split("failed: ")[-1], out.stdout + out.stderr


def test_a_generated_file_the_run_rewrote_stops_the_push(tmp_path: Path) -> None:
    out = run(checkout(tmp_path), "new")
    assert out.returncode == 1, out.stdout + out.stderr
    assert "commit these files" in out.stdout and "docs/architecture/data.md" in out.stdout, out.stdout


def test_every_name_it_runs_has_a_command_and_a_store_change_reads_for_team_filters() -> None:
    spec = importlib.util.spec_from_file_location("checks_push", SCRIPT)
    assert spec and spec.loader
    push = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(push)

    def dry(*args: str) -> str:
        cmd = ["make", "-n", "-C", str(ROOT), "checks", *args]
        return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout

    plan = dry(f"CHECKS={' '.join(push.NAMES)}")
    assert "bash -c ''" not in plan and plan.count("keep_going.sh ") >= len(push.NAMES), plan
    staged = Path(os.environ.get("TMPDIR", "/tmp")) / f"ops-push-{os.getpid()}.txt"
    staged.write_text("services/kb-service/src/ops_kb/store/documents.py\n")
    try:
        out = subprocess.run(
            [
                "make",
                "-s",
                "-C",
                str(ROOT),
                "checks",
                "STAGED=1",
                f"STAGED_FILES={staged}",
                "CHECKS=team-reads",
                "PY=echo",
                "PYTEST=echo",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    finally:
        staged.unlink()
    assert "test_team_reads.py" in out, out


def test_a_conflict_with_the_base_and_uncommitted_files_are_named_in_a_line_each(tmp_path: Path) -> None:
    repo = checkout(tmp_path)

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b.c", "-c", "user.name=a", *args], check=True)

    def change(text: str) -> None:
        (repo / "shared.txt").write_text(text)
        git("add", "shared.txt")
        git("commit", "-qm", text)

    change("one\n")
    git("switch", "-qc", "work")
    change("mine\n")
    git("switch", "-q", "develop")
    # A merge that brings in a picture or a PDF: the bytes are not UTF-8, and the merge output prints them raw.
    (repo / "scan.pdf").write_bytes(b"%PDF \xff\xd8\x81\n")
    git("add", "scan.pdf")
    change("theirs\n")
    git("switch", "-q", "work")
    out = run(repo, "old")
    lines = out.stdout.splitlines()
    assert any("may conflict with develop" in line and "shared.txt" in line for line in lines), out.stdout + out.stderr
    assert any("uncommitted" in line and "new.py" in line for line in lines), out.stdout + out.stderr
    # The push hook hands the changed paths in a file: it must not spend time asking version control for either.
    (tmp_path / "changed").write_text("new.py\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MAKE", "GIT_"))}
    env |= {"BASE": "develop", "CHECKS_PUSH_FILES": str(tmp_path / "changed"), "RUFF": f"{sys.executable} -m ruff"}
    out = subprocess.run([sys.executable, str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert "checks-push: ran" in out.stdout and "warning:" not in out.stdout, out.stdout + out.stderr


def test_a_ruff_that_is_killed_is_red_when_the_caller_names_it(tmp_path: Path) -> None:
    repo = checkout(tmp_path)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MAKE", "GIT_"))}
    # Only the format run is killed; the check run after it passes.
    env |= {"BASE": "develop", "FRESH": "old", "RUFF": """sh -c 'if [ "$1" = format ]; then kill -9 $$; fi' ruff"""}
    out = subprocess.run([sys.executable, str(SCRIPT)], cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert "python-lint" in out.stdout.split("failed: ")[-1], out.stdout + out.stderr


def test_an_export_of_the_pushed_commit_is_checked_from_its_file_list(tmp_path: Path) -> None:
    """The pre-push hook's export has no git folder, so the changed paths come in a file."""
    (tmp_path / "Makefile").write_text('checks:\n\t@echo "== $(CHECKS)"\n\t@test $(CHECKS) != known-traps\n')
    (tmp_path / "changed").write_text("note.md\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MAKE", "GIT_"))}
    env |= {"CHECKS_PUSH_FILES": str(tmp_path / "changed")}
    out = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    assert out.returncode == 1 and "failed: known-traps (run alone: make checks CHECKS=known-traps)" in out.stdout, (
        out.stdout + out.stderr
    )


def test_a_stale_page_found_in_a_copy_names_the_check_and_how_to_write_it(tmp_path: Path) -> None:
    """The page was rewritten only in the copy, so the person's own tree has nothing to commit yet."""
    (tmp_path / "docs/architecture").mkdir(parents=True)
    (tmp_path / "docs/architecture/data.md").write_text("old\n")
    (tmp_path / "Makefile").write_text(MAKEFILE)
    (tmp_path / "changed").write_text("new.py\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MAKE", "GIT_"))}
    env |= {"CHECKS_PUSH_FILES": str(tmp_path / "changed"), "FRESH": "new", "RUFF": f"{sys.executable} -m ruff"}
    out = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )
    wanted = 'make checks CHECKS="store-inventory" CHECKS_WRITE=1'
    assert wanted in out.stdout and "docs/architecture/data.md" in out.stdout, out.stdout + out.stderr
