"""kb-service's tables, on the shared database under their own migration chain (alembic_version_kb).

A knowledge base belongs to a department team and names its owner; a source brings documents in (file sources only
in this slice, holding file ids, never bytes); a knowledge base reads the sources attached to it. Every row carries
its tenant and its team, and the database holds each transaction to them (kb_0011): every transaction is
`Store.tx()` as `ops_kb_tenant`, and a link, document, version, chunk, change and run take the
team of the base, source or document they belong to.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections import Counter
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from typing import Annotated, Any, ClassVar, Literal, NamedTuple, NotRequired, TypedDict, cast

import sqlalchemy as sa
from pydantic import BeforeValidator, JsonValue
from sqlalchemy import RowMapping
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.exc import DBAPIError, IntegrityError, InterfaceError, NoResultFound, OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from ops_service_kit.errors import Conflict
from ops_service_kit.http import Out
from ops_service_kit.ids import new_id
from ops_service_kit.listing import ListParams
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import json_object
from ops_store import Guarantee, isolation
from ops_store.audit import AUDIT_EVENT, AUDIT_ROUTE
from ops_store.audit import record as record_audit
from ops_store.background import DbHeartbeats, heartbeats_table
from ops_store.database import open_database, reachable
from ops_store.dialect import (
    Vector,
    db_after,
    db_epoch,
    db_now,
    in_one_trip,
    insert_ignore,
    json_named_text,
    lock_key,
    locked,
)
from ops_store.jobs import CLAIMED, DONE, FAILED, QUEUED, Job, Jobs, jobs_table
from ops_store.listing import LISTED, ListPage, list_page
from ops_store.outbox import Event, KbChanged, Poster, Relay, outbox_table, relay
from ops_store.outbox import add as add_event
from ops_store.rows import one, rows
from ops_store.schema import TEAM_OWNED, TENANT_SCOPED, dialect_indexes, team_owned
from ops_store.search import contains
from ops_store.store import Store
from ops_store.team_scope import any_team, team_visible

from .deadlock import rerun_as_victim
from .passage_details import SourceAsSaved, mapped, passage_details
from .words import ENGLISH, LONGEST, words

__all__ = [
    "ROLE",
    "SYSTEM_ROLE",
    "AsyncEngine",
    "KnowledgeStore",
    "engine_for",
    "kb_outbox",
    "metadata",
    "outbox_relay",
    "reachable",
]

logger = get_logger(__name__)
metadata = sa.MetaData()

# The role every kb transaction runs as, which the team policy applies to, and the start-up move's role that reads which
# tenants hold a source (kb_0011).
ROLE = "ops_kb_tenant"
SYSTEM_ROLE = "ops_kb_system"
# The start-up move between file stores reads every tenant's sources before it knows a tenant.
MOVE_TENANTS = "background process: the start-up move between file stores lists the tenants holding a source"
READERS = "a base delete counts the other bases, in any team, reading a source it made; only the count is read"
RETIRED_IDS = "a base create refuses an id a deleted base held in any team; only yes or no is read"

kb_bases = sa.Table(
    "kb_bases",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("name", sa.String(200), nullable=False, info=LISTED),
    sa.Column("slug", sa.String(200), nullable=False),
    sa.Column("description", sa.Text, nullable=False),
    sa.Column("color", sa.String(32), nullable=False),
    # Who answers for what the knowledge base serves; required, so a cited answer always has someone to ask.
    sa.Column("owner", sa.String(200), nullable=False),
    sa.Column("collections", sa.JSON, nullable=False),
    sa.Column("retrieval", sa.JSON, nullable=False),
    # Its answer, sync, access and source-default settings (service.settings_of); null: the defaults (kb_0024).
    sa.Column("settings", sa.JSON),
    sa.Column("created_by", sa.String(200), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_refreshed_at", sa.DateTime(timezone=True)),
    # The template the provisioning service made it from, and how the platform protects it: `system` cannot be
    # changed by a person, `managed` can, and the template's fields come back on the next provisioning run.
    sa.Column("template_id", sa.String(120), info=LISTED),
    sa.Column("protection", sa.String(16)),
    # The base's own documents source, which Add documents adds files to; found by id, so renaming the base or
    # the source never makes a second one. Null until the first Add documents.
    sa.Column("documents_source_id", sa.String(64)),
    # The base's own pages source, which Add a page writes into; found by id for the same reason, and so a source
    # someone adds from Sources under the same name is never taken for it. Null until the first page.
    sa.Column("pages_source_id", sa.String(64)),
    # Rises with each rename or recolour and once more on delete; `kb.changed` carries it (kb_0025).
    sa.Column("revision", sa.Integer, nullable=False, server_default=sa.text("0")),
    # Name uniqueness per team: two of a team's knowledge bases with one name make a grant ambiguous to the person
    # granting it. Another team's names are not seen.
    sa.UniqueConstraint("tenant_id", "team_id", "name", name="uq_kb_bases_name"),
    # The list's `templateId` filter (kb_0028).
    sa.Index("ix_kb_bases_template", "tenant_id", "template_id"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

kb_sources = sa.Table(
    "kb_sources",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("type", sa.String(32), nullable=False, info=LISTED),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("collection", sa.String(120), nullable=False),
    sa.Column("owner", sa.String(200), nullable=False),
    sa.Column("sensitivity", sa.String(16), nullable=False),
    # Who reads the source's documents. `team` is the only value: everyone on the team that uses a base reads all of it.
    # Search and the item routes do not read this column; the team boundary is the row security on the team column.
    sa.Column("access", sa.String(16), nullable=False, server_default="team"),
    sa.Column("status", sa.String(16), nullable=False, info=LISTED),
    sa.Column("tags", sa.JSON, nullable=False),
    # File ids in files-service; the source never holds bytes.
    sa.Column("file_ids", sa.JSON, nullable=False),
    # The name each file was uploaded under here, by file id: a deduplicated blob keeps its first uploader's name.
    # Set by the application: MySQL 8 refuses a literal default on a JSON column (kb_0005).
    sa.Column("file_names", sa.JSON, nullable=True, default=dict),
    # Who wrote each file written through the API (a typed page, a pushed item), by file id.
    sa.Column("file_writers", sa.JSON, nullable=True, default=dict),
    sa.Column("created_by", sa.String(200), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_sync_at", sa.DateTime(timezone=True)),
    sa.Column("last_run_status", sa.String(16)),
    # A "tool" source's reading: plugin, source, its two tools, the connection, the schedule, the watermark and
    # saved cursor of the last sync, and why it is paused; null for a file source.
    sa.Column("config", sa.JSON),
    # Held by the sync running now, so the schedule never starts a second one on the same source.
    sa.Column("lease_until", sa.DateTime(timezone=True)),
    # Who holds the lease (a token per sync or rebuild): only its holder renews or releases it.
    sa.Column("lease_owner", sa.String(64)),
    # Reading, cleaning, splitting, rules and metadata (source_settings.py); null: the kind's defaults.
    sa.Column("settings", sa.JSON),
    # Its health: when a sync last indexed or kept its items, since when its syncs have failed, and how many in a row.
    sa.Column("last_good_sync_at", sa.DateTime(timezone=True)),
    sa.Column("failing_since", sa.DateTime(timezone=True)),
    sa.Column("failures_in_row", sa.Integer, nullable=False, server_default="0"),
    # The sources list filters on these.
    sa.Index("ix_kb_sources_type", "tenant_id", "team_id", "type"),
    sa.Index("ix_kb_sources_status", "tenant_id", "team_id", "status"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

kb_base_sources = sa.Table(
    "kb_base_sources",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("kb_id", sa.String(64), primary_key=True),
    sa.Column("source_id", sa.String(64), primary_key=True),
    sa.ForeignKeyConstraint(
        ["tenant_id", "kb_id"], ["kb_bases.tenant_id", "kb_bases.id"], ondelete="CASCADE", name="fk_kb_link_base"
    ),
    sa.ForeignKeyConstraint(
        ["tenant_id", "source_id"],
        ["kb_sources.tenant_id", "kb_sources.id"],
        ondelete="CASCADE",
        name="fk_kb_link_source",
    ),
    # A source's bases, and the cascade when a source is deleted, without reading every link of the tenant.
    sa.Index("ix_kb_base_sources_source", "tenant_id", "source_id"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)


# A deleted base's id, so a search naming it skips it rather than refusing (agents keep citing their other bases).
kb_retired_bases = sa.Table(
    "kb_retired_bases",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("retired_by", sa.String(200), nullable=False),
    sa.Column("retired_at", sa.DateTime(timezone=True), nullable=False),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

# What the reranker scored one piece of text for one question: kept so the same question over the same piece scores the
# same on every ask (a model's decimals differ run to run) and is not paid for twice. Keyed by digests, so a changed
# piece or a changed model has a new key. A score is a number for text the caller already holds, so the table is held
# to its tenant and not to a team.
kb_rerank_scores = sa.Table(
    "kb_rerank_scores",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("question_digest", sa.String(64), primary_key=True),
    sa.Column("model", sa.String(100), primary_key=True),
    sa.Column("piece_digest", sa.String(64), primary_key=True),
    sa.Column("score", sa.Float(), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    info=TENANT_SCOPED,
)

# What a document is, who wrote it, when, a summary and the claims it makes, each tied to the piece that states it:
# one row per item, replaced when the item has a new version. Held to the item's team, as the item is.
kb_item_cards = sa.Table(
    "kb_item_cards",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("item_id", sa.String(64), primary_key=True),
    sa.Column("version", sa.Integer, nullable=False),
    # The item's content_digest when the card was written: a version with the same text is the same document, so the
    # card is served and not written again. Null only for a card whose item had no digest.
    sa.Column("content_digest", sa.String(80)),
    sa.Column("type", sa.String(80), nullable=False),
    sa.Column("author", sa.String(200), nullable=False),
    sa.Column("doc_date", sa.String(40), nullable=False),
    sa.Column("summary", sa.Text, nullable=False),
    sa.Column("claims", sa.JSON, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

kb_items = sa.Table(
    "kb_items",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("id", sa.String(64), primary_key=True),
    # The Documents table filters on it (uq_kb_items_path leads with it after the tenant).
    sa.Column("source_id", sa.String(64), nullable=False, info=LISTED),
    # One document per name in a source: a file uploaded again under the same name is its next version.
    sa.Column("path", sa.String(400), nullable=False),
    sa.Column("title", sa.String(400), nullable=False, info=LISTED),
    sa.Column("mime", sa.String(120), nullable=False),
    sa.Column("size", sa.Integer, nullable=False, info=LISTED),
    sa.Column("file_id", sa.String(64), nullable=False),
    sa.Column("digest", sa.String(64), nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("status", sa.String(16), nullable=False, info=LISTED),  # pending | reading | indexed | failed
    sa.Column("error_class", sa.String(32)),
    sa.Column("error", sa.Text),
    # Indexed, with pages left unread (no text layer, or past the page limit), and why.
    sa.Column("warning", sa.Text),
    sa.Column("page_count", sa.Integer),
    # The last search that returned the document, stamped at most once a day (usage.py).
    sa.Column("last_used_at", sa.DateTime(timezone=True)),
    sa.Column("chunk_count", sa.Integer, nullable=False),
    sa.Column("owner", sa.String(200), nullable=False, info=LISTED),
    # A person confirmed the document is right; who and when, so the claim can be checked.
    sa.Column("verified", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("verified_by", sa.String(200)),
    sa.Column("verified_at", sa.DateTime(timezone=True)),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("processed_at", sa.DateTime(timezone=True), info=LISTED),
    # Read through a connection's tools: the system's change marker, the item this one is attached to, and its
    # address in the system for a citation.
    sa.Column("marker", sa.String(120)),
    sa.Column("parent_id", sa.String(64)),
    sa.Column("url", sa.Text),
    # How a file source's item was read: the reader version and its OCR settings (reading-1:auto:eng), so a change
    # to either asks for a new reading while a chunk-settings change splits the stored one again.
    sa.Column("read_with", sa.String(120)),
    # How each page of a read file was read, by page number: {"1": "text", "2": "model"}. A citation shows it.
    sa.Column("page_readers", sa.JSON),
    # The digest of the cleaning, splitting and metadata settings its pieces were built under (index_key).
    sa.Column("indexed_with", sa.String(32)),
    # The PDF documents-service drew a Word file or deck into; the item holds a Files reference on it as its source,
    # released with the file (KnowledgeService._let_go_unused).
    sa.Column("rendition_id", sa.String(64)),
    # The digest of its text after cleaning, and the newer item in a base it reads into that holds the same text:
    # search leaves an item out while it names one.
    sa.Column("content_digest", sa.String(80)),
    sa.Column("duplicate_of", sa.String(64)),
    # Where a fetched item sits at its source (a library folder, a space's page tree), and the fields the source gives
    # it, which the source's metadata mapping reads (`field:<name>`).
    sa.Column("folder", sa.String(400)),
    sa.Column("fields", sa.JSON),
    # The version tag its last fetch gave (ETag, md5, revision), sent back so the system answers `unchanged`.
    sa.Column("tag", sa.String(200)),
    # A short digest of each paragraph of its cleaned text, which a website source counts across its pages.
    sa.Column("lines", sa.JSON),
    # Syncs in a row the item answered gone (404 or 410) at its source; at two it is removed and tombstoned.
    sa.Column("gone_count", sa.Integer, nullable=False, server_default="0"),
    # The run that counted the item as reading: a reading that ends after that run moves the count on it and on no
    # other. Null for a read never left waiting, and for one left waiting before this column existed.
    sa.Column("reading_run", sa.String(64)),
    # The day its review is due, set by a verify or directly, and the passed date its owner was last told about.
    sa.Column("review_by", sa.Date),
    sa.Column("review_due_told", sa.Date),
    # A person marked it outdated: search and answers leave it out until the mark is cleared.
    sa.Column("outdated_at", sa.DateTime(timezone=True)),
    sa.Column("outdated_by", sa.String(200)),
    sa.Column("outdated_note", sa.Text),
    # A person retired it: out of search, answers and the default list until restored. A sync leaves the mark.
    sa.Column("retired_at", sa.DateTime(timezone=True)),
    sa.Column("retired_by", sa.String(200)),
    sa.Column("retired_reason", sa.Text),
    sa.ForeignKeyConstraint(
        ["tenant_id", "source_id"],
        ["kb_sources.tenant_id", "kb_sources.id"],
        ondelete="CASCADE",
        name="fk_kb_item_source",
    ),
    sa.UniqueConstraint("tenant_id", "source_id", "path", name="uq_kb_items_path"),
    sa.Index("ix_kb_items_content", "tenant_id", "content_digest"),
    # A source's and a base's documents sort by these.
    sa.Index("ix_kb_items_title", "tenant_id", "team_id", "title"),
    sa.Index("ix_kb_items_status", "tenant_id", "team_id", "status"),
    sa.Index("ix_kb_items_owner", "tenant_id", "team_id", "owner"),
    sa.Index("ix_kb_items_size", "tenant_id", "team_id", "size"),
    sa.Index("ix_kb_items_processed_at", "tenant_id", "team_id", "processed_at"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

kb_usage_since = sa.Table(
    "kb_usage_since",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), primary_key=True),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

# The questions a base could not answer and the answers marked wrong: one row per base and masked question.
kb_unanswered = sa.Table(
    "kb_unanswered",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("kb_id", sa.String(64), nullable=False),
    sa.Column("key", sa.String(64), nullable=False),
    sa.Column("question", sa.Text, nullable=False),
    sa.Column("kind", sa.String(16), nullable=False, info=LISTED),  # unanswered | reported
    sa.Column("reasons", sa.JSON, nullable=False),
    sa.Column("cited", sa.JSON, nullable=False),  # item ids the reported answer cited
    sa.Column("events", sa.JSON, nullable=False),  # the latest event keys counted, so a redelivery adds nothing
    sa.Column("asked", sa.Integer, nullable=False),
    sa.Column("first_asked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("last_asked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("status", sa.String(16), nullable=False, info=LISTED),  # open | solved | discarded
    sa.Column("assignee", sa.String(200), info=LISTED),
    sa.Column("solved_by", sa.String(200)),
    sa.Column("solved_at", sa.DateTime(timezone=True)),
    sa.Column("fixed_item_id", sa.String(64)),
    sa.UniqueConstraint("tenant_id", "kb_id", "key", name="uq_kb_unanswered_key"),
    sa.Index("ix_kb_unanswered_list", "tenant_id", "kb_id", "status", "last_asked_at"),
    sa.Index("ix_kb_unanswered_expiry", "tenant_id", "last_asked_at"),
    sa.Index("ix_kb_unanswered_status", "tenant_id", "team_id", "status"),
    sa.Index("ix_kb_unanswered_kind", "tenant_id", "team_id", "kind"),
    sa.Index("ix_kb_unanswered_assignee", "tenant_id", "team_id", "assignee"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

kb_item_flags = sa.Table(
    "kb_item_flags",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("item_id", sa.String(64), nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),  # outdated | check
    sa.Column("note", sa.Text, nullable=False),
    sa.Column("raised_by", sa.String(200), nullable=False),
    sa.Column("raised_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),  # open | resolved | dismissed
    sa.Column("resolved_by", sa.String(200)),
    sa.Column("resolved_at", sa.DateTime(timezone=True)),
    sa.ForeignKeyConstraint(
        ["tenant_id", "item_id"], ["kb_items.tenant_id", "kb_items.id"], ondelete="CASCADE", name="fk_kb_flag_item"
    ),
    sa.Index(
        "uq_kb_flag_open_person",
        "tenant_id",
        "item_id",
        "raised_by",
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
        mssql_where=sa.text("status = 'open'"),
    ),
    sa.Index("ix_kb_item_flags_item", "tenant_id", "item_id", "status"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

kb_item_versions = sa.Table(
    "kb_item_versions",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("item_id", sa.String(64), primary_key=True),
    sa.Column("version", sa.Integer, primary_key=True),
    sa.Column("file_id", sa.String(64), nullable=False),
    sa.Column("digest", sa.String(64), nullable=False),
    sa.Column("status", sa.String(16), nullable=False),  # current | superseded
    # The user and group ids the source system lets see this version; stored, enforced once per-item access ships.
    sa.Column("allowed", sa.JSON),
    sa.Column("created_by", sa.String(200), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["tenant_id", "item_id"], ["kb_items.tenant_id", "kb_items.id"], ondelete="CASCADE", name="fk_kb_version_item"
    ),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

kb_chunks = sa.Table(
    "kb_chunks",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("item_id", sa.String(64), nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("position", sa.Integer, nullable=False),
    sa.Column("title", sa.String(400), nullable=False),
    sa.Column("section", sa.String(400), nullable=False),
    sa.Column("page", sa.Integer),
    # The last page the text reaches; null for a chunk stored before it was kept.
    sa.Column("page_end", sa.Integer),
    sa.Column("tokens", sa.Integer, nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    # Set when a newer version replaces the item: a withdrawn chunk is never returned, so no answer cites two versions.
    sa.Column("withdrawn_at", sa.DateTime(timezone=True)),
    # The values the source's metadata mapping gives the piece (department, owner, product, ...).
    sa.Column("metadata", sa.JSON),
    sa.ForeignKeyConstraint(
        ["tenant_id", "item_id"], ["kb_items.tenant_id", "kb_items.id"], ondelete="CASCADE", name="fk_kb_chunk_item"
    ),
    # An item's pieces (its detail, a re-index, the cascade when it is deleted) without reading every piece.
    sa.Index("ix_kb_chunks_item", "tenant_id", "item_id"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

# What search matches, apart from what it cites: each piece's own text with its context header, its smaller children
# under parent and child, and the questions written for it. A match on any unit returns its piece (`chunk_id`), once.
kb_units = sa.Table(
    "kb_units",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("chunk_id", sa.String(64), nullable=False),
    sa.Column("item_id", sa.String(64), nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),  # self | child | question | faq
    sa.Column("position", sa.Integer, nullable=False),
    # The document title and section path, which weigh above the unit's own text.
    sa.Column("heading", sa.String(800), nullable=False),
    sa.Column("text", sa.Text, nullable=False),
    sa.Column(
        "tsv",
        TSVECTOR,
        sa.Computed(
            "setweight(to_tsvector('english', coalesce(heading, '')), 'A')"
            " || setweight(to_tsvector('english', text), 'B')",
            persisted=True,
        ),
    ),
    # The language its words were split in (kb_unit_words); null until they are, which on PostgreSQL is always unless
    # `kb_word_table` is on. A unit of common words alone has a language and no rows there.
    sa.Column("word_language", sa.String(32)),
    sa.ForeignKeyConstraint(
        ["tenant_id", "chunk_id"], ["kb_chunks.tenant_id", "kb_chunks.id"], ondelete="CASCADE", name="fk_kb_unit_chunk"
    ),
    # What a word row points at, so none can name another team than its unit's.
    sa.UniqueConstraint("tenant_id", "team_id", "id", name="uq_kb_units_team"),
    sa.Index("ix_kb_units_chunk", "tenant_id", "chunk_id"),
    sa.Index(
        "ix_kb_units_unsplit",
        "tenant_id",
        "id",
        postgresql_include=["team_id"],
        mssql_include=["team_id"],
        postgresql_where=sa.text("word_language IS NULL"),
        mssql_where=sa.text("word_language IS NULL"),
    ),
    # Its GIN index on tsv is the migration's (kb_0016): PostgreSQL's form only, as search runs there.
    info={**TENANT_SCOPED, **TEAM_OWNED, **dialect_indexes("ix_kb_units_tsv")},
)


# The words each index unit is found by, as `words.words` splits them, with the times each occurs in the heading and in
# the text: a heading's weigh more. The one foreign key carries the team, so a unit's words are its own team's and go
# with it; SQL Server allows no second cascading path to the unit.
kb_unit_words = sa.Table(
    "kb_unit_words",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("unit_id", sa.String(64), primary_key=True),
    sa.Column("word", sa.String(LONGEST), primary_key=True),
    sa.Column("in_heading", sa.Integer, nullable=False),
    sa.Column("in_text", sa.Integer, nullable=False),
    sa.ForeignKeyConstraint(
        ["tenant_id", "team_id", "unit_id"],
        ["kb_units.tenant_id", "kb_units.team_id", "kb_units.id"],
        ondelete="CASCADE",
        name="fk_kb_word_unit",
    ),
    # A search looks a question's words up here and reads nothing else of the table. The word comes before the team,
    # since an agent's search names no team.
    sa.Index(
        "ix_kb_unit_words_word",
        "tenant_id",
        "word",
        "team_id",
        "unit_id",
        postgresql_include=["in_heading", "in_text"],
        mssql_include=["in_heading", "in_text"],
    ),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)


# Each index unit's embedding, with the model and width it was made with.
kb_unit_vectors = sa.Table(
    "kb_unit_vectors",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("unit_id", sa.String(64), primary_key=True),
    sa.Column("chunk_id", sa.String(64), nullable=False),
    sa.Column("item_id", sa.String(64), nullable=False),
    sa.Column("model", sa.String(120), nullable=False),
    sa.Column("width", sa.Integer, nullable=False),
    sa.Column("embedding", Vector(), nullable=False),
    sa.Column("embedded_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["tenant_id", "unit_id"], ["kb_units.tenant_id", "kb_units.id"], ondelete="CASCADE", name="fk_kb_vector_unit"
    ),
    sa.Index("ix_kb_unit_vectors_chunk", "tenant_id", "chunk_id"),
    # The HNSW index for the environment's width is made by kb_0021 through ops_store.dialect.
    info={**TENANT_SCOPED, **TEAM_OWNED, **dialect_indexes("ix_kb_unit_vectors_hnsw_")},
)

# A unit whose embedding was asked for and is not stored yet: until `until`, no other pass asks for it. No foreign key
# to the unit: with one, claiming units locks them and deleting units locks their claims, so a pass and a delete can
# each wait for the other. The claim of a unit that went runs out, and the next `take` clears it.
kb_unit_claims = sa.Table(
    "kb_unit_claims",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("unit_id", sa.String(64), primary_key=True),
    sa.Column("owner", sa.String(64), nullable=False),
    sa.Column("until", sa.DateTime(timezone=True), nullable=False),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)


kb_changes = sa.Table(
    "kb_changes",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("item_id", sa.String(64), nullable=False),
    sa.Column("source_id", sa.String(64), nullable=False),
    sa.Column("title", sa.String(400), nullable=False),
    sa.Column("section", sa.String(400), nullable=False),
    sa.Column("from_version", sa.Integer, nullable=False),
    sa.Column("to_version", sa.Integer, nullable=False),
    sa.Column("before", sa.Text, nullable=False),
    sa.Column("after", sa.Text, nullable=False),
    sa.Column("changed_by", sa.String(200), nullable=False),
    sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    # sync: a version a sync applied; faq: a drafted question-and-answer pair waiting for, or past, review.
    sa.Column("origin", sa.String(16), nullable=False, server_default="sync"),
    # applied (a sync's); pending, approved, rejected, superseded or source_changed (a draft's).
    sa.Column("status", sa.String(16), nullable=False, server_default="applied"),
    # A draft's question, answer and quote, its section path and digest, and where the quote sits in its piece.
    sa.Column("detail", sa.JSON),
    sa.Column("decided_by", sa.String(200)),
    sa.Column("decided_at", sa.DateTime(timezone=True)),
    # The reviewer's reason given with an approval or rejection; null when none was given.
    sa.Column("decision_reason", sa.String(500)),
    # No foreign key to the item: the record of who changed what outlives the document's removal.
    sa.Index("ix_kb_changes_at", "tenant_id", "changed_at"),
    sa.Index("ix_kb_changes_item_origin", "tenant_id", "item_id", "origin"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)


# A change row as it leaves the store: every column but the tenant and team, which the caller already holds.
CHANGE = tuple(col for col in kb_changes.c if col.name not in ("tenant_id", "team_id"))

kb_runs = sa.Table(
    "kb_runs",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("source_id", sa.String(64), nullable=False),
    sa.Column("trigger", sa.String(16), nullable=False),  # manual | schedule | full | retry | settings | pushed
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, info=LISTED),
    sa.Column("duration_sec", sa.Float(), nullable=False),
    sa.Column("status", sa.String(16), nullable=False, info=LISTED),
    sa.Column("counts", sa.JSON, nullable=False),
    sa.Column("errors", sa.JSON, nullable=False),
    sa.Column("log", sa.JSON, nullable=False),
    # The documents a sync added, updated and removed (RunDocuments); null on a run from before it was kept.
    sa.Column("documents", sa.JSON(none_as_null=True)),
    sa.Column("started_by", sa.String(200), nullable=False),
    # A run in the background is written when it starts (status running) and again when it ends.
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    # Who asked a running rebuild to stop; it stops between two items.
    sa.Column("cancelled_by", sa.String(200)),
    # The job that runs it (ops_store.jobs, keyed by the run's id): null on a run made before runs were jobs.
    sa.Column("job_kind", sa.String(16)),
    sa.Column("queued_at", sa.DateTime(timezone=True)),
    sa.Column("job_options", sa.JSON),
    # The try running or waited for, and when a failed one is tried again.
    sa.Column("attempt", sa.Integer),
    sa.Column("next_try_at", sa.DateTime(timezone=True)),
    sa.ForeignKeyConstraint(
        ["tenant_id", "source_id"],
        ["kb_sources.tenant_id", "kb_sources.id"],
        ondelete="CASCADE",
        name="fk_kb_run_source",
    ),
    sa.Index("ix_kb_runs_source", "tenant_id", "source_id", "started_at"),
    # A source's runs sort by start time and filter by status.
    sa.Index("ix_kb_runs_started_at", "tenant_id", "team_id", "started_at"),
    sa.Index("ix_kb_runs_status", "tenant_id", "team_id", "status"),
    # One run of each kind waits per source: a second ask, from any server, gets the one already queued. A run waiting
    # for its next try has started, so it does not count.
    sa.Index(
        "uq_kb_runs_queued",
        "tenant_id",
        "source_id",
        "job_kind",
        unique=True,
        postgresql_where=sa.text("status = 'queued' AND attempt IS NULL"),
        mssql_where=sa.text("status = 'queued' AND attempt IS NULL"),
    ),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)

kb_jobs = jobs_table(metadata, "kb_jobs", info={**TENANT_SCOPED, **team_owned("team")})
# Their own MetaData: the table holds no tenant data, and every table of `metadata` is a team or tenant table.
heartbeat_metadata = sa.MetaData()
kb_heartbeats = heartbeats_table(heartbeat_metadata, "kb_heartbeats")

# The job this task works for: every store transaction it opens first holds the job's row, so a worker that lost its
# lease writes nothing (ops_store.jobs.LeaseLost).
HELD: ContextVar[tuple[Jobs, Job] | None] = ContextVar("kb_held_job", default=None)
JOB_LEASE_S = 90.0
# What a statement raises when the database did not answer or dropped the connection.
DATABASE_AWAY = (OperationalError, InterfaceError)
# Columns of a run that are the job's, never shown.
_HIDDEN = ("tenant_id", "team_id", "started_by", "job_kind", "queued_at", "job_options")
# Every status a run (`kb_runs.status`) holds. What reads a run by its status (`store.jobs.STATE_OF`) is checked
# against this list, and a writer's status is typed by it.
RunStatus = Literal["queued", "running", "success", "partial", "skipped", "failed", "cancelled"]
# The statuses of a run that has not ended.
WAITING: tuple[RunStatus, ...] = ("queued", "running")
# A run a later ask joins: it has not started, and is not waiting to try again after a failure.
WAITS = sa.and_(kb_runs.c.status == "queued", kb_runs.c.attempt.is_(None))
# How often an ask reads again when the run it would join starts, or another server queues one, in the same moment.
QUEUE_READS = 4
# A run queued longer than this with no run ahead of it is waiting for a worker.
WORKER_WAIT = timedelta(seconds=60)


def jobs_for(engine: AsyncEngine, owner: str, *, slots: int = 1) -> Jobs:
    """The knowledge job queue as one worker (`owner`) sees it."""
    return Jobs(engine, kb_jobs, owner, JOB_LEASE_S, slots=slots, role=SYSTEM_ROLE)


def heartbeats(engine: AsyncEngine) -> DbHeartbeats:
    """The heartbeat store every kb worker writes to, as the system role."""
    return DbHeartbeats(engine, kb_heartbeats, role=SYSTEM_ROLE)


# The audit entries of settings changes, written in the transaction of the change and relayed to platform-service's
# one audit log (ops_store.audit); read across tenants by the relay as ops_kb_system.
kb_outbox = outbox_table(metadata, "kb_outbox", info=TENANT_SCOPED)

# Where kb_outbox's events go: an audit entry to platform-service's account audit log (`audit:create`), its team in the
# token alone; every other event (a source that keeps failing, a knowledge base changed) to agents-service's
# /v1/events (`events:emit`), where the workflows that listen to it run.
RELAY_ROUTES = {AUDIT_EVENT: ("platform",), "*": ("agents",)}


def outbox_relay(engine: AsyncEngine, targets: Mapping[str, Poster]) -> Relay:
    """kb_outbox's relay to the services in `targets` ("platform", "agents"); one this installation does not run is
    left out, and its events are delivered by doing nothing."""
    return relay(
        engine,
        kb_outbox,
        routes=RELAY_ROUTES,
        targets=targets,
        role=SYSTEM_ROLE,
        team_in_token=frozenset({"platform"}),
        path_by_target={"platform": AUDIT_ROUTE},
    )


class ItemSettled(Exception):
    """The item left the status a write was guarded on, or was deleted: another worker settled it first."""


class SourceGone(ItemSettled):
    """The source of the document being written was deleted, with the document, while the write waited for it."""


class TeamBusy(Exception):
    """A rebuild the schedule started for the team still waits or runs, so another is not queued beside it."""


class UnitWrite(TypedDict):
    """One way a new piece is searched (its own text, a child, a question), as `pieces` builds it."""

    tenant_id: str
    id: str
    chunk_id: str
    item_id: str
    kind: str
    position: int
    heading: str
    text: str


class UnitStored(UnitWrite):
    team_id: str


class PieceFields(TypedDict):
    tenant_id: str
    id: str
    item_id: str
    version: int
    position: int
    title: str
    section: str
    page: int | None
    page_end: int | None
    tokens: int
    text: str
    metadata: dict[str, str] | None


class PieceWrite(PieceFields):
    """A new piece of an item with the units it is searched as, as `pieces` builds it."""

    units: list[UnitWrite]


class PieceStored(PieceFields):
    """A piece as kb_chunks holds it, in the team it is written in."""

    team_id: str


def _with_team(chunks: list[PieceWrite], team: str) -> tuple[list[PieceStored], list[UnitStored]]:
    """Pieces and their index units (each piece's `units`), both in the team they are written in."""
    rows: list[PieceStored] = []
    units: list[UnitStored] = []
    for ch in chunks:
        rows.append(
            PieceStored(
                tenant_id=ch["tenant_id"],
                id=ch["id"],
                item_id=ch["item_id"],
                version=ch["version"],
                position=ch["position"],
                title=ch["title"],
                section=ch["section"],
                page=ch["page"],
                page_end=ch["page_end"],
                tokens=ch["tokens"],
                text=ch["text"],
                metadata=ch["metadata"],
                team_id=team,
            )
        )
        units += [UnitStored(**u, team_id=team) for u in ch["units"]]
    return rows, units


# Word rows sent in one trip: SQL Server's driver holds each trip whole in memory, at each column's full width.
WORDS_PER_TRIP = 5_000


class UnitToSplit(NamedTuple):
    """A stored unit whose words are to be written."""

    tenant_id: str
    team_id: str
    id: str
    heading: str
    text: str


class WordWrite(TypedDict):
    """One word of a unit, as kb_unit_words holds it."""

    tenant_id: str
    team_id: str
    unit_id: str
    word: str
    in_heading: int
    in_text: int


def _words_of(units: Sequence[UnitToSplit]) -> list[WordWrite]:
    found: list[WordWrite] = []
    for u in units:
        heading, text = words(u.heading), words(u.text)
        found += [
            WordWrite(
                tenant_id=u.tenant_id,
                team_id=u.team_id,
                unit_id=u.id,
                word=word,
                in_heading=heading[word],
                in_text=text[word],
            )
            for word in sorted(heading.keys() | text.keys())
        ]
    return found


async def write_words(c: AsyncConnection, units: Sequence[UnitToSplit]) -> None:
    """The words of units that have none. Split in a thread: a long document's take a second or more."""
    for some in batched(await asyncio.to_thread(_words_of, units), WORDS_PER_TRIP):
        await c.execute(in_one_trip(sa.insert(kb_unit_words)), list(some))


async def add_units(c: AsyncConnection, units: Sequence[UnitStored]) -> None:
    """Writes index units, on SQL Server with their words: every insert of a unit goes through here, so its search,
    which reads them, never finds one without. PostgreSQL searches without them; `ops_kb.word_fill` may add them."""
    if not units:
        return
    split = c.dialect.name == "mssql"
    await c.execute(sa.insert(kb_units), [{**u, "word_language": ENGLISH if split else None} for u in units])
    if not split:
        return
    await write_words(c, [UnitToSplit(u["tenant_id"], u["team_id"], u["id"], u["heading"], u["text"]) for u in units])


# Word rows one delete takes at most, and pieces: SQL Server locks each row, and from about 5,000 it locks the whole
# table instead, where every team's writes wait.
WORDS_PER_DELETE = 2_000
PIECES_PER_DELETE = 200


async def hold_items(c: AsyncConnection, tenant: str, item_ids: Sequence[str]) -> None:
    """Holds the documents' rows until the transaction ends. Every write or delete of a document's pieces, units or
    vectors takes its row first (and its source's row before it, when it takes that too), so two of them wait in turn
    and do not deadlock. One key at a time, in id order."""
    if not item_ids:
        return
    i = kb_items
    hold = sa.update(i).where(i.c.tenant_id == tenant, i.c.id == sa.bindparam("held_id")).values(title=i.c.title)
    await c.execute(in_one_trip(hold), [{"held_id": x} for x in sorted(item_ids)])


async def _delete_pieces(c: AsyncConnection, tenant: str, *of: sa.ColumnElement[bool]) -> int:
    """Deletes the pieces `of` names, with their units, words and vectors, a few in each statement; how many. Every
    delete of many pieces goes through here, its caller holding their documents (`hold_items`)."""
    ch, u, w = kb_chunks, kb_units, kb_unit_words
    of = (ch.c.tenant_id == tenant, *of, team_visible(ch))
    units = sa.and_(u.c.tenant_id == ch.c.tenant_id, u.c.chunk_id == ch.c.id, team_visible(u))
    held = sa.and_(w.c.tenant_id == u.c.tenant_id, w.c.unit_id == u.c.id, team_visible(w))
    q = (
        sa.select(ch.c.id, sa.func.count(w.c.word))
        .select_from(ch.outerjoin(u, units).outerjoin(w, held))
        .where(*of)
        .group_by(ch.c.id)
        .order_by(ch.c.id)
    )
    deleted, some, words = 0, list[str](), 0

    async def drop() -> int:
        return (await c.execute(sa.delete(ch).where(*of, ch.c.id.in_(some)))).rowcount if some else 0

    for piece, size in (await c.execute(q)).all():
        if some and (words + size > WORDS_PER_DELETE or len(some) == PIECES_PER_DELETE):
            deleted += await drop()
            some, words = [], 0
        some.append(piece)
        words += size
    return deleted + await drop()


# What a kept piece takes from the new split: where it sits and the version it now belongs to.
MOVED: tuple[Literal["version", "position", "title", "section", "page", "page_end", "metadata", "tokens"], ...] = (
    "version",
    "position",
    "title",
    "section",
    "page",
    "page_end",
    "metadata",
    "tokens",
)


def _piece_key(text: str, units: list[tuple[str, str]]) -> str:
    """What decides a piece is unchanged: its text and what it is searched as (an approved FAQ unit aside, which
    belongs to the review, not the split)."""
    body = "\x1f".join([" ".join(text.split()), *sorted(f"{k}\x1e{t}" for k, t in units if k != "faq")])
    return hashlib.sha256(body.encode()).hexdigest()


# Ids in one statement, under SQL Server's 2100 parameters.
IDS_PER_STATEMENT = 500


async def _keep_unchanged(
    c: AsyncConnection, tenant: str, item_id: str, chunks: list[PieceStored], units: list[UnitStored]
) -> tuple[list[PieceStored], list[UnitStored]]:
    """Withdraws the item's live pieces a new split does not keep, and keeps those it does: a new piece with the same
    text and units as a live one takes over that row (its id, units and vectors), with its new place and version, so a
    changed page re-embeds only the pieces that changed. Returns the pieces and units still to insert.

    The caller has updated the item's row in this transaction, so no other writer adds or withdraws its pieces between
    the read here and the writes. Every write of a piece names one key, pieces withdrawn in key order: given a
    predicate on the item, or a list of more than a few ids, SQL Server scans the key and waits on another item's rows,
    so two rebuilds deadlock."""
    ch, u = kb_chunks, kb_units
    live = (
        await c.execute(
            sa.select(ch.c.id, ch.c.text).where(
                ch.c.tenant_id == tenant, ch.c.item_id == item_id, ch.c.withdrawn_at.is_(None), team_visible(ch)
            )
        )
    ).all()
    held: dict[str, list[tuple[str, str]]] = {}
    for some in batched(sorted(str(r[0]) for r in live), IDS_PER_STATEMENT):
        for chunk_id, kind, text in (
            await c.execute(
                sa.select(u.c.chunk_id, u.c.kind, u.c.text).where(
                    u.c.tenant_id == tenant, u.c.chunk_id.in_(some), team_visible(u)
                )
            )
        ).all():
            held.setdefault(str(chunk_id), []).append((str(kind), str(text)))
    free: dict[str, list[str]] = {}
    for chunk_id, text in live:
        free.setdefault(_piece_key(str(text), held.get(str(chunk_id), [])), []).append(str(chunk_id))
    units_of: dict[str, list[UnitStored]] = {}
    for unit in units:
        units_of.setdefault(str(unit["chunk_id"]), []).append(unit)
    insert: list[PieceStored] = []
    kept: set[str] = set()
    for row in chunks:
        mine = units_of.get(str(row["id"]), [])
        same = free.get(_piece_key(str(row["text"]), [(str(x["kind"]), str(x["text"])) for x in mine]))
        if same:
            old = same.pop()
            kept.add(old)
            moved = {k: row[k] for k in MOVED}
            await c.execute(sa.update(ch).where(ch.c.tenant_id == tenant, ch.c.id == old).values(**moved))
        else:
            insert.append(row)
    if gone := sorted(str(r[0]) for r in live if str(r[0]) not in kept):
        withdraw = sa.update(ch).where(ch.c.tenant_id == tenant, ch.c.id == sa.bindparam("gone_id"))
        withdraw = in_one_trip(withdraw.values(withdrawn_at=db_now()))
        await c.execute(withdraw, [{"gone_id": x} for x in gone])
    ids = {str(r["id"]) for r in insert}
    return insert, [x for x in units if str(x["chunk_id"]) in ids]


# The details a passage takes from its source, each by the source column a save changes it with.
_SOURCE_DETAILS = {"department": "collection", "sensitivity": "sensitivity", "owner": "owner"}


def _source_details(source: SourceAsSaved, fields: Mapping[str, JsonValue] | None) -> dict[str, str]:
    """What a document's passages take from their source (`_SOURCE_DETAILS`). Every write of those details goes
    through here, with the source read under its hold (`_hold_source`) and the document's fields read from its row, so
    no caller's earlier reading of either reaches a passage."""
    now = passage_details(source, fields)
    return {k: now[k] for k in _SOURCE_DETAILS if k in now}


async def _as_the_source_stands(
    c: AsyncConnection, tenant: str, item_id: str, source: SourceAsSaved, chunks: list[PieceWrite]
) -> list[PieceWrite]:
    """A document's new passages with what they take from their source. Its row is written first, so `fields` are
    those of the version being written."""
    i = kb_items
    q = sa.select(i.c.fields).where(i.c.tenant_id == tenant, i.c.id == item_id, team_visible(i))
    details = _source_details(source, (await c.execute(q)).scalar_one())
    stood: list[PieceWrite] = []
    for chunk in chunks:
        piece = chunk.copy()
        piece["metadata"] = {**(piece["metadata"] or {}), **details}
        stood.append(piece)
    return stood


class _PieceDetails(TypedDict):
    """One passage of `_write_passage_details`: the key it is written by and its details."""

    piece_id: str
    details: dict[str, JsonValue]


async def _write_passage_details(
    c: AsyncConnection, tenant: str, source_id: str, source: SourceAsSaved, *, item_id: str | None = None
) -> None:
    """Rewrites what a passage takes from its source (`_source_details`) on the passages of the source's documents,
    and leaves every other detail of a passage as it is. With `item_id`, one document whose fields changed: every
    detail the source maps follows them too, and one they no longer give goes."""
    i, ch = kb_items, kb_chunks
    one_document = [] if item_id is None else [i.c.id == item_id]
    followed: set[str] = set() if item_id is None else {*_SOURCE_DETAILS, *(m.key for m in mapped(source))}
    q = (
        sa.select(ch.c.id, ch.c.item_id, ch.c.metadata, i.c.fields)
        .join(i, sa.and_(i.c.tenant_id == ch.c.tenant_id, i.c.id == ch.c.item_id))
        .where(ch.c.tenant_id == tenant, i.c.source_id == source_id, *one_document, team_visible(ch), team_visible(i))
        .order_by(ch.c.id)
    )
    documents = sa.select(i.c.id).where(
        i.c.tenant_id == tenant, i.c.source_id == source_id, *one_document, team_visible(i)
    )
    write = sa.update(ch).where(ch.c.tenant_id == tenant, ch.c.id == sa.bindparam("piece_id"))
    write = in_one_trip(write.values(metadata=sa.bindparam("details")))
    # The document rows first, in id order, as every write of a document takes them, then each passage by its own key
    # (`_keep_unchanged`): taken passages first, this and a rebuild wait for each other.
    await hold_items(c, tenant, (await c.execute(documents)).scalars().all())
    writes: list[_PieceDetails] = []
    of_item: dict[str, Mapping[str, str]] = {}
    for chunk_id, document_id, held, fields in (await c.execute(q)).all():
        if document_id not in of_item:
            of_item[document_id] = passage_details(source, fields) if followed else _source_details(source, fields)
        now = dict(held or {})
        new = {**{k: v for k, v in now.items() if k not in followed}, **of_item[document_id]}
        if new != now:
            writes.append({"piece_id": chunk_id, "details": new})
    if writes:
        await c.execute(write, writes)


# A draft's statuses that still wait for its knowledge owner; every other status is resolved.
DECIDABLE = ("pending", "source_changed")


class BaseName(Out):
    id: str
    name: str


class BaseOption(Out):
    id: str
    name: str
    description: str
    owner: str


class ChunkRow(Out):
    """A live piece of an item, as its detail and a re-sync's change read it."""

    id: str
    position: int
    section: str
    page: int | None
    page_end: int | None
    tokens: int
    text: str
    metadata: dict[str, JsonValue] | None


class UnitRow(Out):
    """What one piece is searched as: its own text, a child or a likely question."""

    chunk_id: str
    kind: str
    position: int
    text: str


class ItemPlaceRow(Out):
    id: str
    path: str
    title: str
    settings: dict[str, JsonValue] | None


class VersionRow(Out):
    version: int
    digest: str
    status: str
    allowed: list[JsonValue] | None
    created_at: datetime


class ChangeRow(Out):
    """A change in the Changes queue: a version a sync applied or holds for review, or a drafted FAQ pair."""

    id: str
    item_id: str
    source_id: str
    title: str
    section: str
    from_version: int
    to_version: int
    before: str
    after: str
    changed_by: str
    changed_at: datetime
    origin: str
    status: str
    detail: dict[str, JsonValue] | None
    decided_by: str | None
    decided_at: datetime | None
    decision_reason: str | None


def _whole_counts(value: object) -> object:
    """A run's counts as whole numbers. A row an older build wrote may hold a count as a decimal (2.0), a string
    ("3") or null: a number is kept as its whole part, anything else is left out, so its run list still answers."""
    if not isinstance(value, dict):
        return value
    out: dict[str, int] = {}
    for k, v in cast(dict[object, object], value).items():
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, int | float):
            out[str(k)] = int(v)
        elif isinstance(v, str) and v.strip().lstrip("-").isdigit():
            out[str(k)] = int(v.strip())
    return out


