"""Written items as rows: one per part, with their versions, saves, chat numbers and made files

A written item is a `files` row with no stored object (`storage_backend` 'rows'), one `written_items` row and a row per
part that says from which save to which it read so. `files.maker_id` is who a written document or a private picture
belongs to. Additive, held to the caller's team, on PostgreSQL and SQL Server.

Going back removes every written document, picture and made file first: code from before this revision knows none of
their purposes and would list them to the whole team. It refuses, changing nothing, while any of them is under a legal
hold. Their stored bytes stay behind as objects no row names.

Revision ID: 20261227_0900_written_rows
Revises: 20261126_0900_watch_event_links
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from ops_store.schema import (
    TENANT_SCOPED,
    backfill_ddl,
    isolation_ddl,
    isolation_drop_ddl,
    mssql_predicates_ddl,
    team_owned,
)

revision = "20261227_0900_written_rows"
down_revision = "20261126_0900_watch_event_links"
branch_labels = None
depends_on = None

CHAIN = "files"
ROLE = "ops_files_tenant"
SYSTEM_ROLE = "ops_files_system"
PURPOSES = "('written_document', 'written_picture', 'written_export')"
TABLES = ("written_items", "written_units", "written_versions", "written_saves", "written_threads", "written_made")


def _marked(name: str) -> sa.Table:
    cols = [sa.Column("tenant_id", sa.String(64)), sa.Column("team", sa.String(64))]
    return sa.Table(name, sa.MetaData(), *cols, info={**TENANT_SCOPED, **team_owned("team")})


def _column_type(column: sa.Column[Any]) -> str:
    return column.type.compile(dialect=mssql.dialect())


def _table(name: str, *items: Any) -> None:
    op.create_table(
        name,
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("maker_id", sa.String(320), nullable=False),
        *items,
    )


def _text(name: str, size: int, *, nullable: bool = False) -> sa.Column[Any]:
    return sa.Column(name, sa.String(size), nullable=nullable)


def _number(name: str) -> sa.Column[Any]:
    return sa.Column(name, sa.Integer, nullable=False, autoincrement=False)


def _json(name: str, *, nullable: bool = False) -> sa.Column[Any]:
    return sa.Column(name, sa.JSON, nullable=nullable)


def _at(name: str, *, nullable: bool = False) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    with op.batch_alter_table("files") as b:
        b.add_column(sa.Column("maker_id", sa.String(320)))
    _table(
        "written_items",
        _text("id", 64),
        _text("kind", 16),
        sa.Column("title", sa.Unicode(400), nullable=False),
        _number("revision"),
        _number("version"),
        _number("bytes"),
        _number("parts"),
        _json("preview", nullable=True),
        _number("format"),
        _text("type_id", 64, nullable=True),
        sa.Column("type_version", sa.Integer),
        _at("created_at"),
        _at("updated_at"),
        _at("deleted_at", nullable=True),
        _at("purge_after", nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_written_items_list", "written_items", ["tenant_id", "team", "maker_id", "updated_at", "id"])
    op.create_index("ix_written_items_title", "written_items", ["tenant_id", "maker_id", "title"])
    op.create_index("ix_written_items_purge", "written_items", ["purge_after"])
    _table(
        "written_units",
        _text("item_id", 64),
        _text("unit_id", 64),
        _number("from_rev"),
        _number("to_rev"),
        _text("written_by", 320),
        _text("parent_id", 64),
        sa.Column("slot", sa.SmallInteger, nullable=False),
        _text("pos", 64),
        _text("kind", 16),
        _json("body"),
        _text("body_hash", 64),
        sa.PrimaryKeyConstraint("item_id", "unit_id", "from_rev"),
    )
    op.create_index("ix_written_units_current", "written_units", ["item_id", "to_rev", "parent_id", "slot", "pos"])
    op.create_index("ix_written_units_from", "written_units", ["item_id", "from_rev"])
    _table(
        "written_versions",
        _text("item_id", 64),
        _number("number"),
        _number("first_rev"),
        _number("last_rev"),
        _text("turn_id", 128, nullable=True),
        _text("sitting_id", 128, nullable=True),
        _text("run_id", 128, nullable=True),
        _text("thread_id", 128, nullable=True),
        _text("author", 320),
        _text("author_kind", 16),
        sa.Column("also_by_person", sa.Boolean, nullable=False),
        _json("changes"),
        _at("closed_at", nullable=True),
        _at("created_at"),
        _at("updated_at"),
        sa.Column("line", sa.Unicode(400)),
        sa.PrimaryKeyConstraint("item_id", "number"),
    )
    op.create_index("ix_written_versions_turn", "written_versions", ["tenant_id", "turn_id"])
    _table(
        "written_saves",
        _text("item_id", 64),
        _number("rev"),
        _number("number"),
        _text("author", 320),
        _text("turn_id", 128, nullable=True),
        _text("sitting_id", 128, nullable=True),
        _text("request_hash", 64, nullable=True),
        _json("changed"),
        _json("touched"),
        _json("leftovers", nullable=True),
        _at("created_at"),
        sa.PrimaryKeyConstraint("item_id", "rev"),
    )
    op.create_index("ix_written_saves_created", "written_saves", ["created_at"])
    _table(
        "written_threads",
        _text("thread_id", 128),
        _text("item_id", 64),
        _number("number"),
        _at("created_at"),
        sa.PrimaryKeyConstraint("tenant_id", "thread_id", "item_id"),
        sa.UniqueConstraint("tenant_id", "thread_id", "maker_id", "number", name="uq_written_threads_number"),
    )
    _table(
        "written_made",
        _text("item_id", 64),
        _text("export_id", 64),
        _text("file_id", 64),
        _number("version"),
        _text("format", 8),
        _at("created_at"),
        sa.PrimaryKeyConstraint("item_id", "export_id"),
        sa.UniqueConstraint("tenant_id", "file_id", name="uq_written_made_file"),
    )
    marked = [_marked(name) for name in TABLES]
    if dialect == "mssql":
        for statement in mssql_predicates_ddl(CHAIN, marked, column_type=_column_type, system_user=SYSTEM_ROLE):
            op.execute(statement)
    for table in marked:
        if dialect == "postgresql":
            op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table.name} TO {ROLE}")
        if dialect in ("postgresql", "mssql"):
            for statement in isolation_ddl(table, dialect, chain=CHAIN):
                op.execute(statement)


def _refuse_holds(dialect: str) -> None:
    """Stops the downgrade while a written file is held. SQL, so a script rendered offline stops too."""
    held = (
        "SELECT 1 FROM file_legal_holds h JOIN files f ON f.tenant_id = h.tenant_id AND f.id = h.file_id "
        f"WHERE h.released_at IS NULL AND f.purpose IN {PURPOSES}"
    )
    said = "a written document, picture or download is under legal hold; release the hold first"
    if dialect == "mssql":
        op.execute(f"IF EXISTS ({held}) THROW 50000, '{said}', 1")
    elif dialect == "postgresql":
        op.execute(f"DO $$ BEGIN IF EXISTS ({held}) THEN RAISE EXCEPTION '{said}'; END IF; END $$")


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    # The rows of every tenant and team are read and removed, so their policies are set aside for this transaction.
    touched = ("files", "file_versions", "file_blobs", "file_references", "file_legal_holds")
    before, after = backfill_ddl([_marked(name) for name in touched], dialect, chain=CHAIN, kind="team")
    for statement in before:
        op.execute(statement)
    _refuse_holds(dialect)
    ours = f"SELECT id FROM files WHERE purpose IN {PURPOSES}"
    op.execute(f"DELETE FROM file_references WHERE file_id IN ({ours}) OR ref_id IN ({ours})")
    for table in ("file_versions", "file_blobs", "file_legal_holds"):
        op.execute(f"DELETE FROM {table} WHERE file_id IN ({ours})")
    op.execute(f"DELETE FROM files WHERE purpose IN {PURPOSES}")
    for statement in after:
        op.execute(statement)
    for name in TABLES:
        if dialect in ("postgresql", "mssql"):
            for statement in isolation_drop_ddl(_marked(name), dialect):
                op.execute(statement)
        op.drop_table(name)
    with op.batch_alter_table("files") as b:
        b.drop_column("maker_id")
