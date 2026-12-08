"""`team_visible`, by failure mode: a nullable team column whose workspace-level rows (null team) are hidden
from a team, and a NOT NULL team column whose filter carries `OR team IS NULL`, which stops the planner seeking on the
(tenant_id, team_id, ...) index of a team's list (tests/engine/test_hot_query_indexes.py in agents-service).

A pass with no team shows every team's rows unless it asked for the whole workspace by name (`tenant_wide`): the filter
refuses it with `team_required` (403)."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from ops_store import isolation
from ops_store.schema import TEAM_OWNED
from ops_store.team_scope import acting_as, team_visible

meta = sa.MetaData()
shared = sa.Table("tv_shared", meta, sa.Column("id", sa.String(8)), sa.Column("team_id", sa.String(8)), info=TEAM_OWNED)
strict = sa.Table(
    "tv_strict",
    meta,
    sa.Column("id", sa.String(8)),
    sa.Column("team_id", sa.String(8), nullable=False),
    info=TEAM_OWNED,
)


def sql(clause: sa.ColumnElement[bool]) -> str:
    return str(clause.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_a_nullable_team_column_shows_the_team_and_the_workspace_level_rows() -> None:
    with acting_as("team_a"):
        assert sql(team_visible(shared)) == "tv_shared.team_id = 'team_a' OR tv_shared.team_id IS NULL"


def test_a_not_null_team_column_is_a_bare_equality_the_index_can_seek_on() -> None:
    with acting_as("team_a"):
        assert sql(team_visible(strict)) == "tv_strict.team_id = 'team_a'"


# Strict: it passes, and so fails the run, the moment the filter refuses; the marker goes with that change.
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="a pass with no team still compiles to every team's rows")
def test_a_pass_with_no_team_and_no_wide_block_is_refused_not_shown_every_teams_rows() -> None:
    refusal: Exception | None = None
    shown = ""
    with acting_as(None):
        try:
            shown = sql(team_visible(shared))
        except Exception as e:  # The refusal is named by its code and status; its class is the build's to choose.
            refusal = e
    assert refusal is not None, f"a pass with no team compiled to {shown!r}"
    assert getattr(refusal, "code", None) == "team_required", repr(refusal)
    assert getattr(refusal, "status", None) == 403, repr(refusal)


def test_a_named_wide_block_still_sees_every_teams_rows() -> None:
    with isolation.tenant_wide("test", tenant_id="tenant-a"):
        assert sql(team_visible(shared)) == "true"
