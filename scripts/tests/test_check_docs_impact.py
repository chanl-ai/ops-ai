"""scripts/check_docs_impact.py, by rule: a feat or fix commit edited a reader page, which has to go through the docs
review in its own docs commit; a pull request retired or renamed a policy (its key or its title, in ops_access
POLICIES) while a reader page still names the old one, so the page tells a reader about a setting that is gone."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_docs_impact as impact

POLICIES = """
POLICIES: tuple[Policy, ...] = (
    Policy("approvalsFloor", {}, "The least every team must ask.", title="Approval floor"),
    Policy("sessionHours", 8, "How long a sign-in lasts.", title="Session length"),
)
"""


def reader(path: str) -> bool:
    return path.startswith("docs/guide/") and path.endswith(".md")


def test_a_feat_or_fix_commit_that_edits_a_reader_page_is_refused() -> None:
    commits = [
        ("a1a1a1a1a", "feat(tools): list each tool once", ["services/tools-service/src/app.py", "docs/guide/tools.md"]),
        ("b2b2b2b2b", "docs(guide): say what a tool list shows", ["docs/guide/tools.md"]),
        ("c3c3c3c3c", "fix(console): keep the row", ["changelog/row.json", "docs/architecture/data.md"]),
        ("d4d4d4d4d", "fix(kb)!: drop a field", ["docs/guide/knowledge.md"]),
    ]
    problems = impact.page_edits_in_product_commits(commits, reader)
    assert [p.split()[0] for p in problems] == ["a1a1a1a1a", "d4d4d4d4d"], problems
    assert "docs/guide/tools.md" in problems[0]


def test_a_retired_or_renamed_policy_that_a_reader_page_still_names_is_refused() -> None:
    renamed = POLICIES.replace('title="Session length"', 'title="Sign-in length"')
    retired = POLICIES.replace('"How long a sign-in lasts."', '"Retired: the sign-in service sets this."')
    dropped = POLICIES.replace(
        '    Policy("sessionHours", 8, "How long a sign-in lasts.", title="Session length"),\n', ""
    )
    page = {"docs/guide/teams.md": "Change **Session length** on the Policies page. The key is sessionHours.\n"}
    for after in (renamed, retired, dropped):
        problems = impact.policy_names_still_on_pages(POLICIES, after, page)
        assert problems and all("docs/guide/teams.md" in p for p in problems), (after, problems)
    assert (
        impact.policy_names_still_on_pages(POLICIES, renamed, {"docs/guide/teams.md": "Open the Policies page.\n"})
        == []
    )
    assert impact.policy_names_still_on_pages(POLICIES, POLICIES, page) == []