class BaseRow(Out):
    """A knowledge base as stored, but the tenant, which the caller already holds."""

    id: str
    team_id: str
    name: str
    slug: str
    description: str
    color: str
    owner: str
    collections: list[str]
    retrieval: dict[str, JsonValue]
    settings: dict[str, JsonValue] | None
    created_by: str
    created_at: datetime
    last_refreshed_at: datetime | None
    template_id: str | None
    protection: str | None
    documents_source_id: str | None
    # A nullable column: a base made before it existed, or built in memory by a caller that has none, holds no pages
    # source.
    pages_source_id: str | None = None
    revision: int


# Every column of kb_bases but the tenant.
BASE_COLUMNS = [c for c in kb_bases.c if c.name != "tenant_id"]


class SourceRow(Out):
    """A source as stored, but the tenant, with `item_counts` (its documents by status, and `chunks` indexed) and the
    database's clock when it was read (`db_now`), which a lease is judged by."""

    id: str
    team_id: str
    type: str
    name: str
    collection: str
    owner: str
    sensitivity: str
    access: str
    status: str
    tags: list[str]
    file_ids: list[str]
    file_names: dict[str, str] | None
    file_writers: dict[str, str] | None = None
    created_by: str
    created_at: datetime
    last_sync_at: datetime | None
    last_run_status: str | None
    config: dict[str, JsonValue] | None
    lease_until: datetime | None
    lease_owner: str | None
    settings: dict[str, JsonValue] | None
    last_good_sync_at: datetime | None
    failing_since: datetime | None
    failures_in_row: int
    db_now: datetime
    item_counts: dict[str, int]


