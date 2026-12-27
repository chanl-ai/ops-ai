"""ci.yml's `docs` job running the docs app's checks (links, reader page rules, icons, tables) on a pull request that
touches a page: the checks ran only inside `pnpm build`, which Vercel runs for main, so a pull request into develop
never ran them; and a change of the nav or a changelog fragment planned no docs job at all."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from test_ci_plan import plan

ROOT = Path(__file__).resolve().parents[2]


def test_a_change_under_the_docs_app_or_the_changelog_plans_the_docs_job(tmp_path: Path) -> None:
    for path in ("apps/docs/src/lib/nav.mjs", "apps/docs/scripts/check-links.mjs", "changelog/switch-teams.json"):
        assert plan(tmp_path, path)["docs"] == "true", path
    assert plan(tmp_path, "services/kb-service/src/kb/app.py")["docs"] == "false"


def test_the_docs_job_runs_make_docs_verify_which_runs_the_docs_app_checks_with_the_workspace_installed() -> None:
    """The job and a local `make verify` run one gate: the make target holds the app's checks, the job installs node."""
    steps = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["docs"]["steps"]
    assert any("make -s docs-verify" in s.get("run", "") for s in steps), steps
    setup = next(s for s in steps if str(s.get("uses", "")).endswith("/actions/setup"))
    assert str(setup.get("with", {}).get("node")) == "true", setup
    recipe = (ROOT / "make/docs.mk").read_text().split("docs-verify:")[1].split("\n\n")[0]
    assert "pnpm -C apps/docs check:links" in recipe, recipe
    assert "pnpm -C apps/docs test" in recipe, recipe


@pytest.mark.parametrize("printed", ["recipe", "commands"])
@pytest.mark.parametrize("kept", ["phony", "prerequisite"])
def test_the_guide_check_fails_for_a_target_renamed_in_its_rule_alone(tmp_path: Path, kept: str, printed: str) -> None:
    """make prints every name in its database, one that .PHONY or another rule still holds after the rename included, so
    the guides kept naming a target that did nothing. A rule with a recipe is marked "recipe to execute" by GNU Make 4
    and "commands to execute" by 3.81, the make of macOS; a check that knows one finds no target on the other."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/check-guides.mjs", tmp_path / "scripts/check-guides.mjs")
    (tmp_path / "CLAUDE.md").write_text("Run `make ship`, `make all`, `make quiet` or `make twice`.\n")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    make = tmp_path / "bin/make"
    make.parent.mkdir()
    # The installed make, its mark rewritten to the wording under test.
    make.write_text(
        f"""#!/bin/sh\n"{shutil.which("make")}" "$@" | sed 's/^#  [a-z]* to execute/#  {printed} to execute/'\n"""
    )
    make.chmod(0o755)
    env = {**os.environ, "PATH": f"{make.parent}:{os.environ['PATH']}"}

    def misses(rule: str) -> tuple[int, str]:
        phony = "ship all quiet twice" if kept == "phony" else "quiet"
        others = f"all: {'ship' if kept == 'prerequisite' else 'quiet'}\nquiet: ;\ntwice::\n\t@echo twice\n"
        (tmp_path / "Makefile").write_text(f".PHONY: {phony}\n{rule}:\n\t@echo ship\n{others}")
        done = subprocess.run(
            ["node", "scripts/check-guides.mjs"], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
        )
        return done.returncode, done.stderr.strip()

    assert misses("ship") == (0, "")
    assert misses("ship-it") == (1, "CLAUDE.md: make ship: no such target")
