"""ci.yml's `docs` job running the docs app's checks (links, reader page rules, icons, tables) on a pull request that
touches a page: the checks ran only inside `pnpm build`, which Vercel runs for main, so a pull request into develop
never ran them; and a change of the nav or a changelog fragment planned no docs job at all."""

from __future__ import annotations

from pathlib import Path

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