# Every column of kb_sources but the tenant.
SOURCE_COLUMNS = [c for c in kb_sources.c if c.name != "tenant_id"]


class RunRow(Out):
    """One sync run of a source: running, or ended with its counts, errors and log."""

    id: str
    source_id: str
    trigger: str
    started_at: datetime
    duration_sec: float
    status: str
    counts: Annotated[dict[str, int], BeforeValidator(_whole_counts)]
    errors: list[JsonValue]
    log: list[JsonValue]
    documents: dict[str, JsonValue] | None = None
    finished_at: datetime | None = None
    cancelled_by: str | None = None
    attempt: int | None = None
    next_try_at: datetime | None = None
    # What a queued run waits for: the source's running run, or a worker that has not taken it for a minute.
    waiting: str | None = None


class JobRun(Out):
    """What a worker reads of the run its job names."""

    source_id: str
    trigger: str
    status: str
    started_by: str
    job_options: dict[str, JsonValue] | None = None
    counts: Annotated[dict[str, int], BeforeValidator(_whole_counts)]
    log: list[str]


class CardWrite(TypedDict):
    """A document card as the model wrote it, its claims tied to the item's stored pieces."""

    type: str
    author: str
    doc_date: str
    summary: str
    claims: list[JsonValue]


class CardRow(Out):
    """An item's stored card and the version and text (`content_digest`) it was written for."""

    version: int
    content_digest: str | None
    type: str
    author: str
    doc_date: str
    summary: str
    claims: list[JsonValue]


# An item's status describes its newest file; in these, the version indexed before it may still answer.
NEWEST_NOT_INDEXED = ("reading", "failed")
# `duplicate_of` on a skipped copy while its newer file is read or has failed. Any other value there hides nothing:
# the document it names may be gone, or out of the base that is searched.
SKIPPED_COPY = ""
ANSWERING_STATUSES = ("indexed", *NEWEST_NOT_INDEXED)


def answering(i: sa.FromClause) -> sa.ColumnElement[bool]:
    """Whether the item `i` (`kb_items` or an alias of it) answers: the search lanes, the copy that hides another and
    what pages say of copies all take it (`ItemRow.answers` is the same for a row already read). An item's status
    describes its newest file, so one being read or failed still answers from its live pieces."""

    def fixed(value: str | int) -> sa.BindParameter[Any]:
        # Written into the statement, so the planner of a prepared search knows how many documents they keep.
        return sa.literal(value, literal_execute=True)

    return sa.and_(
        i.c.status.in_([fixed(s) for s in ANSWERING_STATUSES]),
        i.c.chunk_count > fixed(0),
        i.c.retired_at.is_(None),
        sa.or_(i.c.duplicate_of.is_(None), i.c.duplicate_of != fixed(SKIPPED_COPY)),
    )


class ItemRow(Out):
    """A document of a source: its file, current version, reading state and what its fetch and index were built
    from. `team_id` stays: the schedule reads which team's file each waiting item belongs to."""

    team_id: str
    id: str
    source_id: str
    path: str
    title: str
    mime: str
    size: int
    file_id: str
    digest: str
    version: int
    status: str
    error_class: str | None
    error: str | None
    warning: str | None
    page_count: int | None
    chunk_count: int
    owner: str
    verified: bool
    verified_by: str | None
    verified_at: datetime | None
    created_at: datetime
    processed_at: datetime | None
    marker: str | None
    parent_id: str | None
    url: str | None
    read_with: str | None
    page_readers: dict[str, str] | None = None
    indexed_with: str | None
    rendition_id: str | None = None
    content_digest: str | None
    duplicate_of: str | None
    folder: str | None
    fields: dict[str, JsonValue] | None
    tag: str | None
    lines: list[JsonValue] | None
    reading_run: str | None = None
    gone_count: int
    review_by: date | None = None
    review_due_told: date | None = None
    outdated_at: datetime | None = None
    retired_at: datetime | None = None
    retired_by: str | None = None
    retired_reason: str | None = None
    outdated_by: str | None = None
    outdated_note: str | None = None
    # Whether the read found an open flag, so a page with none reads no flags; true where the read did not ask.
    has_flags: bool = True
    last_used_at: datetime | None = None
    current_file_id: str | None = None

    @property
    def answers(self) -> bool:
        """`answering` for this row."""
        return (
            self.status in ANSWERING_STATUSES
            and self.chunk_count > 0
            and self.retired_at is None
            and self.duplicate_of != SKIPPED_COPY
        )

    @property
    def answering_file_id(self) -> str:
        """The file of the version that answers. `file_id` is the newest one; while that is being read or has failed,
        an earlier version's pieces stay live and its file is the current version's. Empty when that file is not
        known: the current version names none, or none is recorded and the newest file was never indexed."""
        if self.current_file_id == "":
            return ""
        if self.status in NEWEST_NOT_INDEXED and self.chunk_count:
            return self.current_file_id or ""
        return self.file_id


class FlagRow(Out):
    id: str
    item_id: str
    kind: str
    note: str
    raised_by: str
    raised_at: datetime
    status: str


# Every column of kb_items but the tenant, which the caller already holds.
# The columns a list of documents sorts on (`sortBy`), by the names the documents are answered with.
ITEM_SORTS: dict[str, sa.ColumnElement[Any]] = {
    "title": kb_items.c.title,
    "status": kb_items.c.status,
    "sizeBytes": kb_items.c.size,
    "processedAt": kb_items.c.processed_at,
}
ITEM_COLUMNS = [
    *(c for c in kb_items.c if c.name != "tenant_id"),
    sa.select(kb_item_versions.c.file_id)
    .where(
        kb_item_versions.c.tenant_id == kb_items.c.tenant_id,
        kb_item_versions.c.item_id == kb_items.c.id,
        kb_item_versions.c.status == "current",
    )
    .correlate(kb_items)
    .scalar_subquery()
    .label("current_file_id"),
]


def _has_flags(tenant: str) -> sa.Label[bool]:
    f = kb_item_flags
    open_flag = sa.exists().where(
        f.c.tenant_id == tenant, f.c.item_id == kb_items.c.id, f.c.status == "open", team_visible(f)
    )
    return sa.case((open_flag, sa.true()), else_=sa.false()).label("has_flags")


class SameText(Out):
    """An indexed document of a base this one shares, holding the same text."""

    id: str
    title: str
    source_id: str
    processed_at: datetime | None


class TextCopy(Out):
    """A document that can answer with its text, in one of the bases that read it, with what that base's scope is
    judged by."""

    id: str
    content_digest: str
    title: str
    source_id: str
    source_name: str
    collection: str
    tags: list[str]
    kb_id: str
    retrieval: dict[str, JsonValue]
    base_settings: dict[str, JsonValue] | None
    outdated_at: datetime | None
    processed_at: datetime | None
    created_at: datetime


def copy_order(copy: TextCopy) -> tuple[datetime, str]:
    """Which copy of a text answers in a base: the greatest, so the last one processed. Search orders them the same way
    (`scope.last_copy`)."""
    return (copy.processed_at or copy.created_at, copy.id)


class CopyName(Out):
    """The item a duplicate repeats, by the names a person knows it by."""

    id: str
    title: str
    source_name: str


class ChangePage(NamedTuple):
    rows: list[ChangeRow]
    total: int
    views: dict[str, int]
    origins: dict[str, int]


class SourcePage(NamedTuple):
    """A page of sources (`page["data"]` the rows as read), with each row's item counts, the bases each feeds by
    source id, and the ids with a run going."""

    page: ListPage
    sources: list[SourceRow]
    feeds: dict[str, list[BaseRow]]
    running: set[str]


async def _item_counts(c: AsyncConnection, tenant: str, ids: list[str] | None) -> dict[str, dict[str, int]]:
    """Each source's documents by status, `chunks` for its indexed ones and how many of them are `retired`, from its
    items; every source's when `ids` is None."""
    i = kb_items.c
    counted = (
        sa.select(
            i.source_id,
            i.status,
            sa.func.count().label("n"),
            sa.func.coalesce(sa.func.sum(i.chunk_count), 0),
            sa.func.count(i.retired_at),
        )
        .where(i.tenant_id == tenant, team_visible(kb_items))
        .group_by(i.source_id, i.status)
    )
    if ids is not None:
        counted = counted.where(i.source_id.in_(ids))
    counts: dict[str, dict[str, int]] = {}
    for source_id, status, n, chunks, retired in await c.execute(counted):
        mine = counts.setdefault(str(source_id), {})
        mine[str(status)] = int(n)
        if status == "indexed":
            mine["chunks"] = int(chunks)
        if retired:
            mine["retired"] = mine.get("retired", 0) + int(retired)
    return counts


# The console's word for an item being read.
SHOWN_STATUS = {"reading": "processing"}
# An item's status as the lists filter and count it.
SHOWN_ITEM_STATUS = sa.case(
    *((kb_items.c.status == stored, name) for stored, name in SHOWN_STATUS.items()), else_=kb_items.c.status
)


def _word(word: str) -> sa.ColumnClause[str]:
    """A fixed word written into the statement, not bound: a GROUP BY must name the same expression the select does,
    and two bound copies of one value are two parameters to the database."""
    return sa.literal_column(f"'{word}'", sa.String())


def base_health(problems: int, refreshed: bool) -> str:
    """A knowledge base's health word: degraded while a source it reads has a failed document, fails to sync or needs
    its connection signed in again (`problems` counts them), else never when it has not been refreshed, else healthy.
    Problems come first: a base whose documents all failed has no refresh time, and "never" would hide why.
    `base_page` counts its Health facet in SQL in this same order, so the facet and the row (`service._base`) give one
    answer for one base."""
    return "degraded" if problems else "healthy" if refreshed else "never"


class BasePage(NamedTuple):
    """A page of knowledge bases (`page["data"]` the rows as read), with the source ids each reads and those
    sources."""

    page: ListPage
    bases: list[BaseRow]
    links: dict[str, list[str]]
    sources: list[SourceRow]


async def _sources_in(c: AsyncConnection, tenant: str, ids: list[str] | None) -> list[SourceRow]:
    """The team's sources, or those of `ids`, each with its item counts."""
    q = sa.select(*SOURCE_COLUMNS, db_now().label("db_now")).where(
        kb_sources.c.tenant_id == tenant, team_visible(kb_sources)
    )
    if ids is not None:
        q = q.where(kb_sources.c.id.in_(ids))
    rows = [dict(r) for r in (await c.execute(q)).mappings()]
    counts = await _item_counts(c, tenant, ids)
    return [SourceRow.model_validate({**r, "item_counts": counts.get(r["id"], {})}) for r in rows]


class AuditEntry(TypedDict):
    """A settings change for the account's audit log: who, what and which fields changed, each before and after."""

    actor: str
    action: str
    target_kind: str
    target_id: str
    summary: str
    detail: dict[str, JsonValue]


class NewBase(TypedDict):
    """The columns of a knowledge base row to insert; the revision starts at 0 and the documents source is set later."""

    tenant_id: str
    id: str
    team_id: str
    name: str
    slug: str
    description: str
    color: str
    owner: str
    collections: list[str]
    retrieval: dict[str, JsonValue]
    settings: NotRequired[dict[str, JsonValue] | None]
    created_by: str
    created_at: datetime
    last_refreshed_at: datetime | None
    template_id: str | None
    protection: NotRequired[str | None]


class BaseChanges(TypedDict, total=False):
    """The columns of a knowledge base a change sets; the ones it names only."""

    template_id: str
    protection: str
    name: str
    slug: str
    owner: str
    description: str
    color: str
    collections: list[str]
    retrieval: dict[str, JsonValue]
    settings: dict[str, JsonValue]
    documents_source_id: str
    pages_source_id: str


class NewSource(TypedDict):
    """The columns of a source row to insert; a lease, the last sync and the failure counts start empty."""

    tenant_id: str
    id: str
    team_id: str
    type: str
    name: str
    collection: str
    owner: str
    sensitivity: str
    # Left out, the column's default (`team`) applies.
    access: NotRequired[str]
    status: str
    tags: list[str]
    file_ids: list[str]
    file_names: dict[str, str] | None
    created_by: str
    created_at: datetime
    last_sync_at: NotRequired[datetime | None]
    last_run_status: NotRequired[str | None]
    config: NotRequired[dict[str, JsonValue] | None]
    settings: NotRequired[dict[str, JsonValue] | None]


class SourceChanges(TypedDict, total=False):
    """The columns of a source a change sets; the ones it names only."""

    name: str
    sensitivity: str
    owner: str
    collection: str
    tags: list[str]
    config: dict[str, JsonValue] | None
    settings: dict[str, JsonValue]
    status: str
    type: str


class ItemFetched(TypedDict, total=False):
    """The columns a fetched item adds to its row: its change signals, parent, address and the digests of its lines."""

    marker: str | None
    parent_id: str | None
    url: str | None
    folder: str | None
    fields: dict[str, str] | None
    tag: str | None
    lines: list[str] | None
    gone_count: int


class ItemWrite(ItemFetched):
    """The columns of an item row to insert; a document waiting for its reading is version 0."""

    tenant_id: str
    id: str
    source_id: str
    path: str
    title: str
    mime: str
    size: int
    file_id: str
    digest: str
    version: int
    status: str
    chunk_count: int
    owner: str
    created_at: datetime
    error_class: NotRequired[str | None]
    error: NotRequired[str | None]
    warning: NotRequired[str | None]
    page_count: NotRequired[int | None]
    processed_at: NotRequired[datetime | None]
    read_with: NotRequired[str | None]
    page_readers: NotRequired[dict[str, str] | None]
    indexed_with: NotRequired[str | None]
    content_digest: NotRequired[str | None]
    duplicate_of: NotRequired[str | None]
    reading_run: NotRequired[str | None]


class ItemChanges(ItemFetched, total=False):
    """The columns of an item a change sets; the ones it names only."""

    title: str
    mime: str
    size: int
    file_id: str
    digest: str
    status: str
    error_class: str | None
    error: str | None
    warning: str | None
    page_count: int | None
    chunk_count: int
    owner: str
    verified: bool
    verified_by: str | None
    verified_at: datetime | None
    processed_at: datetime | None
    read_with: str | None
    page_readers: dict[str, str] | None
    indexed_with: str | None
    rendition_id: str | None
    content_digest: str | None
    duplicate_of: str | None
    reading_run: str | None
    review_by: date | None
    outdated_at: datetime | None
    retired_at: datetime | None
    retired_by: str | None
    retired_reason: str | None
    outdated_by: str | None
    outdated_note: str | None


class VersionWrite(TypedDict):
    """The columns of an item's version row to insert; `allowed` is the ids the source system lets see it."""

    tenant_id: str
    item_id: str
    version: int
    file_id: str
    digest: str
    status: str
    allowed: list[str] | None
    created_by: str
    created_at: datetime


class DraftWrite(TypedDict):
    """The columns of a change row to insert but the tenant (the store sets it): a section a sync changed, or a pair
    drafted for review. A change a sync made applies at once, so it names no origin or status."""

    id: str
    item_id: str
    source_id: str
    title: str
    section: str
    from_version: int
    to_version: int
    before: str
    after: str
    changed_by: str
    changed_at: datetime
    origin: NotRequired[str]
    status: NotRequired[str]
    detail: NotRequired[dict[str, JsonValue]]


class ChangeWrite(DraftWrite):
    tenant_id: str


class ChangeChanges(TypedDict, total=False):
    """The columns of a change a decision sets."""

    status: str
    after: str
    detail: dict[str, JsonValue]
    decided_by: str
    decided_at: datetime
    decision_reason: str | None


class FaqUnitWrite(TypedDict):
    """An approved pair as a unit of the piece holding its quote."""

    id: str
    chunk_id: str
    item_id: str
    kind: str
    position: int
    heading: str
    text: str


class RunError(TypedDict, total=False):
    """One item a run could not settle."""

    itemId: str
    itemTitle: str | None
    phase: str
    errorClass: str | None
    message: str | None


class RunDocument(TypedDict):
    """One document a sync changed."""

    itemId: str
    title: str
    change: Literal["added", "updated", "removed"]


class RunDocuments(TypedDict):
    """The documents a sync changed: how many, and the first of them."""

    total: int
    rows: list[RunDocument]


def parse_line(item_id: str, title: str, error_class: str | None, message: str | None) -> RunError:
    """The run's line for a document that could not be read or indexed."""
    return {"itemId": item_id, "itemTitle": title, "phase": "parse", "errorClass": error_class, "message": message}


