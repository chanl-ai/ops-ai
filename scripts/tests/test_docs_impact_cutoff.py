"""scripts/check_docs_impact.py reads only the commits written from SINCE on: open pull requests hold older feat and fix
commits that edit a reader page, and a commit cannot be rewritten once it is pushed."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_docs_impact as impact

OLD = "aaaaaaaaa1"
NEW = "bbbbbbbbb2"


def test_a_commit_written_before_the_cutoff_is_not_judged_and_one_after_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    log = f"{OLD}\x1f2026-12-20T10:00:00+00:00\x1ffeat(kb): old\n{NEW}\x1f2027-01-05T10:00:00+00:00\x1ffeat(kb): new\n"

    def fake_run(*cmd: str, **_kw: object) -> str:
        return log if cmd[1] == "log" else "docs/guide/knowledge.md\0"

    monkeypatch.setattr(impact, "run", fake_run)
    kept = impact.commits_since("base")
    assert [sha for sha, _subject, _paths in kept] == [NEW]
