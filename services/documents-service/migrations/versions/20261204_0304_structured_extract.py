"""An extraction counts its revisions, a correction names its action, and a type version holds instructions

`revision` guards a correction against an answer changed since the caller read it (the store writes only when it still
holds). `action` tells a set value from a confirm, an added row and a removed row; rows written before it are `set`.
A leaf path such as `lines[12].items[3].amount` can pass 128 characters, so `field` widens to 256. `instructions` is the
text every reader of a version is sent. `page_images` turns from null to false on versions saved before, so that from
now on null means "the team's default" and no saved type starts sending page images. Runs on PostgreSQL and SQL Server.

Revision ID: 20261204_0304_structured_extract
Revises: documents_0023
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from ops_store.schema import mssql_drop_default_ddl

revision = "20261204_0304_structured_extract"
down_revision = "documents_0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("extractions", sa.Column("revision", sa.Integer, nullable=False, server_default="0"))
    op.add_column("extraction_corrections", sa.Column("action", sa.String(16), nullable=False, server_default="set"))
    op.alter_column(
        "extraction_corrections", "field", type_=sa.String(256), existing_type=sa.String(128), existing_nullable=False
    )
    op.add_column("document_type_versions", sa.Column("instructions", sa.Text, nullable=True))
    op.execute(f"UPDATE document_type_versions SET page_images = {_false()} WHERE page_images IS NULL")


def _false() -> str:
    return "0" if op.get_bind().dialect.name == "mssql" else "false"


def downgrade() -> None:
    # A path longer than the old width cannot be kept whole, so the downgrade stops rather than cut it.
    length = "LEN" if op.get_bind().dialect.name == "mssql" else "LENGTH"
    longest = op.get_bind().execute(sa.text(f"SELECT MAX({length}(field)) FROM extraction_corrections")).scalar()
    if longest is not None and int(longest) > 128:
        raise RuntimeError(f"a correction's field is {longest} characters; the old column holds 128")
    op.drop_column("document_type_versions", "instructions")
    op.alter_column(
        "extraction_corrections", "field", type_=sa.String(128), existing_type=sa.String(256), existing_nullable=False
    )
    # SQL Server refuses to drop a column that holds a default; the helper drops one only if it is there.
    if op.get_context().dialect.name == "mssql":
        op.execute(mssql_drop_default_ddl("extraction_corrections", "action"))
        op.execute(mssql_drop_default_ddl("extractions", "revision"))
    op.drop_column("extraction_corrections", "action")
    op.drop_column("extractions", "revision")