class RunWrite(TypedDict):
    """The columns of a sync run to insert."""

    tenant_id: str
    id: str
    source_id: str
    trigger: str
    started_at: datetime
    duration_sec: float
    status: RunStatus
    counts: dict[str, int]
    errors: list[RunError]
    log: list[str]
    started_by: str
    documents: NotRequired[RunDocuments]


class RunChanges(TypedDict, total=False):
    """The columns of a run a change sets: its end, or its counts as it goes."""

    duration_sec: float
    status: RunStatus
    counts: dict[str, int]
    errors: list[RunError]
    log: list[str]
    finished_at: datetime | None
    started_at: datetime
    trigger: str
    job_options: dict[str, JsonValue]
    attempt: int
    next_try_at: datetime | None


class QueuedKeys(NamedTuple):
    """What `queue_keys` did with each key: `added` a job for it, found one `open` already, or found it `lost`."""

    added: list[str]
    open: list[str]
    lost: list[str]


def next_run_id() -> str:
    """The id of the run this task writes: the job's, inside a job."""
    held = HELD.get()
    return held[1].key if held is not None else new_id("run")


def job_lease(job: Job) -> tuple[str, str]:
    """A job's own lease on its run's source: the prefix every try of the job shares, which a later try takes over,
    and this try's owner."""
    takes = f"job:{job.id}:"
    return takes, f"{takes}{job.generation}"


async def _ends_job(c: AsyncConnection, run_id: str, status: str, errors: list[RunError]) -> bool:
    """Ends the held job in the transaction that ends its run, so a run seen ended has an ended job."""
    held = HELD.get()
    if held is None or held[1].key != run_id or status in WAITING:
        return False
    error = str(errors[0].get("errorClass")) if status == "failed" and errors else None
    await held[0].finish(held[1], FAILED if status == "failed" else DONE, error, conn=c)
    return True


def _shown_runs(tenant: str) -> sa.Select[Any]:
    """The tenant's runs the caller's team sees, each with what it waits for while it is queued."""
    r = kb_runs
    ahead = r.alias("ahead")
    running = sa.exists().where(
        ahead.c.tenant_id == r.c.tenant_id,
        ahead.c.source_id == r.c.source_id,
        ahead.c.status == "running",
        ahead.c.team_id == r.c.team_id,
    )
    queued = sa.and_(r.c.status == "queued", r.c.next_try_at.is_(None))
    waiting = sa.case(
        (sa.and_(queued, running), "run"),
        (sa.and_(queued, r.c.queued_at < datetime.now(UTC) - WORKER_WAIT), "worker"),
        else_=None,
    )
    shown = (col for col in r.c if col.name not in _HIDDEN)
    return sa.select(*shown, waiting.label("waiting")).where(r.c.tenant_id == tenant, team_visible(r))


