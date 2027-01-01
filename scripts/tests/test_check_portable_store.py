"""The portable-store warning, by failure mode: a Postgres-only construct in new code not seen, a
docstring that mentions one warned about, a new unbounded key column or overlong name not seen, and code already on
the baseline warned about again."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
import sqlalchemy as sa

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_portable_store as c  # pyright: ignore[reportMissingImports]

CODE = '''
"""Mentions RETURNING and ON CONFLICT in a docstring only."""
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

A = text("INSERT INTO t (id) VALUES (:id) ON CONFLICT DO NOTHING RETURNING id")
B = text("SELECT id FROM work FOR UPDATE SKIP LOCKED")
C = text("SELECT pg_try_advisory_xact_lock(:k)")
D = text("SELECT body->>'name' FROM docs WHERE body @> :q")
E = insert(t).values(id=1).on_conflict_do_update(index_elements=["id"], set_={"id": 1}).returning(t.c.id)
F = select(t).with_for_update(skip_locked=True)
G = select(sa.func.pg_try_advisory_xact_lock(1))
H = sa.Column("body", JSONB)
I = op.create_index("ix_once", "calls", ["key"], unique=True, postgresql_where=sa.text("effect"))
J = sa.Index("ix_open", t.c.due, postgresql_where=OPEN, mssql_where=OPEN, postgresql_include=X, mssql_include=X)
K = sa.Index("ix_gin", t.c.tsv, postgresql_using="gin", mssql_where=OPEN)
L = select(t).where(t.c.at < sa.func.now() + sa.func.make_interval(0, 0, 0, 0, 0, 0, 5))
M = postgresql.insert(t).values(id=1)
N = select(t).with_for_update()
O = sa.insert(t).values(id=1).returning(t.c.id)
P = re.compile("(?:ssn|card)?|#")
Q = text("SELECT id FROM kb_units WHERE kb_id = ANY(:ids)")
R = text("SELECT count(*) FILTER (WHERE model = :m) FROM v")
S = text("SELECT shared::float / total FROM hits")
T = text("SELECT id FROM kb_units WHERE kb_id IN :ids AND CAST(shared AS FLOAT) > 0 AND url = 'http://[::1]'")
U = select(t).where(t.c.on.is_(True), t.c.off.isnot(False), t.c.x.is_not(True), t.c.y.is_(False), t.c.z.is_(None))
V = text("SELECT id FROM roles WHERE builtin IS FALSE AND hidden IS NOT TRUE")
W = select(t).where(t.c.on == sa.true(), t.c.z.is_(None), t.c.n.is_(other))
X = select(sa.func.count().filter(t.c.a == 1), sa.funcfilter(sa.func.max(t.c.n), t.c.b), q.filter(t.c.a == 1))
Y = sa.case((t.c.on, "a"), (t.c.on == sa.true(), "b"), (flagged, "c"), else_="d")
'''


def test_each_postgres_only_construct_in_code_is_found() -> None:
    found = c.sql_findings(CODE)  # pyright: ignore[reportUnknownMemberType]
    by_line: dict[int, set[str]] = {}
    for line, construct in found:
        by_line.setdefault(line, set()).add(construct)
    assert by_line == {
        6: {"ON CONFLICT", "RETURNING"},
        7: {"SKIP LOCKED"},
        8: {"advisory lock"},
        9: {"JSONB operator"},
        # Core's returning() renders OUTPUT on SQL Server, so only on_conflict is found on line 10 (and nothing on 21).
        10: {"ON CONFLICT"},
        11: {"SKIP LOCKED", "row lock"},
        12: {"advisory lock"},
        13: {"JSONB type"},
        14: {"postgresql_where option"},
        # 15: a partial or covering index with its SQL Server twin is portable; a twin for another option is not.
        16: {"postgresql_using option"},
        17: {"database clock"},
        18: {"dialect insert"},
        19: {"row lock"},
        22: {"array parameter"},
        23: {"aggregate FILTER"},
        24: {"PostgreSQL cast"},
        26: {"boolean IS"},
        27: {"boolean IS"},
        # `q.filter(...)` on a query is not an aggregate's.
        29: {"aggregate FILTER"},
        30: {"boolean column in CASE"},
        4: {"dialect insert"},
    }, found


def test_a_migration_may_hold_postgresql_casts_in_its_own_branch() -> None:
    found = {construct for _line, construct in c.sql_findings(CODE, migration=True)}  # pyright: ignore[reportUnknownMemberType]
    assert not found & {"array parameter", "aggregate FILTER", "PostgreSQL cast"}
    assert "ON CONFLICT" in found


def test_unbounded_key_columns_and_long_names_are_found() -> None:
    md = sa.MetaData()
    t = sa.Table(
        "things",
        md,
        sa.Column("id", sa.String, primary_key=True),
        sa.Column("slug", sa.Text, unique=True),
        sa.Column("note", sa.Text),
        sa.Column("owner", sa.String(64), index=True),
        sa.Column("a_column_name_that_runs_well_past_what_some_databases_accept_x", sa.Integer),
    )
    found = {f for _, f in c.meta_findings([("m", t)])}  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    assert found == {
        "unbounded key column things.id",
        "unbounded key column things.slug",
        "column name over 60 characters things.a_column_name_that_runs_well_past_what_some_databases_accept_x",
    }, found


def test_only_findings_above_the_baseline_warn() -> None:
    key = "sql services/x/src/m.py RETURNING"
    where = {key: ["services/x/src/m.py:3", "services/x/src/m.py:9"]}
    assert c.warnings(Counter({key: 2}), Counter({key: 2}), where) == []  # pyright: ignore[reportUnknownMemberType]
    [warning] = c.warnings(Counter({key: 2}), Counter({key: 1}), where)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    assert "services/x/src/m.py:9" in warning and "RETURNING (2 > 1)" in warning and "ops_store" in warning


def _git(repo: Path, *args: str) -> str:
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=env).stdout.strip()


def test_a_baseline_row_raised_without_the_trailer_fails_and_with_it_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "portable-baseline.txt"
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github/standards-maintainers.txt").write_text(
        f"# maintainers\n{hashlib.sha256(b'owner-login').hexdigest()}\n"
    )
    _git(tmp_path, "init", "-q")
    base.write_text("# header\n2 sql a.py row lock\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "the baseline begins")
    monkeypatch.setattr(c, "ROOT", tmp_path)
    monkeypatch.setattr(c, "BASELINE", base)
    monkeypatch.setattr(c, "BASELINE_BEGAN", _git(tmp_path, "rev-parse", "HEAD"))
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "required")
    base.write_text("# header\n1 sql a.py row lock\n")
    _git(tmp_path, "commit", "-qam", "a lock moved into ops_store: lowering needs no trailer")
    assert c.commit_problems() == []  # pyright: ignore[reportUnknownMemberType]
    base.write_text("# header\n1 sql a.py row lock\n1 sql b.py ON CONFLICT\n")
    _git(tmp_path, "commit", "-qam", "a new upsert outside ops_store")
    [problem] = c.commit_problems()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    assert "sql b.py ON CONFLICT (0 -> 1)" in problem
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "approved")
    assert c.commit_problems() == []  # pyright: ignore[reportUnknownMemberType]


PLAIN_CUTS = """
page = rows[start : start + size]
more = hits[offset : offset + limit + 1]
head = rows[:limit]
tail = rows[start:]
span = text[a : b + 1]
"""
MULTIPLIED_OR_CHAINED_CUTS = """
by_page = out[(page - 1) * size : page * size]
by_index = out[index * limit : (index + 1) * limit]
chained = rows[offset:][:limit]
fixed = rows[1:][:3]
scaled = rows[a * 2 : b * 3]
"""
NAMED_CUTS = """
from itertools import islice
import itertools as it