class KnowledgeStore(Store):
    """kb-service's door to its knowledge bases and sources, always inside one tenant. Creating a knowledge base with
    its links, attaching sources and removing a source with its links each land whole."""

    role = ROLE
    system_role = SYSTEM_ROLE
    requires: ClassVar[frozenset[Guarantee]] = frozenset({Guarantee.TRANSACTION})

    @asynccontextmanager
    async def tx(self) -> AsyncGenerator[AsyncConnection]:
        async with super().tx() as c:
            if (held := HELD.get()) is not None:
                await held[0].hold(c, held[1])
            yield c

    @staticmethod
    async def _team_of(c: AsyncConnection, table: sa.Table, tenant: str, row_id: str) -> str:
        """The team of a base, source or document, which the rows written under it take; SourceGone for a source
        deleted since the caller read it."""
        q = sa.select(table.c.team_id).where(table.c.tenant_id == tenant, table.c.id == row_id, team_visible(table))
        team = (await c.execute(q)).scalar_one_or_none()
        if team is None:
            raise SourceGone(row_id) if table is kb_sources else NoResultFound(f"no {table.name} row {row_id}")
        return str(team)

    @staticmethod
    async def _item_team(c: AsyncConnection, tenant: str, item_id: str) -> str | None:
        """The document's team, or None once it is deleted."""
        i = kb_items.c
        q = sa.select(i.team_id).where(i.tenant_id == tenant, i.id == item_id, team_visible(kb_items))
        return (await c.execute(q)).scalar_one_or_none()

    async def bases(self, tenant: str) -> list[BaseRow]:
        async with self.tx() as c:
            q = sa.select(*BASE_COLUMNS).where(kb_bases.c.tenant_id == tenant, team_visible(kb_bases))
            return await rows(c, q, BaseRow)

    async def taken(self, tenant: str, *, name: str | None = None, kb_id: str | None = None) -> list[BaseName]:
        """The caller's team's bases holding `name` (any case) or `kb_id`. A name is unique in a team; an id another
        team holds is refused by the insert (`create_base`), without naming that team."""
        t = kb_bases.c
        wanted = [sa.func.lower(t.name) == name.lower()] if name else []
        wanted += [t.id == kb_id] if kb_id else []
        if not wanted:
            return []
        q = sa.select(t.id, t.name).where(t.tenant_id == tenant, sa.or_(*wanted), team_visible(kb_bases))
        async with self.tx() as c:
            return await rows(c, q, BaseName)

    async def team_bases(self, tenant: str, team: str | None) -> list[BaseRow]:
        """The bases a person in `team` reads: the team's and those no team owns, as the picker offers."""
        t = kb_bases.c
        scope = t.team_id.is_(None) if team is None else sa.or_(t.team_id.is_(None), t.team_id == team)
        async with self.tx() as c:
            q = sa.select(*BASE_COLUMNS).where(t.tenant_id == tenant, scope, team_visible(kb_bases))
            return await rows(c, q, BaseRow)

    async def base_options(
        self, tenant: str, team: str | None, *, search: str, offset: int, limit: int, ids: list[str] | None = None
    ) -> list[BaseOption]:
        """Knowledge bases a picker offers, by name: the caller's team's and those no team owns, whose name contains
        `search`, or exactly `ids` when given. LIMIT and OFFSET run in the query."""
        t = kb_bases.c
        scope = t.team_id.is_(None) if team is None else sa.or_(t.team_id.is_(None), t.team_id == team)
        q = sa.select(t.id, t.name, t.description, t.owner).where(t.tenant_id == tenant, scope, team_visible(kb_bases))
        q = q.where(t.id.in_(ids) if ids is not None else contains(t.name, search))
        q = q.order_by(sa.func.lower(t.name), t.id).offset(offset).limit(limit)
        async with self.tx() as c:
            return await rows(c, q, BaseOption)

    async def base(self, tenant: str, kb_id: str) -> BaseRow | None:
        async with self.tx() as c:
            q = sa.select(*BASE_COLUMNS).where(
                kb_bases.c.tenant_id == tenant, kb_bases.c.id == kb_id, team_visible(kb_bases)
            )
            return await one(c, q, BaseRow)

    async def tenants(self) -> list[str]:
        """Every tenant holding a source; only the start-up move between file stores reads across tenants."""
        async with self.system_tx(MOVE_TENANTS) as c:
            q = sa.select(kb_sources.c.tenant_id).where(any_team(kb_sources, MOVE_TENANTS))
            return [str(r[0]) for r in await c.execute(q.distinct())]

    async def sources(self, tenant: str, ids: list[str] | None = None) -> list[SourceRow]:
        """Each source with `item_counts`, its documents by status (pending, indexed, failed), so what a source says
        about its documents is what its items are."""
        async with self.tx() as c:
            return await _sources_in(c, tenant, ids)

    async def base_page(self, tenant: str, params: ListParams) -> BasePage:
        """One page of the team's knowledge bases, newest first, searched by name, description or owner, filtered by
        `templateId` and `health` and counted by health in SQL; then the page's links and the sources they read, so
        the statements are the same number whatever the page size. Health is the row's (`service._base`), in
        `base_health`'s order: degraded while a source it reads has a failed document or cannot sync, else never
        refreshed, else healthy."""
        b, link, item, src = kb_bases.c, kb_base_sources.c, kb_items.c, kb_sources.c
        by_document = (
            sa.select(link.kb_id)
            .select_from(
                kb_base_sources.join(
                    kb_items, sa.and_(item.tenant_id == link.tenant_id, item.source_id == link.source_id)
                )
            )
            .where(link.tenant_id == tenant, item.status == "failed")
            .where(team_visible(kb_base_sources), team_visible(kb_items))
        )
        # The two states `service.source_state` calls failing and needs_reconnect, of a source nobody paused.
        # json_named_text, not json_text: a source made with no settings stores JSON null, which JSON_VALUE refuses.
        signed_out = json_named_text(src.config, "paused") == "needs_reconnect"
        by_source = (
            sa.select(link.kb_id)
            .select_from(
                kb_base_sources.join(kb_sources, sa.and_(src.tenant_id == link.tenant_id, src.id == link.source_id))
            )
            .where(link.tenant_id == tenant, src.status != "paused")
            .where(sa.or_(src.failing_since.is_not(None), signed_out))
            .where(team_visible(kb_base_sources), team_visible(kb_sources))
        )
        # UNION answers each base once, so the join below adds no row.
        failed = sa.union(by_document, by_source).subquery("failed")
        health = sa.case(
            # The derived table holds only bases with a problem: a match is the test, with no value bound.
            (failed.c.kb_id.is_not(None), _word("degraded")),
            (b.last_refreshed_at.is_(None), _word("never")),
            else_=_word("healthy"),
        )
        q = (
            sa.select(*BASE_COLUMNS)
            .select_from(kb_bases.outerjoin(failed, failed.c.kb_id == b.id))
            .where(b.tenant_id == tenant, team_visible(kb_bases))
        )
        async with self.tx() as c:
            page = await list_page(
                c,
                q,
                params,
                search=[b.name, b.description, b.owner],
                sortable={"name": b.name},
                default_sort=b.created_at.desc(),
                filters={"templateId": b.template_id, "health": health},
                facets={"health": health},
            )
            found = [BaseRow.model_validate(r) for r in page["data"]]
            if not found:
                return BasePage(page, [], {}, [])
            linked = (
                sa.select(link.kb_id, link.source_id)
                .where(link.tenant_id == tenant, link.kb_id.in_([x.id for x in found]), team_visible(kb_base_sources))
                .order_by(link.kb_id, link.source_id)
            )
            links: dict[str, list[str]] = {}
            for kb_id, source_id in await c.execute(linked):
                links.setdefault(str(kb_id), []).append(str(source_id))
            read = sorted({s for ids in links.values() for s in ids})
            sources = await _sources_in(c, tenant, read) if read else []
        return BasePage(page, found, links, sources)

    async def source_page(self, tenant: str, params: ListParams, *, not_in_kb: str | None = None) -> SourcePage:
        """One page of the team's sources, newest first, searched by name, owner or collection and counted by type
        and status in SQL; then, for the page's sources only, their item counts, the bases each feeds and whether a
        run is going, so the statements are the same number whatever the page size. `not_in_kb` leaves out the
        sources that base reads, before the page, the total and the counts are taken."""
        s = kb_sources.c
        q = sa.select(*SOURCE_COLUMNS, db_now().label("db_now")).where(s.tenant_id == tenant, team_visible(kb_sources))
        if not_in_kb is not None:
            link = kb_base_sources.c
            read = sa.select(link.source_id).where(
                link.tenant_id == tenant, link.kb_id == not_in_kb, team_visible(kb_base_sources)
            )
            q = q.where(s.id.not_in(read))
        async with self.tx() as c:
            page = await list_page(
                c,
                q,
                params,
                search=[s.name, s.owner, s.collection],
                default_sort=s.created_at.desc(),
                filters={"type": s.type, "status": s.status},
                facets={"type": s.type, "status": s.status},
            )
            ids = [str(r["id"]) for r in page["data"]]
            if not ids:
                return SourcePage(page, [], {}, set())
            counts = await _item_counts(c, tenant, ids)
            link, base = kb_base_sources.c, kb_bases.c
            fed = (
                sa.select(link.source_id, *BASE_COLUMNS)
                .select_from(
                    kb_base_sources.join(kb_bases, sa.and_(base.tenant_id == link.tenant_id, base.id == link.kb_id))
                )
                .where(link.tenant_id == tenant, link.source_id.in_(ids), team_visible(kb_base_sources))
                .where(team_visible(kb_bases))
                .order_by(link.source_id, link.kb_id)
            )
            feeds: dict[str, list[BaseRow]] = {}
            read_once: dict[str, BaseRow] = {}
            for r in (await c.execute(fed)).mappings():
                row = {k: v for k, v in r.items() if k != "source_id"}
                fed_base = read_once.get(str(r["id"])) or BaseRow.model_validate(row)
                read_once[fed_base.id] = fed_base
                feeds.setdefault(str(r["source_id"]), []).append(fed_base)
            going = sa.select(kb_runs.c.source_id).where(
                kb_runs.c.tenant_id == tenant,
                kb_runs.c.source_id.in_(ids),
                kb_runs.c.status.in_(WAITING),
                team_visible(kb_runs),
            )
            running = {str(r[0]) for r in await c.execute(going.distinct())}
        found = [SourceRow.model_validate({**r, "item_counts": counts.get(str(r["id"]), {})}) for r in page["data"]]
        return SourcePage(page, found, feeds, running)

    async def links(self, tenant: str) -> list[tuple[str, str]]:
        """(knowledge base id, source id) for every attachment in the tenant."""
        async with self.tx() as c:
            q = sa.select(kb_base_sources.c.kb_id, kb_base_sources.c.source_id).where(
                kb_base_sources.c.tenant_id == tenant, team_visible(kb_base_sources)
            )
            return [(r.kb_id, r.source_id) for r in await c.execute(q)]

    async def other_readers(self, tenant: str, source_ids: list[str], kb_id: str) -> dict[str, int]:
        """How many bases other than `kb_id`, in any team, read each source; a count only, no id or name. The row
        policy shows a team scope only its own team's links, so the count runs tenant-wide under `READERS`."""
        if not source_ids:
            return {}
        with isolation.tenant_wide(READERS, tenant_id=tenant):
            async with self.tx() as c:
                q = (
                    sa.select(kb_base_sources.c.source_id, sa.func.count())
                    .where(
                        kb_base_sources.c.tenant_id == tenant,
                        kb_base_sources.c.source_id.in_(source_ids),
                        kb_base_sources.c.kb_id != kb_id,
                        any_team(kb_base_sources, READERS),
                    )
                    .group_by(kb_base_sources.c.source_id)
                )
                return {str(r[0]): int(r[1]) for r in await c.execute(q)}

    async def bases_reading(self, tenant: str, source_ids: list[str]) -> dict[str, set[str]]:
        """The bases that read each source, in every team: what decides whether a copy can leave search. Ids only,
        never shown; the row policy would hide another team's base and let its only copy be left out."""
        found: dict[str, set[str]] = {s: set() for s in source_ids}
        with isolation.tenant_wide(READERS, tenant_id=tenant):
            async with self.tx() as c:
                q = sa.select(kb_base_sources.c.source_id, kb_base_sources.c.kb_id).where(
                    kb_base_sources.c.tenant_id == tenant,
                    kb_base_sources.c.source_id.in_(source_ids),
                    any_team(kb_base_sources, READERS),
                )
                for r in await c.execute(q):
                    found[str(r.source_id)].add(str(r.kb_id))
        return found

    async def create_base(self, row: NewBase, source_ids: list[str]) -> None:
        async with self.tx() as c:
            try:
                async with self.attempt(c):
                    written = await one(c, sa.insert(kb_bases).values(**row).returning(*LABEL), BaseLabel)
            except IntegrityError as e:
                # An id is unique in the tenant; one another team holds is not seen before the insert. A name is
                # unique in the team, so a clash on it here is a create of the same name that saved first.
                if "uq_kb_bases_name" in str(e.orig):
                    raise Conflict("A knowledge base with this name already exists.", code="name_taken") from e
                raise Conflict(f"A knowledge base with id {row['id']} already exists.", code="id_taken") from e
            await self._link(c, row["tenant_id"], row["id"], source_ids)
            if written is not None:
                await _changed(c, row["tenant_id"], written)

    async def update_base(
        self, tenant: str, kb_id: str, values: BaseChanges, *, audit: AuditEntry | None = None
    ) -> None:
        """`audit` is the change's entry for the account's audit log, written in the same transaction. A new name or
        colour raises the base's revision and reports `kb.changed`; the same name or colour sent again does neither."""
        key = (kb_bases.c.tenant_id == tenant, kb_bases.c.id == kb_id)
        async with self.tx() as c:
            relabel = False
            if "name" in values or "color" in values:
                q = sa.select(kb_bases.c.name, kb_bases.c.color).where(*key, team_visible(kb_bases))
                before = (await c.execute(q)).one_or_none()
                relabel = before is not None and (
                    values.get("name", before.name) != before.name or values.get("color", before.color) != before.color
                )
            if relabel:
                bumped = sa.update(kb_bases).where(*key).values(**values, revision=kb_bases.c.revision + 1)
                if (written := await one(c, bumped.returning(*LABEL), BaseLabel)) is not None:
                    await _changed(c, tenant, written)
            else:
                await c.execute(sa.update(kb_bases).where(*key).values(**values))
            if audit is not None:
                team = await self._team_of(c, kb_bases, tenant, kb_id)
                await record_audit(c, kb_outbox, tenant_id=tenant, team_id=team, **audit)

    async def attach(self, tenant: str, kb_id: str, source_ids: list[str]) -> None:
        async with self.tx() as c:
            await self._link(c, tenant, kb_id, source_ids)

    async def _link(self, c: AsyncConnection, tenant: str, kb_id: str, source_ids: list[str]) -> None:
        if not source_ids:
            return
        team = await self._team_of(c, kb_bases, tenant, kb_id)
        # One statement per source picked in a request (a handful); a link already there is left as it is. In the order
        # of the ids, so two requests linking the same sources lock them in one order.
        for s in sorted(set(source_ids)):
            link = {"tenant_id": tenant, "team_id": team, "kb_id": kb_id, "source_id": s}
            await c.execute(insert_ignore(c, kb_base_sources, link, keys=("tenant_id", "kb_id", "source_id")))
        # Documents are indexed per source, so a base given an indexed source can be searched at once, with no sync.
        indexed = sa.select(kb_items.c.id).where(
            kb_items.c.tenant_id == tenant,
            kb_items.c.source_id.in_(source_ids),
            kb_items.c.status == "indexed",
            team_visible(kb_items),
        )
        if (await c.execute(indexed.limit(1))).first() is not None:
            key = (kb_bases.c.tenant_id == tenant, kb_bases.c.id == kb_id)
            await c.execute(sa.update(kb_bases).where(*key).values(last_refreshed_at=db_now()))

    async def create_source(self, row: NewSource, kb_ids: list[str]) -> None:
        async with self.tx() as c:
            await c.execute(sa.insert(kb_sources).values(**row))
            for kb_id in kb_ids:
                await self._link(c, row["tenant_id"], kb_id, [row["id"]])

    async def remove_base(self, tenant: str, kb_id: str, *, by: str) -> bool:
        """Deletes the base and records its id as retired, in one transaction."""
        async with self.tx() as c:
            key = (kb_bases.c.tenant_id == tenant, kb_bases.c.id == kb_id)
            row = await one(c, sa.select(*LABEL).where(*key, team_visible(kb_bases)), BaseLabel)
            if row is None:
                return False
            await c.execute(sa.delete(kb_bases).where(*key))
            # One past its last write, so the delete is newer than every event about the base before it.
            await _changed(c, tenant, row, deleted=True)
            await c.execute(
                sa.insert(kb_retired_bases).values(
                    tenant_id=tenant,
                    team_id=row.team_id,
                    id=kb_id,
                    name=row.name,
                    retired_by=by,
                    retired_at=db_now(),
                )
            )
            return True

    async def retired(self, tenant: str, kb_ids: list[str] | None = None) -> set[str]:
        q = sa.select(kb_retired_bases.c.id).where(
            kb_retired_bases.c.tenant_id == tenant, team_visible(kb_retired_bases)
        )
        if kb_ids is not None:
            q = q.where(kb_retired_bases.c.id.in_(kb_ids))
        async with self.tx() as c:
            return {str(r.id) for r in await c.execute(q)}

    async def was_retired(self, tenant: str, kb_id: str) -> bool:
        """Whether a deleted base in any team held `kb_id`. The retired list's key is tenant and id, so a base made
        again under that id could never be deleted; the row policy shows a team scope only its own team's rows, so
        this reads tenant-wide under `RETIRED_IDS`."""
        t = kb_retired_bases.c
        with isolation.tenant_wide(RETIRED_IDS, tenant_id=tenant):
            async with self.tx() as c:
                q = sa.select(t.id).where(t.tenant_id == tenant, t.id == kb_id, any_team(kb_retired_bases, RETIRED_IDS))
                return (await c.execute(q)).first() is not None

    @staticmethod
    async def _hold_changes(c: AsyncConnection, tenant: str, of: sa.ColumnElement[bool]) -> None:
        """Holds the changes that wait for a decision on documents about to be deleted, in id order. Taken before the
        source and the documents, as an approval takes them."""
        t = kb_changes
        waiting = (t.c.tenant_id == tenant, of, t.c.status.in_(DECIDABLE), team_visible(t))
        await c.execute(locked(sa.select(t.c.id).where(*waiting).order_by(t.c.id), t))

    @classmethod
    async def _close_changes(cls, c: AsyncConnection, tenant: str, of: sa.ColumnElement[bool]) -> None:
        """Closes the changes `_hold_changes` takes; a decided one stays as it is: of a decision and a delete at once
        the one written first stands."""
        await cls._hold_changes(c, tenant, of)
        t = kb_changes
        waiting = (t.c.tenant_id == tenant, of, t.c.status.in_(DECIDABLE), team_visible(t))
        await c.execute(sa.update(t).where(*waiting).values(status="superseded"))

    @rerun_as_victim
    async def remove_source(self, tenant: str, source_id: str) -> bool:
        """Deletes the source with its documents, their cards, its runs and jobs, and closes the changes that waited
        on it."""
        async with self.tx() as c:
            await self._close_changes(c, tenant, kb_changes.c.source_id == source_id)
            runs = sa.select(kb_runs.c.id).where(
                kb_runs.c.tenant_id == tenant, kb_runs.c.source_id == source_id, team_visible(kb_runs)
            )
            await c.execute(sa.delete(kb_jobs).where(kb_jobs.c.tenant_id == tenant, kb_jobs.c.key.in_(runs)))
            # The reading jobs of its documents' files. A file another source also waits on is queued again.
            files = sa.select(kb_items.c.file_id).where(
                kb_items.c.tenant_id == tenant, kb_items.c.source_id == source_id, team_visible(kb_items)
            )
            await c.execute(sa.delete(kb_jobs).where(kb_jobs.c.tenant_id == tenant, kb_jobs.c.key.in_(files)))
            # The source's row, then its documents' as they are under it, as a write of a document takes them.
            s, i = kb_sources, kb_items
            here = (s.c.tenant_id == tenant, s.c.id == source_id, team_visible(s))
            await c.execute(locked(sa.select(s.c.id).where(*here), s))
            documents = sa.select(i.c.id).where(i.c.tenant_id == tenant, i.c.source_id == source_id, team_visible(i))
            await hold_items(c, tenant, (await c.execute(documents)).scalars().all())
            await _delete_pieces(c, tenant, kb_chunks.c.item_id.in_(documents))
            # A card has no key to its document, so nothing else takes it.
            cards = kb_item_cards.c
            await c.execute(sa.delete(kb_item_cards).where(cards.tenant_id == tenant, cards.item_id.in_(documents)))
            q = sa.delete(kb_sources).where(kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id)
            return (await c.execute(q)).rowcount > 0

    # ── Items, versions and chunks ───────────────────────────────────────

    async def items(
        self, tenant: str, *, source_ids: list[str] | None = None, item_id: str | None = None
    ) -> list[ItemRow]:
        q = sa.select(*ITEM_COLUMNS, _has_flags(tenant)).where(kb_items.c.tenant_id == tenant, team_visible(kb_items))
        if source_ids is not None:
            q = q.where(kb_items.c.source_id.in_(source_ids))
        if item_id is not None:
            q = q.where(kb_items.c.id == item_id)
        async with self.tx() as c:
            return await rows(c, q.order_by(kb_items.c.created_at, kb_items.c.id), ItemRow)

    async def split_keys(self, tenant: str, *, read_again: str) -> dict[str, set[str | None]]:
        """The settings keys (`indexed_with`) the documents of each source were split under, by source id: of those a
        rebuild can split again, which are indexed, or skipped and marked `read_again`, and keep a file. A few rows
        however many documents there are, for a pass that runs every minute."""
        i = kb_items.c
        q = (
            sa.select(i.source_id, i.indexed_with)
            .distinct()
            .where(
                i.tenant_id == tenant,
                i.file_id != "",
                sa.or_(i.status == "indexed", sa.and_(i.status == "skipped", i.indexed_with == read_again)),
                team_visible(kb_items),
            )
        )
        keys: dict[str, set[str | None]] = {}
        async with self.tx() as c:
            for source_id, key in await c.execute(q):
                keys.setdefault(str(source_id), set()).add(None if key is None else str(key))
        return keys

    async def item_places(self, tenant: str, item_ids: Sequence[str]) -> list[ItemPlaceRow]:
        """Where each document sits in its source, with the source's saved settings: what its trust is read from."""
        i, s = kb_items.c, kb_sources.c
        q = (
            sa.select(i.id, i.path, i.title, s.settings)
            .select_from(kb_items.join(kb_sources, sa.and_(s.tenant_id == i.tenant_id, s.id == i.source_id)))
            .where(i.tenant_id == tenant, i.id.in_(item_ids), team_visible(kb_items), team_visible(kb_sources))
        )
        async with self.tx() as c:
            return await rows(c, q, ItemPlaceRow)

    async def versions(self, tenant: str, item_id: str) -> list[VersionRow]:
        v = kb_item_versions.c
        q = (
            sa.select(v.version, v.digest, v.status, v.allowed, v.created_at)
            .where(
                kb_item_versions.c.tenant_id == tenant,
                kb_item_versions.c.item_id == item_id,
                team_visible(kb_item_versions),
            )
            .order_by(kb_item_versions.c.version.desc())
        )
        async with self.tx() as c:
            return await rows(c, q, VersionRow)

    async def chunks(self, tenant: str, item_id: str) -> list[ChunkRow]:
        """The item's live chunks, in reading order."""
        q = (
            sa.select(
                kb_chunks.c.id,
                kb_chunks.c.position,
                kb_chunks.c.section,
                kb_chunks.c.page,
                kb_chunks.c.page_end,
                kb_chunks.c.tokens,
                kb_chunks.c.text,
                kb_chunks.c.metadata,
            )
            .where(
                kb_chunks.c.tenant_id == tenant,
                kb_chunks.c.item_id == item_id,
                kb_chunks.c.withdrawn_at.is_(None),
                team_visible(kb_chunks),
            )
            .order_by(kb_chunks.c.position)
        )
        async with self.tx() as c:
            return await rows(c, q, ChunkRow)

    async def chunk_page(self, tenant: str, item_id: str, params: ListParams) -> tuple[ListPage, list[ChunkRow]]:
        """One page of the item's live pieces in reading order, searched by text and section in SQL."""
        k = kb_chunks.c
        q = sa.select(k.id, k.position, k.section, k.page, k.page_end, k.tokens, k.text, k.metadata).where(
            k.tenant_id == tenant, k.item_id == item_id, k.withdrawn_at.is_(None), team_visible(kb_chunks)
        )
        async with self.tx() as c:
            page = await list_page(c, q, params, search=[k.text, k.section], default_sort=k.position.asc())
        return page, [ChunkRow.model_validate(row) for row in page["data"]]

    async def units(self, tenant: str, item_id: str, chunk_ids: list[str] | None = None) -> list[UnitRow]:
        """The index units of the item's live pieces (of `chunk_ids` only, when given): what each is searched as."""
        q = (
            sa.select(kb_units.c.chunk_id, kb_units.c.kind, kb_units.c.position, kb_units.c.text)
            .join(
                kb_chunks, sa.and_(kb_chunks.c.tenant_id == kb_units.c.tenant_id, kb_chunks.c.id == kb_units.c.chunk_id)
            )
            .where(
                kb_units.c.tenant_id == tenant,
                kb_units.c.item_id == item_id,
                kb_chunks.c.withdrawn_at.is_(None),
                team_visible(kb_units),
                team_visible(kb_chunks),
                *([kb_units.c.chunk_id.in_(chunk_ids)] if chunk_ids is not None else []),
            )
            .order_by(kb_chunks.c.position, kb_units.c.position)
        )
        async with self.tx() as c:
            return await rows(c, q, UnitRow)

    @rerun_as_victim
    async def index_version(
        self,
        tenant: str,
        item: ItemWrite,
        version: VersionWrite,
        chunks: list[PieceWrite],
        *,
        new: bool,
        change: ChangeWrite | None = None,
        only_if: str | None = None,
        only_file: str | None = None,
        late: bool = False,
    ) -> int | None:
        """Writes one version of an item with its chunks, and withdraws the previous version's chunks, in one
        transaction: a reader sees the old version or the new one, never both, and the change row lands with the
        version it records. Returns the version it replaced. An existing item is written only while it is at the
        version this one follows, with `only_if` while it still has that status, and with `only_file` while that is
        its newest file; otherwise ItemSettled is raised and nothing is written, so of two writers that read one
        version the second learns it, and so does one whose document or source was deleted meanwhile. `late` moves the
        counts of the run that left it reading, as `update_item` does. What the passages take from their source is read
        here, not taken from `chunks`: the source may have been saved since the caller read it."""
        async with self.tx() as c:
            # The source's row before the document's, as a save of the source takes them (`update_source`).
            source = await _hold_source(c, tenant, str(item["source_id"]))
            # The document, its version, chunks and change take its source's team.
            team = await self._team_of(c, kb_sources, tenant, str(item["source_id"]))
            replaced: int | None = None
            if new:
                await c.execute(sa.insert(kb_items).values(**item, team_id=team))
            else:
                key = (kb_items.c.tenant_id == tenant, kb_items.c.id == item["id"])
                replaced = (
                    await c.execute(sa.select(kb_items.c.version).where(*key, team_visible(kb_items)))
                ).scalar_one_or_none()
                guard = [kb_items.c.version == version["version"] - 1]
                if only_if is not None:
                    guard.append(kb_items.c.status == only_if)
                if only_file is not None:
                    guard.append(kb_items.c.file_id == only_file)
                # Its key columns never change. Named even so, `source_id` makes SQL Server read the source's row to
                # check the foreign key after the document's row is taken.
                kept = {k: v for k, v in item.items() if k not in ("tenant_id", "id", "source_id")}
                written = await c.execute(sa.update(kb_items).where(*key, *guard).values(**kept, team_id=team))
                if written.rowcount == 0:
                    raise ItemSettled(str(item["id"]))
                await c.execute(
                    sa.update(kb_item_versions)
                    .where(kb_item_versions.c.tenant_id == tenant, kb_item_versions.c.item_id == item["id"])
                    .values(status="superseded")
                )
            chunks = await _as_the_source_stands(c, tenant, str(item["id"]), source, chunks)
            stored, units = _with_team(chunks, team)
            if not new:
                stored, units = await _keep_unchanged(c, tenant, str(item["id"]), stored, units)
            await c.execute(sa.insert(kb_item_versions).values(**version, team_id=team))
            if stored:
                await c.execute(sa.insert(kb_chunks), stored)
            await add_units(c, units)
            if change is not None:
                await c.execute(sa.insert(kb_changes).values(**change, team_id=team))
            if late and not new:
                await _count_late(c, tenant, str(item["id"]), str(item["status"]))
            return replaced

    async def put_card(
        self, tenant: str, team: str, item_id: str, *, version: int, digest: str | None, card: CardWrite
    ) -> None:
        """Keeps the item's card, replacing the one of an earlier version; none for an item deleted since."""
        t = kb_item_cards
        async with self.tx() as c:
            await hold_items(c, tenant, [item_id])
            if await self._item_team(c, tenant, item_id) is None:
                return
            await c.execute(sa.delete(t).where(t.c.tenant_id == tenant, t.c.item_id == item_id, team_visible(t)))
            await c.execute(
                sa.insert(t).values(
                    tenant_id=tenant,
                    team_id=team,
                    item_id=item_id,
                    version=version,
                    content_digest=digest,
                    created_at=db_now(),
                    **card,
                )
            )

    async def card(self, tenant: str, item_id: str) -> CardRow | None:
        """The item's card as stored, for a team that may see the item; None when it has none."""
        t = kb_item_cards
        q = sa.select(
            t.c.version, t.c.content_digest, t.c.type, t.c.author, t.c.doc_date, t.c.summary, t.c.claims
        ).where(t.c.tenant_id == tenant, t.c.item_id == item_id, team_visible(t))
        async with self.tx() as c:
            return await one(c, q, CardRow)

    async def cached_scores(self, tenant: str, question: str, model: str, pieces: list[str]) -> dict[str, float]:
        """The stored rerank scores for these piece digests under one question digest and model; none when the database
        refuses the read, since the cache only saves model calls and a query ranks by the model's scores without it.
        In a savepoint, so a refused read leaves a caller's request transaction usable."""
        if not pieces:
            return {}
        t = kb_rerank_scores
        try:
            async with self.tx() as c, self.attempt(c):
                found = await c.execute(
                    sa.select(t.c.piece_digest, t.c.score).where(
                        t.c.tenant_id == tenant,
                        t.c.question_digest == question,
                        t.c.model == model,
                        t.c.piece_digest.in_(pieces),
                    )
                )
                return {str(d): float(v) for d, v in found.all()}
        except DBAPIError as e:
            logger.warning("kb_rerank_cache_unread", error=type(e.orig).__name__)
            return {}

    async def save_scores(
        self, tenant: str, question: str, model: str, scores: Mapping[str, float], *, at: datetime | None = None
    ) -> None:
        """Keeps the scores; a digest already scored for this question and model keeps its first score. A write the
        database refuses keeps nothing, and a later ask scores the pieces again; in a savepoint, as the read is."""
        try:
            async with self.tx() as c, self.attempt(c):
                # In the order of the digests, so two questions scoring the same pieces lock them in one order.
                for digest, score in sorted(scores.items()):
                    row = {
                        "tenant_id": tenant, "question_digest": question, "model": model,
                        "piece_digest": digest, "score": score, "created_at": at or db_now(),
                    }  # fmt: skip
                    await c.execute(
                        insert_ignore(
                            c, kb_rerank_scores, row, keys=("tenant_id", "question_digest", "model", "piece_digest")
                        )
                    )
        except DBAPIError as e:
            logger.warning("kb_rerank_cache_unsaved", error=type(e.orig).__name__)

    async def purge_scores(self, tenant: str, *, before: datetime) -> int:
        """Deletes the cached rerank scores stored before `before`; the number deleted."""
        t = kb_rerank_scores
        async with self.tx() as c:
            done = await c.execute(sa.delete(t).where(t.c.tenant_id == tenant, t.c.created_at < before))
            return int(done.rowcount or 0)  # pyright: ignore[reportAttributeAccessIssue]

    async def purge_withdrawn(self, tenant: str, *, before: datetime) -> int:
        """Deletes pieces withdrawn before `before` (their units and vectors go with them), a few in each transaction;
        the number deleted. A version's text stays in its change row and its snapshot for as long as those are
        kept."""
        total = 0
        while deleted := await self._purge_some(tenant, before=before):
            total += deleted
        return total

    @rerun_as_victim
    async def _purge_some(self, tenant: str, *, before: datetime) -> int:
        """One transaction of `purge_withdrawn`; how many it deleted."""
        ch = kb_chunks
        old = (ch.c.withdrawn_at.is_not(None), ch.c.withdrawn_at < before)
        q = sa.select(ch.c.id, ch.c.item_id).where(ch.c.tenant_id == tenant, *old, team_visible(ch))
        async with self.tx() as c:
            some = (await c.execute(q.order_by(ch.c.id).limit(PIECES_PER_DELETE))).all()
            await hold_items(c, tenant, list({r.item_id for r in some}))
            return await _delete_pieces(c, tenant, *old, ch.c.id.in_([r.id for r in some])) if some else 0

    async def mark_synced(self, tenant: str, source_id: str, status: str, *, activate: bool = False) -> int:
        """Records the run's outcome and the source's health: a success or partial run is a good sync and ends a
        failing streak; a failed one starts or lengthens it. `activate` moves a draft source to active in the same
        statement. A cancelled run changes no streak. Returns how many runs in a row have now failed."""
        good = status in ("success", "partial")
        src = kb_sources
        update = (
            sa.update(kb_sources)
            .where(kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id)
            .values(
                last_sync_at=db_now(),
                last_run_status=status,
            )
        )
        if status != "cancelled":
            update = update.values(
                last_good_sync_at=db_now() if good else src.c.last_good_sync_at,
                failing_since=None if good else sa.func.coalesce(src.c.failing_since, db_now()),
                failures_in_row=0 if good else src.c.failures_in_row + 1,
            )
        if activate:
            update = update.values(
                status=sa.case((kb_sources.c.status == "draft", "active"), else_=kb_sources.c.status)
            )
        async with self.tx() as c:
            await c.execute(update)
            q = sa.select(src.c.failures_in_row).where(
                src.c.tenant_id == tenant, src.c.id == source_id, team_visible(src)
            )
            return int((await c.execute(q)).scalar_one_or_none() or 0)

    async def activate(self, tenant: str, source_id: str) -> None:
        """Moves a draft source that now holds a document to active; any other status stays."""
        src = kb_sources.c
        async with self.tx() as c:
            await c.execute(
                sa.update(kb_sources)
                .where(src.tenant_id == tenant, src.id == source_id, src.status == "draft")
                .values(status="active")
            )

    async def record_event(self, tenant: str, source_id: str, *, name: str, payload: dict[str, JsonValue]) -> None:
        """A service event about the source (it keeps failing), relayed to agents-service so a workflow can act."""
        async with self.tx() as c:
            team = await self._team_of(c, kb_sources, tenant, source_id)
            await add_event(c, kb_outbox, tenant_id=tenant, team_id=team, name=name, key=new_id("evt"), payload=payload)

    async def add_flag(self, tenant: str, row: FlagRow, *, name: str, payload: dict[str, JsonValue]) -> None:
        """Writes the flag and the event that asks the owner, in one transaction. One person flags a document once."""
        try:
            async with self.tx() as c, self.attempt(c):
                team = await self._team_of(c, kb_items, tenant, row.item_id)
                await c.execute(sa.insert(kb_item_flags).values(tenant_id=tenant, team_id=team, **row.model_dump()))
                await add_event(
                    c, kb_outbox, tenant_id=tenant, team_id=team, name=name, key=new_id("evt"), payload=payload
                )
        except IntegrityError as e:
            raise Conflict("You have already flagged this document.", code="already_flagged") from e

    async def flags(
        self, tenant: str, *, item_ids: list[str] | None = None, flag_id: str | None = None
    ) -> list[FlagRow]:
        """One flag by its id, or the open flags of `item_ids`, oldest first."""
        f = kb_item_flags
        q = sa.select(*[f.c[n] for n in FlagRow.model_fields]).where(f.c.tenant_id == tenant, team_visible(f))
        if item_ids is not None:
            q = q.where(f.c.item_id.in_(item_ids), f.c.status == "open")
        if flag_id is not None:
            q = q.where(f.c.id == flag_id)
        async with self.tx() as c:
            return await rows(c, q.order_by(f.c.raised_at, f.c.id), FlagRow)

    async def settle_flag(self, tenant: str, flag_id: str, *, status: str, by: str) -> None:
        f = kb_item_flags
        async with self.tx() as c:
            await c.execute(
                sa.update(f)
                .where(f.c.tenant_id == tenant, f.c.id == flag_id, team_visible(f))
                .values(status=status, resolved_by=by, resolved_at=db_now())
            )

    async def tell_review_due(self, tenant: str, item: ItemRow, *, name: str, payload: dict[str, JsonValue]) -> bool:
        """Writes the event for a passed review date once: the date is recorded on the item in the same transaction,
        and a pass that finds it recorded writes nothing."""
        i = kb_items
        async with self.tx() as c:
            marked = await c.execute(
                sa.update(i)
                .where(
                    i.c.tenant_id == tenant,
                    i.c.id == item.id,
                    i.c.review_by == item.review_by,
                    sa.or_(i.c.review_due_told.is_(None), i.c.review_due_told != i.c.review_by),
                    team_visible(i),
                )
                .values(review_due_told=item.review_by)
            )
            if not marked.rowcount:
                return False
            await add_event(
                c, kb_outbox, tenant_id=tenant, team_id=item.team_id, name=name, key=new_id("evt"), payload=payload
            )
        return True

    async def review_due(self, tenant: str, today: date) -> list[ItemRow]:
        """The documents whose review date has passed and whose owner was not told of that date."""
        i = kb_items
        q = sa.select(*ITEM_COLUMNS).where(
            i.c.tenant_id == tenant,
            i.c.review_by < today,
            i.c.outdated_at.is_(None),
            i.c.retired_at.is_(None),
            sa.or_(i.c.review_due_told.is_(None), i.c.review_due_told != i.c.review_by),
            team_visible(i),
        )
        async with self.tx() as c:
            return await rows(c, q.order_by(i.c.id), ItemRow)

    @staticmethod
    async def _files_of(c: AsyncConnection, key: tuple[sa.ColumnElement[bool], ...]) -> sa.Row[Any, Any, Any]:
        """A source's files, names and writers, its row locked until the transaction ends so two changes to its files
        never both read the old list."""
        await c.execute(locked(sa.select(kb_sources.c.id).where(*key, team_visible(kb_sources)), kb_sources))
        held = (kb_sources.c.file_ids, kb_sources.c.file_names, kb_sources.c.file_writers)
        q = sa.select(*held).where(*key, team_visible(kb_sources))
        return (await c.execute(q)).one()

    async def add_file(self, tenant: str, source_id: str, file_id: str, name: str, *, writer: str | None = None) -> str:
        """Adds the file under `name` as that document's newest version and returns the name the source holds it
        under. An earlier file of the same name stays until the sync that indexes this one lets go of it, so Files
        keeps the version that still answers through this one's scan. The same content under another name is the
        same file: it keeps the name that holds it, and the caller learns that name. `writer` is recorded for a file
        the source does not hold yet: the same content sent again was written by whoever sent it first."""
        async with self.tx() as c:
            key = (kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id)
            row = await self._files_of(c, key)
            names: dict[str, str] = dict(row.file_names or {})
            held = names.setdefault(file_id, name)
            writers: dict[str, str] = dict(row.file_writers or {})
            if writer and file_id not in row.file_ids:
                writers[file_id] = writer
            ids = [f for f in row.file_ids if f != file_id]
            # A file sent again under its own name is that name's newest version again; under another name it keeps
            # its place, so the other name's newest version stays its newest.
            ids = [*ids, file_id] if held == name or file_id not in row.file_ids else list(row.file_ids)
            await c.execute(
                sa.update(kb_sources)
                .where(*key, team_visible(kb_sources))
                .values(file_ids=ids, file_names=names, file_writers=writers)
            )
            return held

    async def change_addresses(
        self,
        tenant: str,
        source_id: str,
        *,
        keep: Mapping[str, str] | None = None,
        done: Mapping[str, str] | None = None,
    ) -> None:
        """The web addresses waiting on a source for their documents, by name, in `config["addresses"]`: `keep` adds
        them and `done` takes off those saved, one only while it still holds the address that was saved. Nothing is
        saved for a source that is gone."""
        key = (kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id)
        async with self.tx() as c:
            await c.execute(locked(sa.select(kb_sources.c.id).where(*key, team_visible(kb_sources)), kb_sources))
            q = sa.select(kb_sources.c.config).where(*key, team_visible(kb_sources))
            if (held := (await c.execute(q)).one_or_none()) is None:
                return
            config = dict(held.config or {})
            waiting = {**json_object(config.pop("addresses", None) or {}), **(keep or {})}
            if left := {n: u for n, u in waiting.items() if (done or {}).get(n) != u}:
                config["addresses"] = left
            await c.execute(sa.update(kb_sources).where(*key, team_visible(kb_sources)).values(config=config))

    async def swap_files(self, tenant: str, source_id: str, moved: dict[str, str]) -> None:
        """Points a source at files copied to another store, keeping each file's place and uploaded name."""
        async with self.tx() as c:
            key = (kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id)
            row = await self._files_of(c, key)
            held: list[str] = list(row.file_ids)
            given: dict[str, str] = dict(row.file_names or {})
            ids = [moved.get(f, f) for f in held]
            names = {moved.get(f, f): n for f, n in given.items()}
            wrote: dict[str, str] = row.file_writers or {}
            writers = {moved.get(f, f): w for f, w in wrote.items()}
            await c.execute(
                sa.update(kb_sources)
                .where(*key, team_visible(kb_sources))
                .values(file_ids=ids, file_names=names, file_writers=writers)
            )

    async def drop_files(
        self,
        tenant: str,
        source_id: str,
        file_ids: set[str],
        *,
        owner: str | None = None,
        newest: dict[str, str] | None = None,
    ) -> set[str] | None:
        """Removes files from a source and returns those removed; the stored blobs stay, other sources may hold them.
        With `owner`, nothing is removed (None) unless that run still holds the source's lease. With `newest` (each
        name's file a sync read), a file is removed only while that name's newest file is still the one read, so a
        version written during the sync is never dropped by it."""
        if not file_ids:
            return set()
        async with self.tx() as c:
            key = (kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id)
            row = await self._files_of(c, key)
            if owner is not None:
                q = sa.select(kb_sources.c.lease_owner).where(*key, team_visible(kb_sources))
                holder = (await c.execute(q)).scalar_one_or_none()
                if holder != owner:
                    return None
            names: dict[str, str] = row.file_names or {}
            now = {names.get(f): f for f in row.file_ids}  # each name's newest: the last of its files
            gone = {
                f
                for f in file_ids
                if newest is None or ((n := names.get(f)) in newest and now.get(n) == newest[n] and f != newest[n])
            }
            kept: list[str] = [f for f in row.file_ids if f not in gone]
            wrote: dict[str, str] = row.file_writers or {}
            await c.execute(
                sa.update(kb_sources)
                .where(*key, team_visible(kb_sources))
                .values(
                    file_ids=kept,
                    file_names={f: n for f, n in names.items() if f in kept},
                    file_writers={f: w for f, w in wrote.items() if f in kept},
                )
            )
            return gone & set(row.file_ids) if newest is not None else gone

    async def refreshed(self, tenant: str, kb_ids: list[str]) -> None:
        if not kb_ids:
            return
        async with self.tx() as c:
            await c.execute(
                sa.update(kb_bases)
                .where(kb_bases.c.tenant_id == tenant, kb_bases.c.id.in_(kb_ids))
                .values(last_refreshed_at=db_now())
            )

    @rerun_as_victim
    async def reindex(
        self,
        tenant: str,
        item_id: str,
        values: ItemChanges,
        chunks: list[PieceWrite],
        *,
        source_id: str,
        version: int,
        only_if: str | None = None,
        late: bool = False,
    ) -> None:
        """Rebuilds an item's chunks from the same content, keeping its version: the old chunks are withdrawn in the
        transaction that inserts the new ones. An item no longer at `version` (or in `only_if`) raises ItemSettled and
        nothing is written; `late` is as for `update_item`, and the source's details as for `index_version`."""
        key = (kb_items.c.tenant_id == tenant, kb_items.c.id == item_id, kb_items.c.version == version)
        guard = () if only_if is None else (kb_items.c.status == only_if,)
        async with self.tx() as c:
            source = await _hold_source(c, tenant, source_id)
            written = await c.execute(sa.update(kb_items).where(*key, *guard).values(**values))
            if written.rowcount == 0:
                raise ItemSettled(item_id)
            team = await self._team_of(c, kb_items, tenant, item_id)
            chunks = await _as_the_source_stands(c, tenant, item_id, source, chunks)
            stored, units = _with_team(chunks, team)
            stored, units = await _keep_unchanged(c, tenant, item_id, stored, units)
            if stored:
                await c.execute(sa.insert(kb_chunks), stored)
            await add_units(c, units)
            if late:
                await _count_late(c, tenant, item_id, str(values.get("status")))

    async def keep_current_version(self, tenant: str, item_id: str, *, version: int, file_id: str, digest: str) -> None:
        """Records on the current version the file and digest it answers from, before the item takes a newer file's:
        a read of the same text moves the item to a new snapshot without a new version. `version` is the one the caller
        read, so a version made since keeps its own file. An item stored with no version row gets it here, and one
        deleted since gets none."""
        v = kb_item_versions
        mine = (v.c.tenant_id == tenant, v.c.item_id == item_id, team_visible(v))
        q = sa.update(v).where(*mine, v.c.version == version, v.c.status == "current")
        async with self.tx() as c:
            if (await c.execute(q.values(file_id=file_id, digest=digest))).rowcount:
                return
            # Held, so a delete of the document comes before this or after it, never between the look and the insert.
            await hold_items(c, tenant, [item_id])
            if (await c.execute(sa.select(v.c.version).where(*mine))).first() is not None:
                return
            team = await self._item_team(c, tenant, item_id)
            if team is None:
                return
            row = {"tenant_id": tenant, "team_id": team, "item_id": item_id, "version": version, "file_id": file_id,
                   "digest": digest, "status": "current", "created_by": "knowledge sync",
                   "created_at": db_now()}  # fmt: skip
            await c.execute(sa.insert(v).values(**row))

    async def add_item(self, tenant: str, item: ItemWrite) -> None:
        """An item with no version yet (waiting for its reading, or failed before one), in its source's team."""
        async with self.tx() as c:
            team = await self._team_of(c, kb_sources, tenant, str(item["source_id"]))
            await c.execute(sa.insert(kb_items).values(**item, team_id=team))

    async def reading_items(
        self, tenant: str, *, file_id: str | None = None, statuses: tuple[str, ...] = ("reading",)
    ) -> list[ItemRow]:
        """The visible items waiting for their file's reading (or in `statuses`), one file's or all of them."""
        q = sa.select(*ITEM_COLUMNS).where(
            kb_items.c.tenant_id == tenant, kb_items.c.status.in_(statuses), team_visible(kb_items)
        )
        if file_id is not None:
            q = q.where(kb_items.c.file_id == file_id)
        async with self.tx() as c:
            return await rows(c, q.order_by(kb_items.c.created_at, kb_items.c.id), ItemRow)

    async def update_item(
        self,
        tenant: str,
        item_id: str,
        values: ItemChanges,
        *,
        only_if: str | None = None,
        version: int | None = None,
        late: bool = False,
    ) -> bool:
        """With `only_if`, written only while the item still has that status, so of two workers settling one reading
        the second writes nothing; `version` does the same for an item approved at a newer version since it was read.
        Whether a row was written: none for an item deleted since. `late` marks a reading that ended after the run that
        counted it: that run's counts move with the write, in its transaction. So do the passages' details when
        `values` gives the document new `fields`."""
        i = kb_items
        q = sa.update(i).where(i.c.tenant_id == tenant, i.c.id == item_id)
        if only_if is not None:
            q = q.where(i.c.status == only_if)
        if version is not None:
            q = q.where(i.c.version == version)
        async with self.tx() as c:
            source_id: str | None = None
            source: SourceAsSaved | None = None
            if late or "fields" in values:
                of = sa.select(i.c.source_id).where(
                    i.c.tenant_id == tenant,
                    i.c.id == item_id,
                    any_team(i, "the source of the item being written, to lock it; never shown"),
                )
                source_id = (await c.execute(of)).scalar_one_or_none()
                if source_id is None:
                    return False
                try:
                    source = await _hold_source(c, tenant, source_id)
                except SourceGone:
                    return False
            written = (await c.execute(q.values(**values))).rowcount > 0
            if written and source_id and source and "fields" in values:
                await _write_passage_details(c, tenant, source_id, source, item_id=item_id)
            if written and late:
                await _count_late(c, tenant, item_id, str(values.get("status")))
            return written

    async def add_to_run(
        self, tenant: str, source_id: str, run_id: str, added: Mapping[str, int], *, log: Sequence[str] = ()
    ) -> None:
        """Adds `added` to a run's counts and `log` to its log: the model spend of a reading that ended after the run,
        made on a client of its own, and what its AI steps say. On a run still running, update_run carries both into
        the run's own later writes. A run deleted since, with its source, takes nothing."""
        if not added and not log:
            return
        r = kb_runs
        async with self.tx() as c:
            try:
                await _hold_source(c, tenant, source_id)
            except SourceGone:
                return
            held_by = any_team(r, "the run's counts, added to by a late reading's spend; never shown")
            q = sa.select(r.c.counts, r.c.log).where(r.c.tenant_id == tenant, r.c.id == run_id, held_by)
            row = (await c.execute(locked(q, r))).one_or_none()
            if row is None:
                return
            held = _whole_counts(row.counts)
            counts = dict(cast(dict[str, int], held)) if isinstance(held, dict) else {}
            for k, n in added.items():
                counts[k] = counts.get(k, 0) + n
            here = sa.update(r).where(r.c.tenant_id == tenant, r.c.id == run_id).values(counts=counts)
            await c.execute(here.values(log=[*(row.log or []), *log]) if log else here)

    async def update_source(
        self,
        tenant: str,
        source_id: str,
        values: SourceChanges,
        *,
        audit: AuditEntry | None = None,
    ) -> None:
        """`audit` is the change's entry for the account's audit log, written in the same transaction. So are the
        passages' copies of what they take from the source (`_SOURCE_DETAILS`), with no new
        split: a source never says one thing and its passages another, and given again unchanged they are compared
        again. A new `config` keeps the addresses waiting on the source and the titles sent
        for its items, which only a write of an item changes."""
        async with self.tx() as c:
            if "config" in values:
                key = (kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id, team_visible(kb_sources))
                await c.execute(locked(sa.select(kb_sources.c.id).where(*key), kb_sources))
                held = (await c.execute(sa.select(kb_sources.c.config).where(*key))).scalar()
                written = ("addresses", "titles")
                config = {k: v for k, v in (values["config"] or {}).items() if k not in written}
                config |= {k: v for k, v in json_object(held or {}).items() if k in written and v}
                values = {**values, "config": config}
            await c.execute(
                sa.update(kb_sources)
                .where(kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id)
                .values(**values)
            )
            if values.keys() & set(_SOURCE_DETAILS.values()):
                # Read back under the UPDATE's row lock: another save may have changed the other one meanwhile.
                source = await _hold_source(c, tenant, source_id)
                await _write_passage_details(c, tenant, source_id, source)
            if audit is not None:
                team = await self._team_of(c, kb_sources, tenant, source_id)
                await record_audit(c, kb_outbox, tenant_id=tenant, team_id=team, **audit)

    async def change_config(
        self,
        tenant: str,
        source_id: str,
        change: Callable[[dict[str, JsonValue]], dict[str, JsonValue]],
        *,
        values: SourceChanges | None = None,
        audit: AuditEntry | None = None,
    ) -> dict[str, JsonValue]:
        """Saves the config `change` answers when handed the source's config as it is now, read under a row lock in
        this transaction. A writer so sets only the keys it owns: a save made since it read the source is kept, where
        a config written whole from an earlier read put the old values back. `values` are other columns saved with
        it, and `audit` the change's entry. Nothing is saved for a source that is gone."""
        async with self.tx() as c:
            key = (kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id, team_visible(kb_sources))
            await c.execute(locked(sa.select(kb_sources.c.id).where(*key), kb_sources))
            held = (await c.execute(sa.select(kb_sources.c.config).where(*key))).first()
            if held is None:
                return {}
            config = change(dict(json_object(held[0] or {})))
            await c.execute(
                sa.update(kb_sources)
                .where(kb_sources.c.tenant_id == tenant, kb_sources.c.id == source_id)
                .values(**{**(values or {}), "config": config})
            )
            if audit is not None:
                team = await self._team_of(c, kb_sources, tenant, source_id)
                await record_audit(c, kb_outbox, tenant_id=tenant, team_id=team, **audit)
        return config

    async def detach(self, tenant: str, kb_id: str, source_id: str) -> None:
        async with self.tx() as c:
            await c.execute(
                sa.delete(kb_base_sources).where(
                    kb_base_sources.c.tenant_id == tenant,
                    kb_base_sources.c.kb_id == kb_id,
                    kb_base_sources.c.source_id == source_id,
                )
            )

    @rerun_as_victim
    async def remove_items(self, tenant: str, item_ids: list[str]) -> int:
        """Drops documents a tool source no longer lists, or a person deleted, with their versions and chunks, and
        closes the changes that waited on them."""
        if not item_ids:
            return 0
        some, removed = [list(ids) for ids in batched(sorted(set(item_ids)), IDS_PER_STATEMENT)], 0
        async with self.tx() as c:
            for ids in some:
                await self._close_changes(c, tenant, kb_changes.c.item_id.in_(ids))
            await hold_items(c, tenant, item_ids)
            for ids in some:
                await _delete_pieces(c, tenant, kb_chunks.c.item_id.in_(ids))
                for table, column in (
                    (kb_item_versions, kb_item_versions.c.item_id),
                    (kb_item_cards, kb_item_cards.c.item_id),
                    (kb_item_flags, kb_item_flags.c.item_id),
                ):
                    await c.execute(sa.delete(table).where(table.c.tenant_id == tenant, column.in_(ids)))
                q = sa.delete(kb_items).where(kb_items.c.tenant_id == tenant, kb_items.c.id.in_(ids))
                removed += (await c.execute(q)).rowcount
        return removed

    async def claim(self, tenant: str, source_id: str, *, owner: str, seconds: float, takes: str | None = None) -> bool:
        """Takes the source's sync lease for `owner` for `seconds` by the database's clock, when nobody holds it (or a
        holder's ran out): true when taken, so two syncs of one source never run at once. `takes` is a holder prefix
        also taken over: a job retaken after its worker died takes back its own source's lease."""
        s = kb_sources
        free = sa.or_(s.c.lease_until.is_(None), s.c.lease_until < db_now())
        if takes is not None:
            free = sa.or_(free, s.c.lease_owner.startswith(takes, autoescape=True))
        async with self.tx() as c:
            q = (
                sa.update(s)
                .where(s.c.tenant_id == tenant, s.c.id == source_id, free, team_visible(s))
                .values(lease_until=db_after(seconds), lease_owner=owner)
            )
            return (await c.execute(q)).rowcount == 1

    async def renew(self, tenant: str, source_id: str, *, owner: str, seconds: float) -> bool:
        """Extends `owner`'s lease by `seconds` from now; false when it no longer holds it."""
        s = kb_sources
        async with self.tx() as c:
            q = (
                sa.update(s)
                .where(s.c.tenant_id == tenant, s.c.id == source_id, s.c.lease_owner == owner, team_visible(s))
                .values(lease_until=db_after(seconds))
            )
            return (await c.execute(q)).rowcount == 1

    async def release(self, tenant: str, source_id: str, *, owner: str) -> None:
        """Gives up `owner`'s lease; a lease another holder took is left alone."""
        async with self.tx() as c:
            await c.execute(_released(tenant, source_id, owner))

    async def add_run(self, row: RunWrite) -> RunWrite:
        """The run as written: a reading it counted that ended while it ran is counted by how it ended."""
        tenant, source_id = str(row["tenant_id"]), str(row["source_id"])
        async with self.tx() as c:
            team = await self._team_of(c, kb_sources, tenant, source_id)
            if row["counts"].get("reading"):
                await _hold_source(c, tenant, source_id)
                ended = await _ended_readings(c, tenant, str(row["id"]))
                counts, status = _recounted(row["counts"], ended, trigger=row["trigger"], status=row["status"])
                errors = await _with_failed_readings(c, tenant, str(row["id"]), row["errors"])
                row = {**row, "counts": counts, "status": status, "errors": errors}
            held = HELD.get()
            if held is None or held[1].key != str(row["id"]):
                await c.execute(sa.insert(kb_runs).values(**row, team_id=team))
                return row
            # The job's run was written when it was queued: its end goes on that row, after what earlier tries logged.
            r = kb_runs
            here = (r.c.tenant_id == tenant, r.c.id == row["id"], team_visible(r))
            await _hold_source(c, tenant, source_id)
            if late := await _late_spend(c, tenant, str(row["id"])):
                counts = dict(row["counts"])
                row = {**row, "counts": {**counts, **{k: counts.get(k, 0) + n for k, n in late.items()}}}
            earlier = (await c.execute(sa.select(r.c.log).where(*here))).scalar_one()
            values = {k: v for k, v in row.items() if k not in ("tenant_id", "id", "source_id", "started_by")}
            values["log"] = [*(earlier or []), *row["log"]]
            # The source is freed with the run's end, so a run seen ended never holds its source after. Source row
            # first, then the run, as every writer of a run takes them.
            if row["status"] not in WAITING:
                await c.execute(_released(tenant, source_id, job_lease(held[1])[1]))
            await c.execute(sa.update(r).where(*here).values(**values, finished_at=db_now(), next_try_at=None))
            ended = await _ends_job(c, str(row["id"]), row["status"], row["errors"])
        if ended:
            # The job is over: what this task writes after it is not the job's.
            HELD.set(None)
        return cast(RunWrite, {**row, "log": values["log"]})

    async def queue_run(
        self, run: RunWrite, *, kind: str, options: dict[str, JsonValue], jobs: Jobs, alone: bool = False
    ) -> str:
        """Writes the run `queued` with its job in one transaction and returns its id; while the source has a queued run
        of this kind, that run's id, with what this ask adds to it (a full sync, the cards). With `alone`, TeamBusy
        while another run of this kind by the same starter (the schedule) waits or runs in the source's team."""
        tenant, source_id = str(run["tenant_id"]), str(run["source_id"])
        r = kb_runs
        waiting = sa.select(r.c.id, r.c.trigger, r.c.job_options).where(
            r.c.tenant_id == tenant,
            r.c.source_id == source_id,
            r.c.job_kind == kind,
            WAITS,
            team_visible(r),
        )
        for left in range(QUEUE_READS - 1, -1, -1):
            try:
                async with self.tx() as c, self.attempt(c):
                    if found := (await c.execute(waiting)).first():
                        added: dict[str, JsonValue] = {
                            **(found.job_options or {}),
                            **{k: v for k, v in options.items() if v},
                        }
                        # The ask that reads most stays: a full sync reads the failed documents too. A sync joined to
                        # a pushed item's run reads every file, so it is no longer only that push.
                        trigger = next((t for t in ("full", "retry") if t in (run["trigger"], found.trigger)), None)
                        if trigger is None and found.trigger == PUSHED:
                            trigger = run["trigger"]
                        joined = await c.execute(
                            sa.update(r)
                            .where(r.c.tenant_id == tenant, r.c.id == found.id, WAITS)
                            .values(job_options=added, trigger=trigger or found.trigger)
                        )
                        if joined.rowcount:
                            return str(found.id)
                        # It started since the read, so it has read what was asked of it: read again and queue another.
                        continue
                    team = await self._team_of(c, kb_sources, tenant, source_id)
                    if alone:
                        # Two servers' passes take turns here, so the second sees the run the first queued.
                        await lock_key(c, f"kb-{kind}:{tenant}:{team}")
                        if (await c.execute(self._others(tenant, kind, str(run["started_by"])).limit(1))).first():
                            raise TeamBusy(str(team))
                    await c.execute(
                        sa.insert(r).values(**run, team_id=team, job_kind=kind, job_options=options, queued_at=db_now())
                    )
                    await jobs.enqueue(c, tenant_id=tenant, team=team, kind=kind, key=str(run["id"]))
                    return str(run["id"])
            except IntegrityError:
                # Another server queued it between the read and the write: read again and return that one.
                if not left:
                    raise
        raise RuntimeError(f"no {kind} run of {source_id} stayed queued over {QUEUE_READS} reads")

    def _others(self, tenant: str, kind: str, by: str) -> sa.Select[str]:
        """The teams with a `kind` run started `by` that waits or runs."""
        r = kb_runs
        return (
            sa.select(r.c.team_id)
            .where(r.c.tenant_id == tenant, r.c.job_kind == kind, r.c.started_by == by, r.c.status.in_(WAITING))
            .where(team_visible(r))
        )

    async def teams_running(self, tenant: str, *, kind: str, by: str) -> set[str]:
        async with self.tx() as c:
            return {str(t) for t in (await c.execute(self._others(tenant, kind, by).distinct())).scalars()}

    async def queue_daily(self, tenant: str, team: str, *, kind: str, since: float, jobs: Jobs) -> bool:
        """Queues the team's `kind` job unless it already ran since `since` (the start of the day, in epoch seconds):
        one row per team, opened again each day. Whether a job is now waiting."""
        async with self.tx() as c:
            row, created = await jobs.enqueue(c, tenant_id=tenant, team=team, kind=kind, key=team)
            if created:
                return True
            j = kb_jobs
            old = sa.select(j.c.id).where(j.c.tenant_id == tenant, j.c.id == row["id"], j.c.finished_at < since)
            if (await c.execute(old)).first() is None:
                return False
            return await jobs.reopen(c, row["id"], reset=True)

    async def queue_keys(
        self, tenant: str, team: str, *, kind: str, keys: Sequence[str], jobs: Jobs, again: bool = True
    ) -> QueuedKeys:
        """Queues the team's `kind` job of each key in one transaction. One already queued or running is left as it
        is; an ended one is opened again, unless `again` is False. A job whose worker was lost too often is not
        opened: it is closed and named in `lost`, for the caller to say so on what it was for."""
        j = kb_jobs
        here = (j.c.tenant_id == tenant, j.c.team == team, j.c.kind == kind)
        added, lost = list[str](), list[str]()
        async with self.tx() as c:
            waits = sa.select(j.c.key).where(*here, j.c.status.in_((QUEUED, CLAIMED)))
            held = {str(k) for k in (await c.execute(waits)).scalars()}
            for key in keys:
                if key in held:
                    continue
                row, created = await jobs.enqueue(c, tenant_id=tenant, team=team, kind=kind, key=key)
                if created:
                    added.append(key)
                elif row["status"] == FAILED:
                    closed = sa.update(j).where(*here, j.c.id == row["id"], j.c.status == FAILED).values(status=DONE)
                    if (await c.execute(closed)).rowcount:
                        lost.append(key)
                elif again and row["status"] == DONE and await jobs.reopen(c, row["id"], expect=(DONE,), reset=True):
                    added.append(key)
        return QueuedKeys(added, sorted(held & set(keys)), lost)

    async def job_error(self, job: Job) -> str | None:
        """What the job's last try left on its row."""
        j = kb_jobs
        q = sa.select(j.c.error).where(j.c.tenant_id == job.tenant_id, j.c.team == job.team, j.c.id == job.id)
        async with self.tx() as c:
            return (await c.execute(q)).scalar_one_or_none()

    async def job_run(self, tenant: str, run_id: str) -> JobRun | None:
        r = kb_runs
        cols = (r.c.source_id, r.c.trigger, r.c.status, r.c.started_by, r.c.job_options, r.c.counts, r.c.log)
        async with self.tx() as c:
            found = await rows(c, sa.select(*cols).where(r.c.tenant_id == tenant, r.c.id == run_id), JobRun)
        return found[0] if found else None

    async def end_lost_jobs(self, tenant: str) -> list[str]:
        """Ends the runs whose job failed without writing them (its worker was lost too often), with the job's reason;
        the source ids, each to be settled once."""
        r, j = kb_runs, kb_jobs
        q = (
            sa.select(r.c.id, r.c.source_id, r.c.log, j.c.error)
            .join(j, (j.c.tenant_id == r.c.tenant_id) & (j.c.key == r.c.id))
            .where(r.c.tenant_id == tenant, r.c.status.in_(WAITING), j.c.status == FAILED)
        )
        ended: list[str] = []
        async with self.tx() as c:
            for row in (await c.execute(q)).all():
                why = str(row.error or "The job failed.")
                done = await c.execute(
                    sa.update(r)
                    .where(r.c.tenant_id == tenant, r.c.id == row.id, r.c.status.in_(WAITING))
                    .values(status="failed", finished_at=db_now(), next_try_at=None, log=[*(row.log or []), why])
                )
                if done.rowcount:
                    ended.append(str(row.source_id))
        return ended

    async def titled(
        self, tenant: str, source_ids: list[str], *, title: str, written_to: str | None, name: str, limit: int
    ) -> list[ItemRow]:
        """The documents of `source_ids` a write under `title` would meet: the one stored as `name` in the source it
        is written to, and those that carry the title, whatever its case. At most `limit`, oldest first."""
        i = kb_items
        met = sa.func.lower(i.c.title) == title.lower()
        if written_to is not None:
            met = sa.or_(met, sa.and_(i.c.source_id == written_to, i.c.path == name))
        q = sa.select(*ITEM_COLUMNS, _has_flags(tenant)).where(
            i.c.tenant_id == tenant, i.c.source_id.in_(source_ids), met, team_visible(i)
        )
        async with self.tx() as c:
            return await rows(c, q.order_by(i.c.created_at, i.c.id).limit(limit), ItemRow)

    async def copies_of(self, tenant: str, item_id: str, digest: str | None) -> list[ItemRow]:
        """The documents left out of search for `item_id`, and the live ones skipped because another document held the
        cleaned content `digest`, among them those now waiting for or failed on a newer file."""
        i = kb_items
        left_out = i.c.duplicate_of == item_id
        if digest:
            was_skipped = sa.or_(i.c.status == "skipped", i.c.duplicate_of == SKIPPED_COPY)
            skipped = sa.and_(was_skipped, i.c.content_digest == digest, i.c.retired_at.is_(None))
            left_out = sa.or_(left_out, skipped)
        q = sa.select(*ITEM_COLUMNS, _has_flags(tenant)).where(
            i.c.tenant_id == tenant, i.c.id != item_id, left_out, team_visible(i)
        )
        async with self.tx() as c:
            return await rows(c, q.order_by(i.c.created_at, i.c.id), ItemRow)

    async def same_content(self, tenant: str, item_id: str, digest: str) -> list[SameText]:
        """Indexed items other than `item_id` with the same cleaned content, in a source read by any knowledge base
        that reads the item's source."""
        i, other, link, mine = kb_items, kb_items.alias("other"), kb_base_sources, kb_base_sources.alias("mine")
        bases = sa.select(mine.c.kb_id).where(mine.c.tenant_id == tenant, mine.c.source_id == other.c.source_id)
        q = (
            sa.select(i.c.id, i.c.title, i.c.source_id, i.c.processed_at)
            .join(link, (link.c.tenant_id == i.c.tenant_id) & (link.c.source_id == i.c.source_id))
            .join(other, (other.c.tenant_id == i.c.tenant_id) & (other.c.id == item_id))
            .where(
                i.c.tenant_id == tenant,
                i.c.id != item_id,
                i.c.content_digest == digest,
                i.c.status == "indexed",
                # A retired document answers nothing, and an outdated one is left out of search unless a base asks for
                # it, so neither is the copy another one is left out for.
                i.c.retired_at.is_(None),
                i.c.outdated_at.is_(None),
                link.c.kb_id.in_(bases),
                team_visible(i),
            )
            .distinct()
        )
        async with self.tx() as c:
            return await rows(c, q, SameText)

    async def text_copies(
        self, tenant: str, *, item_ids: list[str] | None = None, source_id: str | None = None
    ) -> list[TextCopy]:
        """For each text that more than one document holds, among them one of `item_ids` or a document of `source_id`:
        every document that can answer with it, once per base that reads it. A source is named rather than its
        documents listed, since they can outnumber a statement's parameters. An item, source or base outside the
        caller's team is left out, so its name never reaches them. The windows drop the texts one document holds, whose
        lowest and highest id are the same, so their rows are not sent. The caller counts the rows, because a base's
        scope is not judged in SQL that both databases run. Which documents can answer is `answering`; one with no live
        piece is one with `chunk_count` 0: the same transaction writes both."""
        if source_id:
            return await self._source_copies(tenant, source_id)
        i, s, link, b = kb_items, kb_sources, kb_base_sources, kb_bases
        same_text = i.c.content_digest
        columns = (
            i.c.id,
            i.c.content_digest,
            i.c.title,
            i.c.source_id,
            s.c.name.label("source_name"),
            s.c.collection,
            s.c.tags,
            link.c.kb_id,
            b.c.retrieval,
            b.c.settings.label("base_settings"),
            i.c.outdated_at,
            i.c.processed_at,
            i.c.created_at,
            sa.func.min(i.c.id).over(partition_by=same_text).label("first_holder"),
            sa.func.max(i.c.id).over(partition_by=same_text).label("last_holder"),
        )
        # Its own FROM: `correlate(None)` keeps the subquery from reading the outer row's.
        digests = sa.select(i.c.content_digest).where(
            i.c.tenant_id == tenant, i.c.id.in_(item_ids or []), team_visible(i)
        )
        q = (
            sa.select(*columns)
            .join(link, (link.c.tenant_id == i.c.tenant_id) & (link.c.source_id == i.c.source_id))
            .join(s, (s.c.tenant_id == i.c.tenant_id) & (s.c.id == i.c.source_id))
            .join(b, (b.c.tenant_id == link.c.tenant_id) & (b.c.id == link.c.kb_id))
            .where(
                i.c.tenant_id == tenant,
                answering(i),
                i.c.content_digest.is_not(None),
                i.c.content_digest.in_(digests.correlate(None)),
                team_visible(i),
                team_visible(s),
                team_visible(link),
                team_visible(b),
            )
        )
        held = q.subquery("held")
        kept = sa.select(*(held.c[name] for name in TextCopy.model_fields))
        async with self.tx() as c:
            return await rows(c, kept.where(held.c.first_holder != held.c.last_holder), TextCopy)

    async def _source_copies(self, tenant: str, source_id: str) -> list[TextCopy]:
        """`text_copies` of a source's documents, in two statements joined here: who reads what, then the documents,
        from their own table alone. The planner expects about one row for an account its statistics do not know yet,
        and then rescans a joined table once per document. The first statement's joins can still be rescanned once per
        link, which are far fewer than documents.

        Only the documents of the sources of the bases this one feeds are read. With more of those than a statement
        should bind (`IDS_PER_STATEMENT`) every document of the account is read instead, which gives the same answer.
        Either way a source nobody reads can be among them, so the holders are counted again."""
        i, s, link, b = kb_items, kb_sources, kb_base_sources, kb_bases
        reading = (
            sa.select(
                link.c.source_id,
                link.c.kb_id,
                s.c.name.label("source_name"),
                s.c.collection,
                s.c.tags,
                b.c.retrieval,
                b.c.settings.label("base_settings"),
            )
            .join(s, (s.c.tenant_id == link.c.tenant_id) & (s.c.id == link.c.source_id))
            .join(b, (b.c.tenant_id == link.c.tenant_id) & (b.c.id == link.c.kb_id))
            .where(link.c.tenant_id == tenant, team_visible(link), team_visible(s), team_visible(b))
        )
        same_text = i.c.content_digest
        own_text = sa.case((i.c.source_id == source_id, 1), else_=0)
        documents = sa.select(
            i.c.id,
            i.c.content_digest,
            i.c.title,
            i.c.source_id,
            i.c.outdated_at,
            i.c.processed_at,
            i.c.created_at,
            sa.func.min(i.c.id).over(partition_by=same_text).label("first_holder"),
            sa.func.max(i.c.id).over(partition_by=same_text).label("last_holder"),
            sa.func.max(own_text).over(partition_by=same_text).label("asked"),
        ).where(
            i.c.tenant_id == tenant,
            answering(i),
            i.c.content_digest.is_not(None),
            team_visible(i),
        )
        async with self.tx() as c:
            readers: dict[str, list[RowMapping]] = {}
            for reader in (await c.execute(reading)).mappings():
                readers.setdefault(reader["source_id"], []).append(reader)
            own = {r["kb_id"] for r in readers.get(source_id, [])}
            feeding = sorted(src for src, read in readers.items() if any(r["kb_id"] in own for r in read))
            if not feeding:
                return []
            if len(feeding) <= IDS_PER_STATEMENT:
                documents = documents.where(i.c.source_id.in_(feeding))
            held = documents.subquery("held")
            sent = [column for column in held.c if column.name in TextCopy.model_fields]
            kept = sa.select(*sent).where(held.c.first_holder != held.c.last_holder, held.c.asked == 1)
            fed = set(feeding)
            found = [r for r in (await c.execute(kept)).mappings() if r["source_id"] in fed]
        holders = Counter(r["content_digest"] for r in found)
        return [
            TextCopy.model_validate({**document, **reader})
            for document in found
            if holders[document["content_digest"]] > 1
            for reader in readers[document["source_id"]]
        ]

    async def piece_metadata(self, tenant: str, item_ids: list[str]) -> dict[str, list[dict[str, JsonValue]]]:
        """The metadata of each live piece of the documents, by document: what a base's metadata conditions are judged
        on. The ids go in batches, since they can outnumber a statement's parameters."""
        ch = kb_chunks
        found: dict[str, list[dict[str, JsonValue]]] = {}
        async with self.tx() as c:
            for some in batched(item_ids, IDS_PER_STATEMENT):
                q = sa.select(ch.c.item_id, ch.c.metadata).where(
                    ch.c.tenant_id == tenant, ch.c.item_id.in_(some), ch.c.withdrawn_at.is_(None), team_visible(ch)
                )
                for item_id, held in await c.execute(q):
                    found.setdefault(str(item_id), []).append(held or {})
        return found

    async def copy_names(self, tenant: str, item_ids: list[str]) -> list[CopyName]:
        """The title and source name of each of `item_ids` the acting team may see, in one statement: the copy a
        duplicate names. An item or source outside the caller's team is left out, so its name never reaches them."""
        if not item_ids:
            return []
        i, s = kb_items, kb_sources
        q = (
            sa.select(i.c.id, i.c.title, s.c.name.label("source_name"))
            .join(s, (s.c.tenant_id == i.c.tenant_id) & (s.c.id == i.c.source_id))
            .where(i.c.tenant_id == tenant, i.c.id.in_(item_ids), team_visible(i), team_visible(s))
        )
        async with self.tx() as c:
            return await rows(c, q, CopyName)

    async def update_run(
        self,
        tenant: str,
        run_id: str,
        values: RunChanges,
        *,
        release: tuple[str, str] | None = None,
        again: tuple[float, str] | None = None,
    ) -> None:
        """`release` (source id, lease owner) frees the source in the same transaction, so a run seen finished never
        holds its source after. `again` (seconds, error) puts the held job back for another try in the same
        transaction, so a run that says it waits for a try, and why, has a job that says the same. Counts with
        readings still open are written with those that ended while the run ran counted by how they ended."""
        r = kb_runs
        async with self.tx() as c:
            # Row locks are taken source first, then run, by every writer of a run's counts, so none deadlock.
            if release is not None:
                await c.execute(_released(tenant, *release))
            open_counts = values.get("counts")
            run = None
            if open_counts and open_counts.get("reading"):
                q = sa.select(r.c.source_id, r.c.trigger, r.c.status).where(
                    r.c.tenant_id == tenant,
                    r.c.id == run_id,
                    any_team(r, "the run being written, to recount it; never shown"),
                )
                run = (await c.execute(q)).one()
                await _hold_source(c, tenant, run.source_id)
            if open_counts is not None:
                late = await _late_spend(c, tenant, run_id)
                if late:
                    open_counts = {**open_counts, **{k: open_counts.get(k, 0) + n for k, n in late.items()}}
                    values = RunChanges(**values)  # a copy: the caller's dict keeps what it sent
                    values["counts"] = open_counts
            if "log" in values:
                log = [*values["log"], *await _late_lines(c, tenant, run_id, values["log"])]
                values = RunChanges(**values)  # a copy: the caller's dict keeps what it sent
                values["log"] = log
            if run is not None and open_counts is not None:
                ended = await _ended_readings(c, tenant, run_id)
                counts, status = _recounted(
                    open_counts, ended, trigger=run.trigger, status=values.get("status", run.status)
                )
                values = RunChanges(**values)  # a copy: the caller's dict keeps what it sent
                values["counts"] = counts
                if "status" in values:
                    values["status"] = status
                if "errors" in values:
                    values["errors"] = await _with_failed_readings(c, tenant, run_id, values["errors"])
            await c.execute(sa.update(r).where(r.c.tenant_id == tenant, r.c.id == run_id).values(**values))
            ended = "status" in values and await _ends_job(c, run_id, values["status"], values.get("errors", []))
            held = HELD.get()
            if again is not None and held is not None and held[1].key == run_id:
                await held[0].retry(held[1], again[0], error=again[1], conn=c)
                ended = True
        if ended:
            # The job is over, or put back: what this task writes after it is not the job's.
            HELD.set(None)

    async def sync_waiting(self, tenant: str, source_id: str) -> bool:
        """Whether a sync of the source is queued or running."""
        r = kb_runs
        query = sa.select(r.c.id).where(
            r.c.tenant_id == tenant, r.c.source_id == source_id, r.c.job_kind.in_(("first_sync", "sync")),
            r.c.status.in_(WAITING), team_visible(r),
        )  # fmt: skip
        async with self.tx() as c:
            return (await c.execute(query.limit(1))).first() is not None

    async def due_now(self, tenant: str, source_id: str) -> None:
        """Makes the source's queued runs' jobs due: those snoozed while another run held the source, not those
        waiting to try again after a failure."""
        r, j = kb_runs, kb_jobs
        waiting = sa.select(r.c.id).where(
            r.c.tenant_id == tenant, r.c.source_id == source_id, WAITS, team_visible(r),
        )  # fmt: skip
        async with self.tx() as c:
            await c.execute(
                sa.update(j)
                .where(j.c.tenant_id == tenant, j.c.key.in_(waiting), j.c.status == QUEUED)
                .values(available_at=db_epoch())
            )

    async def cancel_run(self, tenant: str, run_id: str, *, by: str) -> bool:
        """Ends a queued run and its job, or asks a running one to stop; true when it was one of these and nobody had
        asked yet."""
        r, j, s = kb_runs, kb_jobs, kb_sources
        async with self.tx() as c:
            # The job's row first, as every write of its worker takes it (`tx`), so a cancel and a worker never wait
            # on each other. A claimed job ended here can write nothing more, so its source is freed for the next run.
            mine = sa.select(j.c.id).where(j.c.tenant_id == tenant, j.c.key == run_id)
            job_id = (await c.execute(locked(mine, j))).scalars().first()
            waiting = sa.select(r.c.source_id).where(r.c.tenant_id == tenant, r.c.id == run_id, r.c.status == "queued")
            if job_id is not None and (source_id := (await c.execute(waiting)).scalar()) is not None:
                await c.execute(
                    sa.update(s)
                    .where(
                        s.c.tenant_id == tenant,
                        s.c.id == source_id,
                        s.c.lease_owner.startswith(f"job:{job_id}:", autoescape=True),
                        team_visible(s),
                    )
                    .values(lease_until=None, lease_owner=None)
                )
            queued = await c.execute(
                sa.update(r)
                .where(r.c.tenant_id == tenant, r.c.id == run_id, r.c.status == "queued")
                .values(status="cancelled", cancelled_by=by, finished_at=db_now(), next_try_at=None)
            )
            if queued.rowcount == 1:
                await c.execute(
                    sa.update(j)
                    .where(j.c.tenant_id == tenant, j.c.key == run_id, j.c.status.in_((QUEUED, CLAIMED)))
                    .values(status=DONE, finished_at=db_epoch())
                )
                return True
            q = (
                sa.update(r)
                .where(r.c.tenant_id == tenant, r.c.id == run_id, r.c.status == "running", r.c.cancelled_by.is_(None))
                .values(cancelled_by=by)
            )
            return (await c.execute(q)).rowcount == 1

    async def running_sources(self, tenant: str) -> set[str]:
        q = sa.select(kb_runs.c.source_id).where(
            kb_runs.c.tenant_id == tenant, kb_runs.c.status.in_(WAITING), team_visible(kb_runs)
        )
        async with self.tx() as c:
            return {str(r[0]) for r in await c.execute(q.distinct())}

    async def end_stale_runs(self, tenant: str, *, reason: str) -> int:
        """Ends runs still marked running whose source's lease has lapsed: the process running them stopped, since a
        running sync or rebuild renews its lease for as long as it runs, however long that is. A run with a job is left
        to its job (`end_lost_jobs` ends those whose job failed)."""
        r, s = kb_runs, kb_sources
        held = sa.exists().where(
            s.c.tenant_id == r.c.tenant_id,
            s.c.id == r.c.source_id,
            s.c.lease_until.is_not(None),
            s.c.lease_until >= db_now(),
        )
        async with self.tx() as c:
            q = (
                sa.update(r)
                .where(r.c.tenant_id == tenant, r.c.status == "running", r.c.job_kind.is_(None), ~held)
                .values(status="failed", finished_at=db_now(), log=[reason])
            )
            return int((await c.execute(q)).rowcount or 0)

    async def runs(
        self,
        tenant: str,
        *,
        source_id: str | None = None,
        source_ids: list[str] | None = None,
        run_id: str | None = None,
        limit: int | None = None,
    ) -> list[RunRow]:
        """Runs newest first: of one source, of any of `source_ids`, or one run; `limit` keeps the newest."""
        q = _shown_runs(tenant)
        if source_id is not None:
            q = q.where(kb_runs.c.source_id == source_id)
        if source_ids is not None:
            q = q.where(kb_runs.c.source_id.in_(source_ids))
        if limit is not None:
            q = q.limit(limit)
        if run_id is not None:
            q = q.where(kb_runs.c.id == run_id)
        async with self.tx() as c:
            return await rows(c, q.order_by(kb_runs.c.started_at.desc()), RunRow)

    async def run_under_way(self, tenant: str, source_id: str, at: datetime | None) -> str | None:
        """The source's newest run that had started by `at` (now, with none): the one that indexed a document then. A
        run still queued has read nothing."""
        r = kb_runs.c
        q = _shown_runs(tenant).where(r.source_id == source_id, r.status != "queued")
        if at is not None:
            q = q.where(r.started_at <= at)
        async with self.tx() as c:
            found = await rows(c, q.order_by(r.started_at.desc()).limit(1), RunRow)
        return found[0].id if found else None

    @rerun_as_victim
    async def leave_out(self, tenant: str, item_id: str, why: str) -> bool:
        """Removes a document a rule leaves out once its reading ended, counted and named in the log of the run that
        left it reading. False, with nothing changed, while that run has not written its counts: it is looked at again
        after."""
        i, r = kb_items, kb_runs
        async with isolation.request_transaction(), self.tx() as c:
            q = sa.select(i.c.source_id, i.c.reading_run).where(i.c.tenant_id == tenant, i.c.id == item_id)
            item = (await c.execute(q.where(team_visible(i)))).one_or_none()
            if item is None:
                return False
            if item.reading_run is not None:
                # Those `remove_items` closes.
                await self._hold_changes(c, tenant, kb_changes.c.item_id == item_id)
                try:
                    await _hold_source(c, tenant, item.source_id)
                except SourceGone:
                    return False
                run = sa.select(r.c.status, r.c.log).where(r.c.tenant_id == tenant, r.c.id == item.reading_run)
                found = (await c.execute(run.where(team_visible(r)))).one_or_none()
                if found is None or found.status in ("queued", "running"):
                    return False
                await _count_late(c, tenant, item_id, "excluded")
                logged = sa.update(r).where(r.c.tenant_id == tenant, r.c.id == item.reading_run, team_visible(r))
                await c.execute(logged.values(log=[*(found.log or []), why]))
            await self.remove_items(tenant, [item_id])
            return True

    async def run_page(self, tenant: str, source_id: str, params: ListParams) -> tuple[ListPage, list[RunRow]]:
        """One page of a source's runs, newest first, searched by who started it and how, counted by status in SQL."""
        r = kb_runs.c
        q = _shown_runs(tenant).where(r.source_id == source_id)
        async with self.tx() as c:
            page = await list_page(
                c,
                q,
                params,
                search=[r.started_by, r.trigger],
                sortable={"startedAt": r.started_at},
                default_sort=r.started_at.desc(),
                filters={"status": r.status},
                facets={"status": r.status},
            )
        return page, [RunRow.model_validate(row) for row in page["data"]]

    async def hold(self, tenant: str, item_ids: Sequence[str]) -> None:
        """Holds the documents a request's transaction will write one after another, so it takes them in the order
        every other write of several does (`hold_items`)."""
        async with self.tx() as c:
            await hold_items(c, tenant, item_ids)

    async def stamp_used(self, tenant: str, item_ids: list[str]) -> None:
        """Marks the documents a search returned, those not marked in the last day; the first mark of a team starts
        its count."""
        i = kb_items.c
        now = datetime.now(UTC)
        stale = sa.or_(i.last_used_at.is_(None), i.last_used_at < now - timedelta(days=1))
        mine = (i.tenant_id == tenant, i.id.in_(item_ids), team_visible(kb_items))
        async with self.tx() as c:
            if not (due := (await c.execute(sa.select(i.id).where(*mine, stale))).scalars().all()):
                return
            await hold_items(c, tenant, due)
            await c.execute(sa.update(kb_items).where(*mine, stale).values(last_used_at=now))
            for team in (await c.execute(sa.select(i.team_id).where(*mine).distinct())).scalars().all():
                row = {"tenant_id": tenant, "team_id": team, "started_at": now}
                await c.execute(insert_ignore(c, kb_usage_since, row, keys=("tenant_id", "team_id")))

    async def item_page(self, tenant: str, source_id: str, params: ListParams) -> tuple[ListPage, list[ItemRow]]:
        """One page of a source's documents, oldest first, searched by title or path, filtered and counted by the status
        shown (one being read is `processing`) in SQL."""
        i = kb_items.c
        q = sa.select(*ITEM_COLUMNS, _has_flags(tenant)).where(
            i.tenant_id == tenant, i.source_id == source_id, team_visible(kb_items)
        )
        async with self.tx() as c:
            page = await list_page(
                c,
                q,
                params,
                search=[i.title, i.path],
                sortable=ITEM_SORTS,
                default_sort=i.created_at.asc(),
                filters={"status": SHOWN_ITEM_STATUS},
                facets={"status": SHOWN_ITEM_STATUS},
            )
        return page, [ItemRow.model_validate(row) for row in page["data"]]

    async def drafts(self, tenant: str, item_id: str) -> list[ChangeRow]:
        """The item's FAQ drafts in every state, oldest first."""
        c = kb_changes
        q = (
            sa.select(*CHANGE)
            .where(c.c.tenant_id == tenant, c.c.item_id == item_id, c.c.origin == "faq", team_visible(c))
            .order_by(c.c.changed_at, c.c.id)
        )
        async with self.tx() as conn:
            return await rows(conn, q, ChangeRow)

    async def add_drafts(self, tenant: str, rows: list[DraftWrite]) -> None:
        """Adds a document's new drafts; none for one deleted since they were made."""
        if not rows:
            return
        async with self.tx() as conn:
            team = await self._item_team(conn, tenant, str(rows[0]["item_id"]))
            if team is None:
                return
            await conn.execute(sa.insert(kb_changes), [{**r, "tenant_id": tenant, "team_id": team} for r in rows])

    async def hold_change(self, tenant: str, draft: DraftWrite) -> bool:
        """Adds a sync's change that waits for a decision, in place of the ones still waiting on its item; False,
        with no change added, when the item left the version the change starts from or was deleted; the ones that
        waited are closed all the same, since they start from the version that went too. The waiting changes are taken
        before the item, as an approval takes them, so of the two at once the second waits and sees what the first
        wrote."""
        c, i = kb_changes, kb_items
        item = (i.c.tenant_id == tenant, i.c.id == draft["item_id"], team_visible(i))
        async with self.tx() as conn:
            waiting = (c.c.tenant_id == tenant, c.c.item_id == draft["item_id"], c.c.origin == "sync", team_visible(c))
            await conn.execute(sa.update(c).where(*waiting, c.c.status == "pending").values(status="superseded"))
            row = (await conn.execute(locked(sa.select(i.c.version, i.c.team_id).where(*item), i))).one_or_none()
            if row is None or row.version != draft["from_version"]:
                # What was superseded above started from the version that went too.
                return False
            await conn.execute(sa.insert(c), [{**draft, "tenant_id": tenant, "team_id": row.team_id}])
            return True

    async def items_with_change(self, tenant: str, source_id: str) -> set[str]:
        """The source's items a sync's change waits for a decision on."""
        c = kb_changes
        q = sa.select(c.c.item_id).where(
            c.c.tenant_id == tenant,
            c.c.source_id == source_id,
            c.c.origin == "sync",
            c.c.status == "pending",
            team_visible(c),
        )
        async with self.tx() as conn:
            return {str(r.item_id) for r in await conn.execute(q)}

    async def close_changes(self, tenant: str, item_id: str, *, but: str | None = None) -> None:
        """Closes a sync's changes that wait on the item, since its source holds another text now: approving one would
        bring back a text the source no longer has. The one to the content `but` (a digest) stays."""
        c = kb_changes
        q = sa.update(c).where(
            c.c.tenant_id == tenant,
            c.c.item_id == item_id,
            c.c.origin == "sync",
            c.c.status == "pending",
            team_visible(c),
        )
        if but is not None:
            q = q.where(c.c.detail["digest"].as_string() != but)
        async with self.tx() as conn:
            await conn.execute(q.values(status="superseded"))

    async def holds_file(self, tenant: str, item_id: str, file_id: str) -> bool:
        """Whether a sync's change that waits for a decision on the item holds the version built from `file_id`."""
        c = kb_changes
        q = sa.select(c.c.id).where(
            c.c.tenant_id == tenant,
            c.c.item_id == item_id,
            c.c.origin == "sync",
            c.c.status == "pending",
            c.c.detail["held", "item", "file_id"].as_string() == file_id,
            team_visible(c),
        )
        async with self.tx() as conn:
            return (await conn.execute(q.limit(1))).first() is not None

    async def sync_change_of(self, tenant: str, item_id: str, digest: str, statuses: Sequence[str]) -> bool:
        """Whether a sync's change to this content (`digest`) of the item is in one of `statuses`. The version a change
        holds, with its chunks, is not read."""
        c = kb_changes
        q = sa.select(c.c.id).where(
            c.c.tenant_id == tenant,
            c.c.item_id == item_id,
            c.c.origin == "sync",
            c.c.status.in_(statuses),
            c.c.detail["digest"].as_string() == digest,
            team_visible(c),
        )
        async with self.tx() as conn:
            return (await conn.execute(q.limit(1))).first() is not None

    async def update_change(self, tenant: str, change_id: str, values: ChangeChanges) -> bool:
        """Whether a row was written. A person's decision or edit (`decided_by` or `detail`), and a sync's mark that
        a newer change replaces this one (`superseded`), are written only while the change can still be decided: of
        two made at once the second writes nothing, so a sync never writes over a decision. A sync's mark that an
        approved pair is due a second look (`source_changed`) is written only on an approved one."""
        c = kb_changes
        q = sa.update(c).where(c.c.tenant_id == tenant, c.c.id == change_id, team_visible(c))
        if "decided_by" in values or "detail" in values or values.get("status") == "superseded":
            q = q.where(c.c.status.in_(DECIDABLE))
        elif values.get("status") == "source_changed":
            q = q.where(c.c.status == "approved")
        async with self.tx() as conn:
            return (await conn.execute(q.values(**values))).rowcount > 0

    @rerun_as_victim
    async def replace_faq_units(self, tenant: str, item_id: str, units: list[FaqUnitWrite]) -> None:
        """The item's approved FAQ pairs as units of its live pieces, in place of the ones it had."""
        u, ch = kb_units, kb_chunks
        live = sa.select(ch.c.id).where(
            ch.c.tenant_id == tenant, ch.c.item_id == item_id, ch.c.withdrawn_at.is_(None), team_visible(ch)
        )
        async with self.tx() as conn:
            await hold_items(conn, tenant, [item_id])
            await conn.execute(
                sa.delete(u).where(
                    u.c.tenant_id == tenant,
                    u.c.item_id == item_id,
                    u.c.kind == "faq",
                    u.c.chunk_id.in_(live),
                    team_visible(u),
                )
            )
            if units and (team := await self._item_team(conn, tenant, item_id)) is not None:
                await add_units(conn, [UnitStored(**x, tenant_id=tenant, team_id=team) for x in units])

    async def changes(self, tenant: str, *, ids: list[str] | None = None) -> list[ChangeRow]:
        q = sa.select(*CHANGE).where(kb_changes.c.tenant_id == tenant, team_visible(kb_changes))
        if ids is not None:
            q = q.where(kb_changes.c.id.in_(ids))
        async with self.tx() as c:
            return await rows(c, q.order_by(kb_changes.c.changed_at.desc()), ChangeRow)

    async def change_page(
        self,
        tenant: str,
        *,
        view: str,
        owner: str,
        kb_id: str | None,
        search: str | None,
        origins: list[str] | None,
        page: int,
        page_size: int,
    ) -> ChangePage:
        """One page of the Changes queue, filtered, counted and paged in the database: `view` open (waiting for a
        decision), mine (waiting, on a source `owner` answers for), resolved or all; `kb_id` the changes of that base's
        sources; `search` in the title or section; `origins` (sync, faq) after the origin facet is counted."""
        c, s = kb_changes, kb_sources
        waiting = c.c.status.in_(DECIDABLE)
        mine = sa.and_(waiting, s.c.owner == owner)
        views: dict[str, sa.ColumnElement[bool]] = {
            "open": waiting,
            "mine": mine,
            "resolved": sa.not_(waiting),
            "all": sa.true(),
        }
        joined = c.outerjoin(s, sa.and_(s.c.tenant_id == c.c.tenant_id, s.c.id == c.c.source_id))
        scope: list[sa.ColumnElement[bool]] = [c.c.tenant_id == tenant, team_visible(c)]
        if kb_id is not None:
            linked = sa.select(kb_base_sources.c.source_id).where(
                kb_base_sources.c.tenant_id == tenant, kb_base_sources.c.kb_id == kb_id, team_visible(kb_base_sources)
            )
            scope.append(c.c.source_id.in_(linked))
        if search:
            scope.append(sa.or_(contains(c.c.title, search), contains(c.c.section, search)))
        shown = [*scope, views.get(view, sa.false())]
        listed = [*shown, c.c.origin.in_(origins)] if origins else shown

        def tally(when: sa.ColumnElement[bool]) -> sa.ColumnElement[Any]:
            return sa.func.coalesce(sa.func.sum(sa.case((when, 1), else_=0)), 0)

        async with self.tx() as conn:
            mine_n, open_n, done_n = (
                await conn.execute(
                    sa.select(tally(mine), tally(waiting), tally(sa.not_(waiting))).select_from(joined).where(*scope)
                )
            ).one()
            facet = {
                str(o): int(n)
                for o, n in await conn.execute(
                    sa.select(c.c.origin, sa.func.count()).select_from(joined).where(*shown).group_by(c.c.origin)
                )
            }
            total = int(await conn.scalar(sa.select(sa.func.count()).select_from(joined).where(*listed)) or 0)
            size = max(1, page_size)
            page = max(1, min(page, -(-total // size) or 1))
            q = (
                sa.select(*CHANGE)
                .select_from(joined)
                .where(*listed)
                .order_by(c.c.changed_at.desc(), c.c.id)
                .offset((page - 1) * size)
                .limit(size)
            )
            found = await rows(conn, q, ChangeRow)
        return ChangePage(found, total, {"mine": int(mine_n), "open": int(open_n), "resolved": int(done_n)}, facet)


# What `kb.changed` carries of a base: its label as other services show it.
LABEL = (kb_bases.c.id, kb_bases.c.team_id, kb_bases.c.name, kb_bases.c.color, kb_bases.c.revision)


class BaseLabel(Out):
    id: str
    team_id: str
    name: str
    color: str
    revision: int


async def _changed(c: AsyncConnection, tenant: str, row: BaseLabel, *, deleted: bool = False) -> None:
    """`kb.changed` on the outbox, in the transaction that made the change: the base's id, name, colour and
    revision, for the copies of the names other services keep (ops_store.copies)."""
    payload = KbChanged(id=row.id, name=row.name, colour=row.color, deleted=deleted)
    revision = row.revision + (1 if deleted else 0)
    event = Event(name="kb.changed", tenant_id=tenant, team_id=row.team_id, revision=revision, payload=payload)
    await add_event(c, kb_outbox, event)


def _released(tenant: str, source_id: str, owner: str) -> sa.Update:
    s = kb_sources
    return (
        sa.update(s)
        .where(s.c.tenant_id == tenant, s.c.id == source_id, s.c.lease_owner == owner, team_visible(s))
        .values(lease_until=None, lease_owner=None)
    )


# The trigger of a run that reads one item a caller pushed.
PUSHED = "pushed"


def run_status(counts: Mapping[str, int], *, trigger: str) -> RunStatus:
    """A finished run's status from its counts. A settings rebuild re-reads documents already indexed, so a failure
    there leaves the rest answering (partial); a sync with failures and nothing indexed failed."""
    failed = counts.get("failed", 0)
    if trigger == "settings":
        return "partial" if failed else "success"
    return "failed" if failed and not counts.get("upserted", 0) else "partial" if failed else "success"


def _recounted(
    counts: Mapping[str, int], ended: Mapping[str, int], *, trigger: str, status: RunStatus
) -> tuple[dict[str, int], RunStatus]:
    """A run's counts with the readings that ended after it counted them (`ended`, by item status) moved off Reading
    to Failed, or to what indexed means for the run (upserted, or rebuilt for a rebuild). The status follows only when
    it is the one its counts gave: cancelled, skipped, or a status a sync set for another reason stays."""
    moved = dict(counts)
    for outcome, n in ended.items():
        took = min(n, moved.get("reading", 0))
        indexed = "rebuilt" if trigger == "settings" else "upserted"
        key = outcome if outcome in ("failed", "excluded") else indexed
        moved["reading"] = moved.get("reading", 0) - took
        moved[key] = moved.get(key, 0) + took
    follows = status == run_status(counts, trigger=trigger)
    return moved, run_status(moved, trigger=trigger) if follows else status


async def _hold_source(c: AsyncConnection, tenant: str, source_id: str) -> SourceAsSaved:
    """Locks the source's row until the transaction ends and answers what of it passages take, which no save
    changes meanwhile. A run's counts are read, changed and written back as one
    JSON value, so whoever moves a reading in them takes this lock first (then items, then runs): two readings ending
    at once each count. A run's own write with no reading open locks only the run's row. SourceGone when a delete of
    the source came first."""
    s = kb_sources
    held = any_team(s, "a row lock on the source of a document the caller writes, by its id")
    q = sa.select(*(s.c[name] for name in SourceAsSaved._fields))
    row = (await c.execute(locked(q.where(s.c.tenant_id == tenant, s.c.id == source_id, held), s))).one_or_none()
    if row is None:
        raise SourceGone(source_id)
    return SourceAsSaved(*row)


def _is_spend(key: str) -> bool:
    return key in ("modelCalls", "inputTokens", "outputTokens") or key.startswith("modelCalls.")


async def _late_spend(c: AsyncConnection, tenant: str, run_id: str) -> dict[str, int]:
    """The model spend stored on a run still running. A run writes its own spend only with its end, so what a running
    row holds came from readings that ended meanwhile (add_to_run), and the run's next write would drop it. The run's
    row stays locked until that write, which locks it anyway, so spend cannot be added between the two."""
    r = kb_runs
    held_by = any_team(r, "the run's own spend, carried into its next write; never shown")
    q = sa.select(r.c.status, r.c.counts).where(r.c.tenant_id == tenant, r.c.id == run_id, held_by)
    row = (await c.execute(locked(q, r))).one_or_none()
    if row is None or row.status != "running":
        return {}
    held = _whole_counts(row.counts)
    stored = cast(dict[str, int], held) if isinstance(held, dict) else {}
    return {k: n for k, n in stored.items() if _is_spend(k) and n}


async def _late_lines(c: AsyncConnection, tenant: str, run_id: str, log: Sequence[str]) -> list[str]:
    """The lines on the run's row that `log`, about to replace them, does not start with. A run's log only grows, and
    each write of it starts from the lines the run was read with, so any more came from readings that ended meanwhile
    (add_to_run). The row stays locked until the write."""
    r = kb_runs
    held_by = any_team(r, "the run's own log, carried into its next write; never shown")
    q = sa.select(r.c.log).where(r.c.tenant_id == tenant, r.c.id == run_id, held_by)
    row = (await c.execute(locked(q, r))).one_or_none()
    stored: list[str] = list(row.log or []) if row is not None else []
    same = next((n for n, (a, b) in enumerate(zip(stored, log, strict=False)) if a != b), min(len(stored), len(log)))
    return stored[same:]


async def _ended_readings(c: AsyncConnection, tenant: str, run_id: str) -> dict[str, int]:
    """The items `run_id` counted as reading whose reading has since ended, by their status (failed, indexed)."""
    i = kb_items
    q = (
        sa.select(i.c.status, sa.func.count())
        .where(
            i.c.tenant_id == tenant,
            i.c.reading_run == run_id,
            i.c.status.in_(("failed", "indexed")),
            any_team(i, "the run's own item counts by status, for the run's totals; never shown"),
        )
        .group_by(i.c.status)
    )
    return {str(status): int(n) for status, n in (await c.execute(q)).all()}


async def _with_failed_readings(
    c: AsyncConnection, tenant: str, run_id: str, listed: list[RunError], *, only: str | None = None
) -> list[RunError]:
    """`listed` with a line for each document `run_id` left reading whose reading has since failed (`only` that one),
    once each."""
    i = kb_items
    q = sa.select(i.c.id, i.c.title, i.c.error_class, i.c.error).where(
        i.c.tenant_id == tenant,
        i.c.reading_run == run_id,
        i.c.status == "failed",
        any_team(i, "the run's own failed documents, for the run's errors"),
    )
    if only is not None:
        q = q.where(i.c.id == only)
    have = {e.get("itemId") for e in listed}
    found = (await c.execute(q.order_by(i.c.id))).all()
    return [*listed, *(parse_line(str(r.id), r.title, r.error_class, r.error) for r in found if r.id not in have)]


async def _count_late(c: AsyncConnection, tenant: str, item_id: str, outcome: str) -> None:
    """Moves one reading that ended after its run was written from Reading to `outcome` on that run, and on no other:
    a run still running counts it when it writes its counts, and an item no run left waiting moves nothing."""
    i, r = kb_items, kb_runs
    run_id = (
        await c.execute(sa.select(i.c.reading_run).where(i.c.tenant_id == tenant, i.c.id == item_id))
    ).scalar_one_or_none()
    if run_id is None:
        return
    q = sa.select(r.c.trigger, r.c.status, r.c.counts, r.c.errors).where(r.c.tenant_id == tenant, r.c.id == run_id)
    run = (await c.execute(q)).one_or_none()
    if run is None or run.status == "running":
        return
    stored = cast(dict[str, int], _whole_counts(run.counts))
    counts, status = _recounted(stored, {outcome: 1}, trigger=run.trigger, status=run.status)
    errors = await _with_failed_readings(c, tenant, run_id, run.errors, only=item_id)
    q = sa.update(r).where(r.c.tenant_id == tenant, r.c.id == run_id)
    await c.execute(q.values(counts=counts, status=status, errors=errors))


def engine_for(url: str) -> AsyncEngine:
    return open_database(url)