def page(rows, o, n, size):
    end = o + n
    a = rows[o:end]
    b = list(islice(rows, o, o + n))
    c = list(it.islice(rows, o, end))
    tail = rows[o:]
    d = tail[:n]
    e = list(islice(rows, 3))
    other = rows[1:]
    f = other[:3]
    g = rows[o:size]

def elsewhere(rows, o):
    end = 5
    return rows[o:end]

def counted(rows, p, n):
    start = (p - 1) * n
    return rows[start : start + n]
"""


@pytest.mark.parametrize(
    ("code", "lines"),
    [(PLAIN_CUTS, [2, 3]), (MULTIPLIED_OR_CHAINED_CUTS, [2, 3, 4]), (NAMED_CUTS, [7, 8, 9, 11, 23])],
    ids=["plain", "multiplied-or-chained", "name-islice-two-statements"],
)
def test_a_page_cut_in_python_is_found_in_every_form_and_other_slices_are_not(code: str, lines: list[int]) -> None:
    assert c.slice_findings(code) == lines  # pyright: ignore[reportUnknownMemberType]


def test_the_list_slice_baseline_is_held_to_its_trailer_like_the_portable_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    portable, sliced = tmp_path / "portable-baseline.txt", tmp_path / "list-slice-baseline.txt"
    _git(tmp_path, "init", "-q")
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github/standards-maintainers.txt").write_text(
        f"# maintainers\n{hashlib.sha256(b'owner-login').hexdigest()}\n"
    )
    portable.write_text("# header\n")
    sliced.write_text("# header\n1 slice a.py list slice\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "the baselines begin")
    began = _git(tmp_path, "rev-parse", "HEAD")
    for name, value in {"ROOT": tmp_path, "BASELINE": portable, "SLICE_BASELINE": sliced}.items():
        monkeypatch.setattr(c, name, value)
    monkeypatch.setattr(c, "BASELINE_BEGAN", began)
    monkeypatch.setattr(c, "SLICE_BASELINE_BEGAN", began)
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "required")
    sliced.write_text("# header\n2 slice a.py list slice\n")
    _git(tmp_path, "commit", "-qam", "a page cut in python")
    [problem] = c.commit_problems()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    assert "slice a.py list slice (1 -> 2)" in problem
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "approved")
    assert c.commit_problems() == []  # pyright: ignore[reportUnknownMemberType]


def test_update_lowers_a_baseline_row_and_never_raises_or_adds_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sliced = tmp_path / "list-slice-baseline.txt"
    sliced.write_text("# header\n3 slice services/x-service/src/m.py list slice\n")
    now = Counter(
        {"slice services/x-service/src/m.py list slice": 5, "slice services/x-service/src/n.py list slice": 1}
    )
    held = c.lowered(now, c.read_baseline(sliced.read_text()))  # pyright: ignore[reportUnknownMemberType]
    assert held == {"slice services/x-service/src/m.py list slice": 3}
    held = c.lowered(Counter({"slice services/x-service/src/m.py list slice": 1}), c.read_baseline(sliced.read_text()))  # pyright: ignore[reportUnknownMemberType]
    assert held == {"slice services/x-service/src/m.py list slice": 1}
