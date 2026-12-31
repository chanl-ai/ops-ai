"""Knowledge bases and sources as the console reads them (apps/console/src/lib/types/knowledge.ts): rows with joined
names, details with attached sources, and lists paged and filtered on the server.

Fields this slice does not run yet (access settings, precedence, automation, schedules) are served with the values a
new knowledge base or source starts with, so the console's pages render without a mock;
docs/services/kb-service/overview.md gives the designed surface and says which part is built.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import dataclasses
import hashlib
import re
import time
from collections import Counter
from collections.abc import AsyncGenerator, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import (
    UTC,
    date,
    datetime,
    timedelta,
)
from pathlib import PurePosixPath
from typing import Any, Literal, NamedTuple, NotRequired, TypedDict, cast

from pydantic import BaseModel, TypeAdapter, ValidationError

from ops_access import can, require_provisioner
from ops_contracts.chat import StepUsage
from ops_contracts.knowledge_answer import cited_numbers, states_no_answer, withheld
from ops_documents_client import DocumentsRefused
from ops_identity import Principal, ServiceUnreachable
from ops_ingest import InvalidIngestError, ParsedDocument, SplitResult, split, validate_settings
from ops_ingest.models import (
    AI_STEPS,
    SPLIT_AI_STEPS,
    FaqPair,
    IngestApproval,
    IngestSettings,
    IngestStrategy,
    SampleBlock,
)
from ops_ingest.parsers import MAX_FILE_BYTES
from ops_ingest.rules import ItemFacts
from ops_ingest.split import LEGACY_DOCUMENTS_SPLIT, ai_step_allowed, document_digest
from ops_ingest.strategies.clean import clean_document
from ops_ingest.strategies.faq import piece_digest
from ops_ingest.text import approx_tokens
from ops_kb import stages
from ops_kb.item_text import ChunkChange, RemovalRule, cleaner, item_text
from ops_kb.leave_out import LeaveOut, without_left_out
from ops_service_kit import narrow
from ops_service_kit.errors import ApiError, Conflict, Forbidden, NotFound, ServiceUnavailable, ValidationFailed
from ops_service_kit.http import Json, JsonValue, OptionsJSON, PageJSON, options_page, options_window
from ops_service_kit.ids import new_id
from ops_service_kit.listing import ListParams
from ops_service_kit.logging import get_logger
from ops_service_kit.names import slugify
from ops_service_kit.narrow import a_list, as_json, json_list, json_object
from ops_service_kit.settings import CardLimits, Settings
from ops_sources import WHOLE_BYTES, find_places, refuse_while_disconnected
from ops_store import documents, isolation
from ops_store.job_runner import JobRunner
from ops_store.jobs import LeaseLost
from ops_store.listing import ListPage
from ops_store.schedule import last_slot, next_run

from . import cleanup, multi_base, usage
from .agents import AgentDirectory, Usage
from .ai import CARD_STEP, AiClient, AiClients, SharedReplies, ai_run, card_lost_claims, on_step, spent_on
from .cards import CardNotWritten, on_stored_pieces, repointed, shown_claims, write_card
from .embedding import Embedder, EmbedFailed, current_model, embed_pending
from .files import FileIntake, FileMissing, FileNotScanned, FileRejected, Stored
from .origin import Origin, source_team
from .people import FORMER_MEMBER, PeopleDirectory, is_person_key
from .query_steps import (
    RERANK_CHARS,
    RERANK_FLOOR,
    RERANK_MARGIN_S,
    RERANK_POOL,
    RERANK_SYSTEM,
    REWRITE_MODES,
    NotFoundAnswer,
    QueryModel,
    QueryStepFailed,
    RerankTrace,
    RewriteTrace,
    StepSpend,
    ms_since,
    names_absent,
    steps_for,
)
from .reading_jobs import READING_JOB, ReadingJob
from .readings import (
    READING_PENDING,
    ReadingAnswer,
    Readings,
    never_read_again,
    older_reader,
    page_readers,
    parsed_of,
    read_with,
    todays,
)
from .repeats import lines_of, repeated, without
from .retrieval import (
    ANSWER_FLOOR,
    ANSWER_MEANING_FLOOR,
    PER_ITEM,
    RESCUE_SCORE,
    BaseRule,
    Found,
    Lane,
    LeftOut,
    Passage,
    Retriever,
    Scope,
    Search,
    kept,
    left_out,
    none_answers,
)
from .schemas import (
    AccessSettings,
    AnswerSettings,
    IndexJob,
    ItemReading,
    Narrowed,
    PassageOut,
    PreviewIn,
    ReadingPage,
    RetrievalSettings,
    ScopesIn,
    ScopesPage,
    SearchOut,
    SkippedSource,
    SourceDefaults,
    SourceHealth,
    SourcePreview,
    SyncSettings,
    Tombstone,
    Trial,
)
from .search import lanes_for
from .settled import EXCLUDED, Settled, parse_error, settled_new, settled_row
from .source_settings import (
    FILE_SPLIT,
    WEB_SCHEDULE,
    Cleaning,
    InvalidSettings,
    SourceSettings,
    index_key,
    legacy_key,
    merged,
    offered,
    rebuild_for,
    split_settings,
    stored,
    wire,
)
from .store import DECIDABLE, KnowledgeStore, rerun_as_victim
from .store.document_list import doc_type, document_page, feed_of
from .store.knowledge import (
    HELD,
    NEWEST_NOT_INDEXED,
    PUSHED,
    SHOWN_STATUS,
    SKIPPED_COPY,
    WAITING,
    AuditEntry,
    BaseChanges,
    BaseRow,
    CardWrite,
    ChangeChanges,
    ChangeRow,
    ChangeWrite,
    ChunkRow,
    DraftWrite,
    FaqUnitWrite,
    FlagRow,
    ItemChanges,
    ItemFetched,
    ItemRow,
    ItemSettled,
    ItemWrite,
    JobRun,
    NewBase,
    NewSource,
    PieceWrite,
    QueuedKeys,
    RunChanges,
    RunDocument,
    RunError,
    RunRow,
    RunStatus,
    RunWrite,
    SourceChanges,
    SourceGone,
    SourceRow,
    TeamBusy,
    TextCopy,
    UnitWrite,
    VersionWrite,
    base_health,
    copy_order,
    job_lease,
    jobs_for,
    next_run_id,
    run_status,
)
from .store.passage_details import SourceAsSaved, passage_details
from .store.vectors import PgVectorStore
from .title_rules import has_title_rule, ruled_out
from .tool_sources import (
    HOSTS,
    TRIES_KEPT,
    Declared,
    ToolReader,
    Tries,
    declared_source,
    declared_sources,
    preview_of,
    refusal_of,
    scopes_of,
    source_config,
    sync_tool_source,
    waiting_in,
)
from .trust import ItemPlace, Trust, by_trust, level_of

# A new knowledge base's retrieval settings. searchMode, hybridWeight, chunkLimit, chunksPerDocument and the thresholds
# decide every search of it (retrieval.py); rerank, rewrite and rewriteInstructions turn on the steps around it
# (query_steps.py), on the chat-model alias queryModel (empty: the environment's kb_query_alias); the scope and filter
# fields narrow which of its pieces a search may return. Keys a base stored before they were dropped (model,
# answerShape, ...) are ignored.
#
# The settings sections below are read from what a base stored, which a patch merged in unchecked before the sections
# were validated: a number may be stored as 8.0, "8" or true, so numbers are read with int()/float() where they are
# used, and a list, string or filter a read takes with `or` may be null.
type Number = int | float | str | bool


class Retrieval(TypedDict):
    """The retrieval settings a search reads (`search_settings`, `scope_of`): checked there, so a value nothing here
    reads, or reads through str()/bool(), may hold any JSON as it always could."""

    searchMode: JsonValue
    hybridWeight: Number
    rerank: JsonValue
    chunkLimit: Number
    chunksPerDocument: Number
    threshold: Number
    meaningThreshold: Number
    answerThreshold: Number
    answerMeaningThreshold: Number
    rerankThreshold: Number
    rewrite: JsonValue
    rewriteInstructions: JsonValue
    queryModel: JsonValue
    # The scope lists and the filter are read with tuple() and dict() as they always were (`scope_of`), so any JSON a
    # base stored before saves were checked reads as it did: a string as its letters, [] as no filter.
    scopeCollections: JsonValue
    scopeSourceIds: JsonValue
    tagsInclude: JsonValue
    tagsExclude: JsonValue
    includeUntagged: JsonValue
    filters: JsonValue


class Answer(TypedDict):
    shape: str
    withholdUncited: bool
    declineOtherSubjects: bool
    noAnswerMessage: str


@dataclass(frozen=True)
class Written:
    """An answer under a base's answer settings: its text, the shape it took, how long writing it took, why none was
    written when the model could not, and whether it was declined (then it cites nothing)."""

    answer: str
    shape: str
    synthesis_ms: int
    skipped: str | None
    declined: bool
    # What writing it spent, None when no model was asked.
    cost: StepUsage | None = None


class Sync(TypedDict):
    changes: str
    removedAtSource: str
    staleAfterDays: Number
    notifyOnFailure: bool
    leaveOutOutdated: bool
    keepUnansweredQuestions: bool


# Why a refresh skipped a source the caller may not see: its id alone is told, with no name and no state.
UNSEEN_SOURCE = "You cannot see this source, so it was not synced."
GONE_SOURCE = "This source was deleted, so it was not synced."

# The sync rules a source's page shows, each decided by the bases it feeds.
type SharedRule = Literal["changes", "removedAtSource", "staleAfterDays", "notifyOnFailure"]
SHARED_RULES: tuple[SharedRule, ...] = ("changes", "removedAtSource", "staleAfterDays", "notifyOnFailure")


class RuleInForceView(TypedDict):
    value: str | Number | bool
    bases: list[Json]
    setInAnotherBase: bool


class Mcp(TypedDict, total=False):
    enabled: bool
    toolName: str


class Access(TypedDict):
    mcp: Mcp


class SourceSplit(TypedDict):
    strategies: list[str]
    size: Number
    overlap: Number
    childSize: Number
    joinSections: bool


class BaseSettings(TypedDict):
    """The sections a base keeps in its `settings` column."""

    answer: Answer
    sync: Sync
    access: Access
    sourceDefaults: SourceSplit


class Sections(BaseSettings):
    """Every settings section of a base as it applies: its retrieval column and its settings column. Retrieval stays
    JSON here: a reply or a save passes it on as stored, and only a search reads its keys (`Retrieval`)."""

    retrieval: Json


RETRIEVAL = documents.stored(Retrieval)
SECTIONS_READ = documents.stored(Sections)

DEFAULT_RETRIEVAL: Retrieval = {
    "searchMode": "hybrid",
    "hybridWeight": 0.6,
    "rerank": True,
    "chunkLimit": 8,
    "chunksPerDocument": PER_ITEM,
    "threshold": 0.5,
    "meaningThreshold": 0.38,
    "answerThreshold": ANSWER_FLOOR,
    "answerMeaningThreshold": ANSWER_MEANING_FLOOR,
    "rerankThreshold": RERANK_FLOOR,
    "rewrite": "off",
    "rewriteInstructions": "",
    "queryModel": "",
    "scopeCollections": [],
    "scopeSourceIds": [],
    "tagsInclude": [],
    "tagsExclude": [],
    "includeUntagged": True,
    "filters": {"match": "all", "conditions": []},
}
NO_ANSWER = "I could not find that in the knowledge base."
# Said for an answer held back because it names no passage, on a base that keeps the default no-answer message: the
# passages were found, so "could not find" would be untrue. `answerSkipped` carries NOT_CITED on every base.
ANSWER_NOT_TIED = "The answer written could not be tied to a page, so it is not shown."
NOT_CITED = "not_cited"
ANSWER_SLOW = "The answer is taking longer than expected. The passages that matched are listed below."
ANSWER_NOT_WRITTEN = "An answer could not be written just now. The passages that matched are listed below."
ANSWER_UNREACHABLE = (
    "The model provider could not be reached, so no answer was written. The passages that matched are listed below."
)
# What a skipped answer says for the reasons that are about time or reach; any other reason says ANSWER_NOT_WRITTEN. A
# provider that was reached and was slow reads as slow, one that never took the connection reads as unreachable.
ANSWER_WORDS = {
    "timeout": ANSWER_SLOW,
    "model_unavailable: provider_timeout": ANSWER_SLOW,
    "model_unavailable: models_timeout": ANSWER_SLOW,
    "model_unavailable: provider_unreachable": ANSWER_UNREACHABLE,
}
# The base's other settings sections, kept in its `settings` column; `access.mcp.toolName` defaults to search_<slug>.
DEFAULT_SETTINGS: BaseSettings = {
    "answer": {
        "shape": "answer_with_citations",
        "withholdUncited": True,
        "declineOtherSubjects": True,
        "noAnswerMessage": NO_ANSWER,
    },
    "sync": {
        "changes": "apply",
        "removedAtSource": "remove",
        "staleAfterDays": 365,
        "notifyOnFailure": True,
        "leaveOutOutdated": True,
        "keepUnansweredQuestions": True,
    },
    "access": {"mcp": {"enabled": False}},
    "sourceDefaults": {"strategies": [*FILE_SPLIT], "size": 400, "overlap": 40, "childSize": 120, "joinSections": True},
}
SECTIONS: dict[str, type[BaseModel]] = {
    "retrieval": RetrievalSettings,
    "answer": AnswerSettings,
    "sync": SyncSettings,
    "access": AccessSettings,
    "sourceDefaults": SourceDefaults,
}
# What each preset fills over the defaults; every value stays editable afterwards, and the base does not remember
# which preset it started from. `raw` is shown as "Search only": an agent or workflow answers from the pieces.
PRESETS: dict[str, dict[str, Json]] = {
    "balanced": {
        "retrieval": {"chunkLimit": 8, "threshold": 0.5, "meaningThreshold": 0.38},
        "answer": {"shape": "answer_with_citations", "withholdUncited": True},
    },
    "precise": {
        # Its floors are the defaults' answer floors, so its own answer floors sit above them.
        "retrieval": {
            "chunkLimit": 5,
            "threshold": 0.65,
            "meaningThreshold": 0.45,
            "answerThreshold": 0.75,
            "answerMeaningThreshold": 0.5,
        },
        "answer": {"shape": "answer_with_citations", "withholdUncited": True},
    },
    "raw": {
        "retrieval": {"chunkLimit": 10, "threshold": 0.4, "meaningThreshold": 0.3},
        "answer": {"shape": "chunks", "withholdUncited": False},
    },
}
SOURCE_TYPES_IN_PHASE = ("file", "text", "push", "tool")
# Kinds whose items are written through the API (POST /v1/sources/{id}/items) and kept as files like uploads: typed
# text from the console's editor, and items another system pushes. A file source's items come from Files instead.
WRITTEN_TYPES = ("text", "push")
# The mime an item written as text is stored under unless the caller names another text type.
WRITTEN_TEXT_MIMES = {"text/markdown": ".md", "text/plain": ".txt", "text/html": ".html"}
SENSITIVITIES = ("internal", "confidential", "restricted")
# Who reads a source's documents: everyone on the team that uses the base. The only value a source takes.
SOURCE_ACCESS = "team"
MAX_PAGE_SIZE = 100
# A sync or rebuild holds its source's lease this long at a time and renews it every third of that while it runs, so
# a run that stops (its process gone) frees the source within LEASE, and a long one never loses it.
LEASE = timedelta(minutes=2)
# What the log of a run that lost its source's lease ends with.
LEASE_GONE = "Stopped: this run lost its lease on the source, so another run may be reading it. Sync again to finish."


@dataclass(frozen=True)
class Who:
    tenant_id: str
    email: str
    team_id: str | None
    # The verified caller, which `ops_access.can` decides on. None for the seed, which acts as the system.
    caller: Principal | None = None
    # A person's own identity headers, passed on when this service asks another on their behalf (a new source's
    # hosts, decided by the account's egress rule as theirs); empty for a service, the seed and the schedule.
    credentials: dict[str, str] = field(default_factory=dict[str, str])

    def require_builder(
        self, team_id: str | None, what: str, step: str = "edit", protection: str | None = None
    ) -> None:
        """`can(knowledge, step)` in the team that owns the record, or the team the request acts in for a create or
        a record no team owns: 403 `role_required` naming the action and `what` otherwise. `what` is the thing alone:
        the check says the step before it ("Your role cannot delete Holiday hours"). Knowledge is shared by its
        team, so the grid gives every builder and admin of the team `knowledge.edit` on all of it."""
        if self.caller is None:
            return
        can(self.caller, "knowledge", step, team=team_id or self.team_id, what=what, protection=protection)

    def reads(self, team_id: str | None) -> bool:
        """Whether a person may read the team's knowledge (knowledge.view, what search asks). A service and the seed
        are decided by the write's own check."""
        if self.caller is None or self.caller.kind == "service":
            return True
        try:
            can(self.caller, "knowledge", "view", team=team_id or self.team_id, what="knowledge")
        except Forbidden:
            return False
        return True

    def may_manage_apps(self) -> bool:
        """Whether the caller may turn the team's apps on and set them up (connections.manage)."""
        if self.caller is None:
            return True
        try:
            can(self.caller, "connections", "manage", team=self.team_id, what="the team's apps")
        except Forbidden:
            return False
        return True

    def require_provisioner_for(self, body: Provisioned | Mapping[str, JsonValue]) -> None:
        """Only the provisioning service sets `templateId` or `protection`; the seed, with no caller, may."""
        if self.caller is not None and (body.get("templateId") is not None or body.get("protection") is not None):
            require_provisioner(self.caller, "knowledge")


def _read_under(item: ItemRow, source: SourceRow, version: str, key: str) -> bool:
    """Whether the item was indexed from the reading `version` and settings `key` name: its OCR and language (an
    item's `read_with`) and the picture level its source asks at, the part a retry describes pages under."""
    ocr, language, *pictures = key.split(":")
    return item.read_with == f"{version}:{ocr}:{language}" and pictures[:1] == [f"p-{source.sensitivity}"]


def _iso(v: datetime | None) -> str | None:
    return v.astimezone(UTC).isoformat() if v else None


def strictest(rules: Sequence[Sync]) -> Sync:
    """One rule from the bases that share a source: when they differ the strictest wins (review over apply, keep over
    remove, the fewest days to stale, notify when any base asks)."""
    if not rules:
        return {**DEFAULT_SETTINGS["sync"]}
    return {
        "changes": "review" if any(r["changes"] == "review" for r in rules) else "apply",
        "removedAtSource": "keep" if any(r["removedAtSource"] == "keep" for r in rules) else "remove",
        "staleAfterDays": min(int(r["staleAfterDays"]) for r in rules),
        "notifyOnFailure": any(bool(r["notifyOnFailure"]) for r in rules),
        "leaveOutOutdated": any(bool(r["leaveOutOutdated"]) for r in rules),
        "keepUnansweredQuestions": any(bool(r["keepUnansweredQuestions"]) for r in rules),
    }


def rules_in_force(who: Who, feeding: list[tuple[BaseRow, Sync]]) -> dict[SharedRule, RuleInForceView]:
    """Each shared rule as syncs apply it, with the bases that set it: only those the caller may read are named, and
    when none of them may be, the rule says it is set in another base."""
    force = strictest([rule for _, rule in feeding])
    found: dict[SharedRule, RuleInForceView] = {}
    for key in SHARED_RULES:
        setting = [b for b, rule in feeding if rule[key] == force[key]]
        named = sorted((b for b in setting if who.reads(b.team_id)), key=lambda b: (b.name.lower(), b.id))
        found[key] = {
            "value": force[key],
            "bases": [{"id": b.id, "name": b.name} for b in named],
            "setInAnotherBase": bool(setting) and not named,
        }
    return found


def _slug(name: str) -> str:
    # Cut to the slug column (200) so a long name saves; the unbounded slug a name alone made was a 500.
    return slugify(name, width=200, sep="_")


def page_name(title: str) -> str:
    """The name a page written under `title` is stored by: the one rule, so two spellings of a title that give the
    same name are the same page."""
    return f"{_slug(title) or 'page'}.md"


# How many documents of the same title a lookup lists.
SAME_TITLE_MAX = 20


def pagination(total: int, page: int, page_size: int) -> PageJSON:
    """The pagination block for `total` rows, `page` held to the pages there are (a store pages the same way)."""
    total_pages = max(1, -(-total // page_size))
    page = max(1, min(page, total_pages))
    return {
        "page": page,
        "pageSize": page_size,
        "total": total,
        "totalPages": total_pages,
        "hasNext": page < total_pages,
        "hasPrev": page > 1,
    }


# The Documents table's filters that are facets, by the row field each counts.
DOCUMENT_FACETS = (
    "feed",
    "sourceId",
    "status",
    "collection",
    "docType",
    "freshness",
    "sensitivity",
    "tags",
    "state",
    "owner",
    "empty",
    "staleReason",
    "unused",
)
# The settings a source's patch may change, each validated and applied by its stage (source_settings.py).
SETTINGS_KEYS = ("parsing", "cleaning", "ingest", "rules", "metadataMapping", "schedule", "aiCeiling", "trust")
# The keys in a source's `config` that settle the table rows default on it (`split_upgrade`); the API never shows them.
# The schedule cannot tell a person's choice of the old steps from the old default, so a source is moved once. MOVED:
# the source was made while rows are the default, or the schedule moved it there. REVERTED: the schedule moved it back.
TABLE_ROWS_MOVED = "tableRowsMoved"
TABLE_ROWS_REVERTED = "tableRowsReverted"
# The key in a base's `settings`, beside its sections, that says a person turned Table rows off for it. The old steps
# are also what every base saved before rows existed, so the list alone cannot tell the two apart; a save that names
# exactly them sets this, and a base without it reads that list as the default. The API never shows it.
TABLE_ROWS_OFF = "tableRowsOff"
# Its mirror for an install whose default is off: a person turned Table rows on for the base. The steps with rows are
# also what every base made while rows were the default saved, so the list alone cannot tell the two apart; a save
# that names exactly them while the default is off sets this. The API never shows it.
TABLE_ROWS_ON = "tableRowsOn"
# The service event a source raises when it keeps failing, so a workflow can tell its owner.
FAILING_EVENT = "knowledge.source.failing"
FLAGGED_EVENT = "knowledge.document.flagged"
REVIEW_DUE_EVENT = "knowledge.document.review_due"
REVIEW_DUE_JOB = "review_due"
FAILING_AFTER_RUNS = 2
FAILING_AFTER = timedelta(days=1)
# How long after a failed sync a source with a schedule is tried again, by failures in a row; the last repeats.
RETRY_AFTER = (timedelta(minutes=15), timedelta(minutes=30), timedelta(hours=1))
# Seconds a sync waits, as it settles, for chunks another process is embedding; the embedding beat has the rest.
EMBED_WAIT_S = 30.0


# An item's status as the console names it: an item waiting for its file's reading is processing there.
# A file source's item when no documents-service is configured: kb-service reads no file itself.
NO_READER = ("parse", "Files are read by documents-service, which this installation does not run.")


UPLOAD_INSTEAD = "Upload a PDF with selectable text, or the original document."


# The settings are named as the source's Settings names them.
CLEANED_EMPTY = (
    "Cleaning removed all of this document's text ({count} {characters}). To index it, turn off Remove page "
    "furniture, Main content only or Lines repeated across the site in the source's settings, or put back text under "
    "Left out."
)


def _no_text(pages: int | None) -> tuple[str, str]:
    """A file with pages nobody could read text from, in plain words with what to upload instead; `pages` is None when
    the reader stopped before counting them (no text recognition on this server). A file whose pages were all looked
    at and hold no words is a drawing, which is indexed with a warning instead (`_drawing`). The class is `no_text`,
    not `parse`, so the console labels it "No readable text" and a locked or damaged file keeps "Parse"."""
    if pages is None:
        said = "Some pages of this file have no text that could be read."
    else:
        said = "1 page has" if pages == 1 else f"{pages} pages have"
        said += " no text that could be read."
    return "no_text", f"{said} {UPLOAD_INSTEAD}"


# What reads a failed file again: a plain sync leaves a file whose content did not change as it is.
READ_AGAIN_BY = "Choose Retry failed to read it again."
NOT_INDEXED = ("parse", f"The file was read, but adding it to search failed after several tries. {READ_AGAIN_BY}")
# What the item shows for each reason documents-service gives. The reader's own message can name the file or a path
# on its disk, so it is never shown.
READING_FAILED = {
    "unreadable_file": "The file is damaged or is not the kind of file it says it is, so it could not be read.",
    "locked_file": "The file is locked with a password, so it could not be read. Upload a copy without a password.",
    "too_large": "The file is larger than the reader takes. Split it or send a smaller copy.",
    "too_many_pages": "The file has more pages than the reader takes. Split it into smaller files.",
    "too_slow": "The file took too long to read. Split it into smaller files.",
    "file_unavailable": f"The file could not be fetched from storage to read it. {READ_AGAIN_BY}",
    "too_many_tries": f"Reading the file stopped after several tries. {READ_AGAIN_BY}",
    "converter_busy": f"The document converter was busy, so the file was not read. {READ_AGAIN_BY}",
}
READING_FAILED_OTHERWISE = "The file could not be read."

# How an item's warning about copies of its text starts: it is left out for one, or leaves others out. Said from the
# copies that answer now; a stored warning that starts so may name a document that is gone.
LEFT_OUT_NOTE = "Left out of search:"
LEAVES_OUT_NOTE = "Same text as "


class Shown(NamedTuple):
    """What an item's page says about copies of its text."""

    duplicate_of: str | None
    warning: str | None
    copy: CopyView | None


def _standing(found: list[TextCopy]) -> tuple[dict[str, TextCopy], dict[str, list[str]]]:
    """From the copies of some texts, as search picks among them: each item that answers in none of its bases, with a
    copy that does, and for each item that answers, the titles of the copies left out in its favour."""
    answering: dict[tuple[str, str], TextCopy] = {}
    for c in found:
        key = (c.kb_id, c.content_digest)
        if key not in answering or copy_order(c) > copy_order(answering[key]):
            answering[key] = c
    winners: dict[str, list[TextCopy]] = {}
    titles: dict[str, str] = {}
    for c in found:
        winners.setdefault(c.id, []).append(answering[c.kb_id, c.content_digest])
        titles[c.id] = c.title
    left_out = {
        item_id: max(won, key=copy_order) for item_id, won in winners.items() if all(w.id != item_id for w in won)
    }
    leaves_out: dict[str, list[str]] = {}
    for item_id in left_out:
        for winner_id in {w.id for w in winners[item_id]}:
            leaves_out.setdefault(winner_id, []).append(titles[item_id])
    return left_out, leaves_out


def _reading_failed(answer: ReadingAnswer) -> tuple[str, str]:
    """Why documents-service could not read the file, as the item shows it: fixed words per reason."""
    code = answer.error.code if answer.error is not None else None
    if code == "ocr_unavailable":
        return _no_text(None)
    return "parse", READING_FAILED.get(code or "", READING_FAILED_OTHERWISE)


def _used_by(using: dict[str, Usage] | None, kb_id: str) -> UsedBy:
    """The agents of the caller's team citing the base, how many of other teams do, and whether that is known."""
    if using is None:
        return {"agentNames": [], "agentsElsewhere": 0, "agentsKnown": False}
    u = using.get(kb_id) or Usage()
    return {"agentNames": u.names, "agentsElsewhere": u.elsewhere, "agentsKnown": True}


def item_total(counts: dict[str, int]) -> int:
    """Items in a source from its `item_counts`: the documents by status, which also carries `chunks` (their pieces,
    not items), and `retired` (already counted under their status), so both are left out of the sum."""
    return sum(n for status, n in counts.items() if status not in ("chunks", "retired"))


def _item_counts(s: SourceRow) -> ItemCounts:
    """What the source's documents are, from their items; an uploaded file not yet synced has no item and is pending.
    A source row built in memory (just created) has no documents yet."""
    counts: dict[str, int] = s.item_counts or {}
    synced = item_total(counts)
    return {
        "itemsIndexed": counts.get("indexed", 0),
        "itemsFailed": counts.get("failed", 0),
        "itemsPending": counts.get("pending", 0) + counts.get("reading", 0) + max(len(s.file_ids) - synced, 0),
    }


logger = get_logger(__name__)
# How often a request waiting for its sync reads the run.
RUN_POLL_S = 1.0

# How far behind its schedule's latest slot a source may be and still be fresh: the beat that syncs it runs each minute.
# Capped at half the schedule's period, so an hourly source whose sync died reads stale before its next slot arrives.
FRESH_GRACE = timedelta(hours=1)


def _period(schedule: Json) -> timedelta:
    kind = schedule["kind"]
    if kind == "hourly":
        return timedelta(hours=int(cast(str | int, schedule["every"])))
    return timedelta(days=7) if kind == "weekly" else timedelta(days=1)


def freshness(schedule: Json, good: datetime | None, now: datetime) -> str:
    """`no_schedule` when the source only syncs when asked. Otherwise `stale` once its latest slot is more than the
    grace past and no good sync has happened since the slot (a failed run does not count, and a source that never
    synced well is stale); `fresh` before that, since the beat has until then to run the slot."""
    slot = last_slot(schedule, now)
    if slot is None:
        return "no_schedule"
    if good is not None and good >= slot:
        return "fresh"
    grace = min(FRESH_GRACE, _period(schedule) / 2)
    return "stale" if good is None or now > slot + grace else "fresh"


# The one precedence rule the index applies: a document a sync replaces keeps only its newest version in search.
PRECEDENCE = [
    {
        "id": "newer_version",
        "label": "A newer version of a document replaces the older one in search",
        "kind": "newer",
        "winner": "Newer version",
        "loser": "Older version",
    }
]


# A refused newer version's note on an indexed item, kept after any other warning so it can be taken off alone.
SCAN_NOTE = "A newer version was not read:"
# `indexed_with` on a skipped copy once the document that held its text is retired: no settings key equals it, so the
# next rebuild or sync of its source reads the copy and gives it pieces of its own.
READ_AGAIN = "read-again"
# How the warning starts on the copy kept while others with its text are left out of search.
KEPT_NOTE = "Same text as"


def _without_scan_note(warning: str | None) -> str | None:
    if not warning or SCAN_NOTE not in warning:
        return warning
    return warning[: warning.index(SCAN_NOTE)].strip() or None


# The tries a job gets before its run fails.
TRIES = 3
# How often a request that asked for a sync reads its run while it waits.
# Listing failures that pass: the system or the service in front of it did not answer.
PASSING = frozenset({"UPSTREAM_UNREACHABLE", "UPSTREAM_ERROR", "UPSTREAM_TIMEOUT", "TIMEOUT"})


class Retry(Exception):
    """A try of a job's run failed in a way that may pass: the run is queued again. `name` is the error's class, safe
    to keep on the job; `errors` are the run's."""

    def __init__(self, name: str, message: str, errors: list[RunError]) -> None:
        super().__init__(message)
        self.name, self.message, self.errors = name, message, errors


# A run the app slowed down waits as long as the app names, this long when it names no wait and never longer than the
# cap, and carries on; after this many waits it ends partial.
SLOW_DOWN_WAIT_S = 60.0
SLOW_DOWN_MAX_S = 900.0
SLOW_DOWNS = 3
# The key on a run's job options that counts its waits.
SLOWED = "slowed"


class SlowedDown(Exception):
    """The app asked a job's run to slow down: the run is queued again after `wait_s`, its `waits`th wait, and carries
    on from its saved place with no try used. `errors` and `log` are what this part of the run met and said."""

    def __init__(self, wait_s: float, waits: int, errors: list[RunError], log: list[str]) -> None:
        super().__init__(f"slowed down, wait {waits}")
        self.wait_s, self.waits, self.errors, self.log = wait_s, waits, errors, log


def passing(e: BaseException) -> bool:
    """A refusal stays refused; a 5xx, a timeout, an unreachable service or a crash may not happen again."""
    return not isinstance(e, ApiError) or e.status >= 500


class Lease:
    """A source's sync lease held by one run: renewed every third of LEASE until released, so it outlives no stopped
    process and expires under no running one; released only by its own holder. A renewal the store cannot answer is
    tried again at the next third, two more times before the lease runs out at `until` (time.monotonic)."""

    def __init__(self, store: KnowledgeStore, tenant: str, source_id: str, owner: str, *, until: float) -> None:
        self.store, self.tenant, self.source_id, self.owner, self.until = store, tenant, source_id, owner, until
        self.lost = False
        self._task = asyncio.create_task(self._keep())

    async def _renew(self) -> bool:
        asked = time.monotonic()
        held = await self.store.renew(self.tenant, self.source_id, owner=self.owner, seconds=LEASE.total_seconds())
        if held:
            self.until = asked + LEASE.total_seconds()
        else:
            self.lost = True
            logger.warning("kb_lease_lost", source=self.source_id)
        return held

    async def _keep(self) -> None:
        while not self.lost:
            await asyncio.sleep(LEASE.total_seconds() / 3)
            try:
                await self._renew()
            except LeaseLost:
                self.lost = True
            except Exception as e:
                logger.warning("kb_lease_renew_failed", source=self.source_id, error=type(e).__name__)

    async def holds(self) -> bool:
        """Whether this run still holds the lease, asked of the store, not only of the last renewal. When the store
        cannot answer, the last renewal counts until it runs out; after that another run may hold the source."""
        if self.lost:
            return False
        try:
            return await self._renew()
        except LeaseLost:
            raise
        except Exception as e:
            logger.warning("kb_lease_renew_failed", source=self.source_id, error=type(e).__name__)
            self.lost = time.monotonic() >= self.until
            return not self.lost

    async def gone(self) -> bool:
        """Asked between two items: whether the run must stop. The store is asked only once the lease has run out."""
        return self.lost or (time.monotonic() >= self.until and not await self.holds())

    async def _stop(self) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task

    async def release(self) -> None:
        await self._stop()
        # A job that lost its row writes nothing, its source's lease included: the worker that took it holds that.
        with contextlib.suppress(LeaseLost):
            await self.store.release(self.tenant, self.source_id, owner=self.owner)

    async def finish(self, run_id: str, values: RunChanges) -> None:
        """Writes the run's end and frees the source in one transaction: whoever sees it finished may sync at once."""
        await self._stop()
        await self.store.update_run(self.tenant, run_id, values, release=(self.source_id, self.owner))


def order_by_band(scored: list[tuple[Any, float]], *, tie: float = 0.5) -> list[tuple[Any, float]]:
    """Pieces in the order of their rerank scores. Every piece less than `tie` (settings.kb_rerank_tie) below the best
    score is one fit and is ordered by its fused score, then its id, so the model's decimals cannot change which piece
    comes first; the pieces below the band follow by score. A band measured from the best score has no edge that two
    nearly equal scores fall either side of, which whole-number buckets do."""
    if not scored:
        return []
    top = max(s for _, s in scored)
    return sorted(
        scored,
        key=lambda ps: (
            (0, 0.0, not getattr(ps[0], "boosted", False), -ps[0].score, ps[0].chunk_id)
            if top - ps[1] < tie
            else (1, -ps[1], False, -ps[0].score, ps[0].chunk_id)
        ),
    )


class KnowledgeService:
    def __init__(
        self,
        store: KnowledgeStore,
        files: FileIntake,
        retriever: Retriever,
        agents: AgentDirectory,
        tools: ToolReader | None = None,
        *,
        readings: Readings | None = None,
        ocr: str = "auto",
        embedder: Embedder | None = None,
        vectors: PgVectorStore | None = None,
        ai_clients: AiClients | None = None,
        query_model: QueryModel | None = None,
        query_alias: str = "default",
        search_wait_s: float | None = None,
        answer_wait_s: float | None = None,
        rerank_wait_s: float | None = None,
        rerank_tie: float | None = None,
        scores_kept_days: int | None = None,
        card_limits: CardLimits | None = None,
        table_rows: bool | None = None,
        people: PeopleDirectory | None = None,
    ) -> None:
        """`tools` reads "tool" sources through tools-service's gateway; without it none can be made. `readings` gives
        each file's reading from documents-service, read with OCR mode `ocr` (settings.kb_ocr); without it a file
        source's items fail with the reason. `table_rows` is whether a source's default steps split a lookup table
        into rows (settings.kb_table_rows_default). `people` names the owners a page shows; without it the stored owner
        is shown."""
        self.store = store
        self.files = files
        self.retriever = retriever
        self.agents = agents
        self.people = people
        self.readings = readings
        self.ocr = ocr
        self.table_rows = Settings().kb_table_rows_default if table_rows is None else table_rows
        self.tools = tools
        # The environment's embedding model and the vector store: units a sync settled are embedded at once.
        self.embedder = embedder
        self.vectors = vectors
        # Each run's model client for the sources' approved AI steps (ai.py); None in a stack with no models-service.
        self.ai_clients = ai_clients
        # Rerank and rewrite through models-service (query_steps.py); None in a stack with no models-service, where a
        # base asking for either is searched without it and the answer says why. `query_alias` is the environment's
        # chat-model alias for both, used by a base that names none.
        self.query_model = query_model
        self.query_alias = query_alias
        # The time a search's model steps (rewrite, the question's embedding) share, in sequence: a step
        # past it is skipped and says so, so a slow model never holds a caller past its own wait for this service.
        self.search_wait_s = Settings().kb_search_wait_s if search_wait_s is None else search_wait_s
        self.answer_wait_s = Settings().kb_answer_wait_s if answer_wait_s is None else answer_wait_s
        self.rerank_wait_s = Settings().kb_rerank_wait_s if rerank_wait_s is None else rerank_wait_s
        self.rerank_tie = Settings().kb_rerank_tie if rerank_tie is None else rerank_tie
        self.scores_kept = timedelta(
            days=Settings().kb_scores_kept_days if scores_kept_days is None else scores_kept_days
        )
        self.card_limits = card_limits or Settings().kb_card
        # The queue runs are asked on, and this process's worker while the app's lifespan runs one.
        self.jobs = jobs_for(store.engine, "kb:ask")
        self.worker: JobRunner | None = None
        # The runner of the reading jobs, apart from the syncs' so neither waits for the other's slots.
        self.readers: JobRunner | None = None
        self._queued_job = asyncio.Event()
        self.sync_wait_s = Settings().kb_sync_wait_s
        self.sync_run_bytes = Settings().kb_sync_run_mb * 1024 * 1024

    # ── Serialising ──────────────────────────────────────────────────────

    def settings_of(self, s: SourceRow) -> SourceSettings:
        """The source's saved settings over its kind's defaults; the environment's OCR mode is the default's. A plugin
        source whose items are a website's pages starts with a website's defaults."""
        return stored(kind_of(s), s.settings, ocr=self.ocr, table_rows=self.table_rows)

    def schedule_of(self, s: SourceRow) -> Json:
        """When the source syncs on its own: its saved schedule, else its plugin's for its kind of source, else a
        website's daily check, else manual."""
        saved = self.settings_of(s).schedule
        if saved is not None:
            return saved
        cfg: Json = dict(s.config or {})
        if kind_of(s) == "web":
            return WEB_SCHEDULE
        return json_object(cfg.get("schedule")) or {"kind": "manual"}

    def next_sync(self, s: SourceRow, now: datetime) -> datetime | None:
        """When the source syncs next on its own, `now` when it is due, None on a manual schedule: its schedule's next
        time, or sooner after a failed sync (RETRY_AFTER). A run a person cancelled, and an account that must be
        signed in again, wait for the schedule."""
        when = next_run(self.schedule_of(s), s.last_sync_at, now)
        failed = s.last_run_status == "failed" and source_state(s) != "needs_reconnect"
        if when is None or s.last_sync_at is None or not failed:
            return when
        again = s.last_sync_at + RETRY_AFTER[min(max(s.failures_in_row, 1), len(RETRY_AFTER)) - 1]
        return min(when, max(again, now))

    def freshness_of(self, s: SourceRow, now: datetime | None = None) -> str:
        """`fresh`, `stale` or `no_schedule` for the source (see `freshness`). The clock is the database's, read with
        the source row, since the sync times it is compared with were written by that clock."""
        return freshness(self.schedule_of(s), s.last_good_sync_at, s.db_now or now or datetime.now(UTC))

    def review_state(self, s: SourceRow | None) -> ReviewState:
        """The Changes queue's freshness and review-by for a source's changes, from the same rule as its documents:
        review-by is the next scheduled sync, or the slot it missed when stale; blank with no schedule."""
        if s is None:
            return {"freshness": "no_schedule", "reviewBy": ""}
        now = s.db_now or datetime.now(UTC)
        state = self.freshness_of(s, now)
        schedule = self.schedule_of(s)
        when = last_slot(schedule, now) if state == "stale" else next_run(schedule, s.last_good_sync_at, now)
        return {"freshness": state, "reviewBy": _iso(when) or ""}

    def key_of(self, s: SourceRow) -> str:
        """The digest an item built now under the source's settings records (`indexed_with`)."""
        return index_key(self.settings_of(s), repeats_of(s))

    def _source(self, s: SourceRow, used_by: list[str], feeding: list[tuple[BaseRow, Sync]]) -> SourceView:
        force = strictest([rule for _, rule in feeding])
        tool = s.type == "tool"
        cfg: Json = dict(s.config or {})
        applied = wire(self.settings_of(s))
        return {
            "id": s.id,
            "type": s.type,
            "name": s.name,
            # The kind its defaults and its label come from: file, web (a plugin source of one site's pages) or tool.
            "kind": kind_of(s),
            "kindLabel": kind_label(s),
            "feed": feed_of(s.type),
            "scopeSummary": scope_summary(s),
            "config": (
                {
                    k: cfg.get(k)
                    for k in (
                        "plugin",
                        "source",
                        "title",
                        "listTool",
                        "getTool",
                        "connectionId",
                        "paused",
                        "site",
                        "values",
                    )
                }
                if tool
                else {"fileIds": s.file_ids}
            ),
            # Every stage's settings as a sync applies them.
            "parsing": applied["parsing"],
            "cleaning": applied["cleaning"],
            "ingest": applied["ingest"],
            "rules": applied["rules"],
            "metadataMapping": applied["metadataMapping"],
            "aiCeiling": applied["aiCeiling"],
            "trust": applied["trust"],
            "aiStepsWaiting": ai_steps_waiting(self.settings_of(s).ingest),
            # Hosts of the source's own site an admin has yet to approve; nothing is fetched until they are.
            "waitingHosts": list(json_list(cfg.get("waitingHosts"))) if tool else [],
            "tags": s.tags,
            "titleFrom": "heading",
            "permissions": {"mode": "workspace"},
            "access": s.access,
            "schedule": self.schedule_of(s),
            **(
                SourceParts(nextSyncAt=_iso(n))
                if s.status == "active" and (n := self.next_sync(s, datetime.now(UTC)))
                else SourceParts()
            ),
            "health": health_of(s).model_dump(by_alias=True, exclude_unset=True),
            # What its syncs apply, from the bases it feeds.
            "deletedAtSource": force["removedAtSource"],
            "staleAfterDays": int(force["staleAfterDays"]),
            "notifyOnFailure": force["notifyOnFailure"],
            "sensitivity": s.sensitivity,
            "collection": s.collection,
            "owner": s.owner,
            "status": s.status,
            **_item_counts(s),
            **(SourceParts(lastSyncAt=_iso(s.last_sync_at)) if s.last_sync_at else SourceParts()),
            **(SourceParts(lastRunStatus=s.last_run_status) if s.last_run_status else SourceParts()),
            "usedByKbIds": used_by,
            "createdAt": _iso(s.created_at),
        }

    async def _counts(self, tenant: str) -> dict[str, SourceCounts]:
        """Each source's documents by status and its indexed chunks, from its items, and when it last synced."""
        rows = await self.store.sources(tenant)
        return {str(x.id): self._count_of(x) for x in rows}

    def _count_of(self, s: SourceRow) -> SourceCounts:
        """What a base's reply reads of the source (`_base`), from its `item_counts`; a status it holds none of is 0."""
        n = s.item_counts
        return {
            "indexed": n.get("indexed", 0),
            "failed": n.get("failed", 0),
            # What the Documents list shows: a retired one is under its own view there.
            "documents": item_total(n) - n.get("retired", 0),
            "chunks": n.get("chunks", 0),
            "synced": s.last_sync_at,
            "freshness": self.freshness_of(s),
            # A source someone paused cannot sync until it is resumed, so its last failure is not the base's problem.
            "state": "paused" if s.status == "paused" else source_state(s),
        }

    async def _jobs(self, tenant: str, source_ids: list[str]) -> list[IndexJob]:
        """A knowledge base's recent index jobs: the newest runs of the sources it reads, as the Overview lists them."""
        runs = await self.store.runs(tenant, source_ids=source_ids, limit=10)
        return [
            IndexJob(
                id=r.id,
                started_at=r.started_at.astimezone(UTC).isoformat(),
                duration_sec=r.duration_sec,
                processed=r.counts.get("upserted", 0),
                failed=r.counts.get("failed", 0),
                status=r.status,
                trigger=r.trigger,
            )
            for r in runs
        ]

    def _base(
        self,
        b: BaseRow,
        source_ids: list[str],
        counts: dict[str, SourceCounts],
        jobs: list[IndexJob] | None = None,
        named: Mapping[str, str] | None = None,
    ) -> BaseView:
        mine = [counts.get(sid, SourceCounts()) for sid in source_ids]
        # When the base was last read: its newest source sync, the same time each source row shows. Content changing
        # (lastRefreshedAt) is a separate fact, and a sync that changes nothing does not move it.
        synced = max((t for c in mine if (t := c.get("synced"))), default=None)
        # Every document the documents table lists, failed ones included, so a badge never reads 0 over a failure.
        documents = sum(c.get("documents", 0) for c in mine)
        failures = sum(c.get("failed", 0) for c in mine)
        states = [c.get("state") for c in mine]
        failing, signed_out = states.count("failing"), states.count("needs_reconnect")
        health = base_health(failures + failing + signed_out, b.last_refreshed_at is not None)
        reasons = ["Never indexed"] if health == "never" else []
        if failures:
            reasons.append(f"{failures} document{'s' if failures != 1 else ''} failed to index")
        if failing:
            reasons.append(f"{failing} source{'s' if failing != 1 else ''} failed to sync")
        if signed_out == 1:
            reasons.append("1 source needs its connection signed in again")
        elif signed_out:
            reasons.append(f"{signed_out} sources need their connections signed in again")
        settings = settings_of(b, table_rows=self.table_rows)
        return {
            "id": b.id,
            "name": b.name,
            "slug": b.slug,
            "templateId": b.template_id,
            "protection": b.protection,
            "description": b.description,
            "color": b.color,
            "owner": b.owner,
            "ownerName": (named or {}).get(b.owner, b.owner),
            "sources": [
                {"sourceId": s, "itemsContributed": counts.get(s, {}).get("indexed", 0), "rules": []}
                for s in source_ids
            ],
            "collections": b.collections,
            "precedence": PRECEDENCE,
            "metadataProfile": {"required": []},
            # The sections in the order `sections_of` builds them, access last, with the reply's own keys.
            "retrieval": settings["retrieval"],
            "answer": settings["answer"],
            "sync": settings["sync"],
            "sourceDefaults": settings["sourceDefaults"],
            "access": {
                # Every base is searchable by its whole team; no narrower list is kept.
                "members": {"mode": "all", "principals": []},
                "anyApiKey": False,
                "mcp": settings["access"]["mcp"],
                "publicLink": {
                    "enabled": False,
                    "slug": b.slug.replace("_", "-"),
                    "answerStyle": "chat",
                    "rateLimit": 300,
                    "showSourceLinks": True,
                },
                "documentPermissions": "workspace",
            },
            "automation": "suggest" if settings["sync"]["changes"] == "review" else "act",
            # Queries are not logged yet, so their counts are 0 and the console does not show them.
            "stats": {
                "documents": documents,
                "chunks": sum(c.get("chunks", 0) for c in mine),
                "failures": failures,
                "stale": sum(c.get("indexed", 0) for c in mine if c.get("freshness") == "stale"),
                "queries7d": 0,
                "queriesChange7d": 0,
                "noAnswerRate": 0,
                "medianLatencyMs": 0,
            },
            "health": health,
            "healthReasons": reasons,
            **(BaseParts(lastRefreshedAt=_iso(b.last_refreshed_at)) if b.last_refreshed_at else BaseParts()),
            **(BaseParts(lastSyncAt=_iso(synced)) if synced else BaseParts()),
            "jobs": [j.model_dump(by_alias=True) for j in jobs or []],
            "createdAt": _iso(b.created_at),
        }

    async def _joined(self, tenant: str) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
        """Source ids per knowledge base, and knowledge base ids per source."""
        by_kb: dict[str, list[str]] = {}
        by_source: dict[str, list[str]] = {}
        for kb_id, source_id in sorted(await self.store.links(tenant)):
            by_kb.setdefault(kb_id, []).append(source_id)
            by_source.setdefault(source_id, []).append(kb_id)
        return by_kb, by_source

    # ── Knowledge bases ──────────────────────────────────────────────────

    async def base_options(
        self, who: Who, *, search: str, cursor: str | None, limit: int, ids: list[str] | None
    ) -> OptionsJSON[dict[str, str | None]]:
        """The agent page's knowledge picker: each base as an option storing its id, labelled by name, with its
        owner as the hint. `ids` resolves stored values to labels; one not found is left out."""
        offset, window = options_window(None if ids else cursor, limit)
        rows = await self.store.base_options(
            who.tenant_id, who.team_id, search=search, offset=offset, limit=window, ids=ids
        )
        options = [{"id": r.id, "label": r.name, "hint": r.owner or None, "disabled": None} for r in rows]
        return options_page(options, offset, limit)

    async def _owner_names(self, who: Who, owners: Iterable[str]) -> dict[str, str]:
        """What each stored owner is called on a page, asked of platform-service with no transaction open: the
        person's name; "Former member" for an email or user id the workspace no longer knows. Absent from the result
        (so shown as stored): text that names no person, and every owner while the directory cannot answer, so a
        restart of platform-service does not call everyone gone."""
        keys = {o for o in owners if is_person_key(o)}
        if self.people is None or not keys:
            return {}
        known = await self.people.names(who.tenant_id, keys)
        if known is None:
            return {}
        return {k: known.get(k.lower() if "@" in k else k) or FORMER_MEMBER for k in keys}

    async def list_bases(self, who: Who, q: ListParams) -> ListPage:
        """A page of the team's bases, paged and counted in SQL with no other service asked; then, with no
        transaction open, agents-service's "used by" and platform-service's owner names for the page's bases."""
        found = await self.store.base_page(who.tenant_id, q)
        if not found.bases:
            return found.page
        using = await self.agents.usage(who.tenant_id, who.team_id, [b.id for b in found.bases])
        named = await self._owner_names(who, (b.owner for b in found.bases))
        counts = {s.id: self._count_of(s) for s in found.sources}
        names = {s.id: s.name for s in found.sources}
        found.page["data"] = [
            {
                **self._base(b, found.links.get(b.id, []), counts, named=named),
                "sourceNames": [names[s] for s in found.links.get(b.id, []) if s in names],
                **_used_by(using, b.id),
            }
            for b in found.bases
        ]
        return found.page

    async def get_base(self, who: Who, kb_id: str) -> BaseDetailView:
        """The base with its sources, counts, jobs and coverage read in one transaction; then, with none open,
        agents-service's "used by"."""
        async with isolation.request_transaction():
            b = await self.store.base(who.tenant_id, kb_id)
            if b is None:
                raise NotFound("No knowledge base with that id.")
            by_kb, by_source = await self._joined(who.tenant_id)
            attached = await self.store.sources(who.tenant_id, by_kb.get(kb_id, []))
            running = await self.store.running_sources(who.tenant_id)
            counts = {s.id: self._count_of(s) for s in attached}
            jobs = await self._jobs(who.tenant_id, by_kb.get(kb_id, []))
            cov = await self.embedding_coverage(who, kb_id)
            feeding = await self._feeding(who.tenant_id, by_kb)
        using = await self.agents.usage(who.tenant_id, who.team_id, [kb_id])
        named = await self._owner_names(who, [b.owner])
        return {
            **self._base(b, by_kb.get(kb_id, []), counts, jobs, named),
            "sourceNames": [s.name for s in attached],
            **_used_by(using, kb_id),
            "attached": [
                {
                    "sourceId": s.id,
                    "itemsContributed": s.item_counts.get("indexed", 0),
                    "rules": [],
                    "source": self._source(s, by_source.get(s.id, []), feeding.get(s.id, [])),
                    # A sync or rebuild holds it now, so the base's Sources tab polls while it runs.
                    "running": s.id in running,
                }
                for s in attached
            ],
            "syncedSources": sum(feed_of(s.type) == "synced" for s in attached),
            # The details its sources map onto their passages, each once: what a condition on document details may
            # name. Read from the sources' settings, so nothing stored is counted.
            "metadataKeys": sorted({m.key for s in attached for m in self.settings_of(s).metadata_mapping}),
            "suggestedQuestions": [],
            "heldCount": 0,
            **(DetailParts(embedding=cov) if cov else DetailParts()),
            **self._rights(who, b.team_id, b.name, b.protection),
        }

    async def create_base(self, who: Who, i: BaseInput) -> BaseView:
        who.require_builder(who.team_id, "a knowledge base", "create")
        if who.team_id is None:
            raise ValidationFailed("A knowledge base is made in one team; this call names none.", code="team_required")
        name = str(i.get("name") or "").strip()
        if not name:
            raise ValidationFailed("Give the knowledge base a name.")
        owner = str(i.get("owner") or "").strip()
        if not owner:
            raise ValidationFailed(
                "Name the knowledge base's owner: the person who answers for what it serves.",
                code="collection_without_owner",
            )
        existing = await self.store.taken(who.tenant_id, name=name, kb_id=i.get("id") or None)
        if any(b.name.lower() == name.lower() for b in existing):
            raise Conflict("A knowledge base with this name already exists.", code="name_taken")
        if (kb_id := i.get("id")) and any(b.id == kb_id for b in existing):
            raise Conflict(f"A knowledge base with id {kb_id} already exists.", code="id_taken")
        if kb_id and await self.store.was_retired(who.tenant_id, kb_id):
            raise Conflict(
                f"The id {kb_id} belonged to a deleted knowledge base and is not used again. "
                "Make the base under a new id.",
                code="id_retired",
            )
        who.require_provisioner_for(i)
        source_ids = list(dict.fromkeys(i.get("sourceIds") or []))
        await self._known_sources(who, source_ids)
        preset = PRESETS.get(str(i.get("preset") or "balanced"), PRESETS["balanced"])
        slug = _slug(name)
        defaults = narrow.an_object(sections_of(slug, {}, None, table_rows=self.table_rows), "settings")
        start = SECTIONS_READ({k: {**narrow.an_object(v, k), **preset.get(k, {})} for k, v in defaults.items()})
        chosen = settled(start, {k: i.get(k) for k in SECTIONS})
        kept: dict[str, JsonValue] = {k: v for k, v in narrow.an_object(chosen, "settings").items() if k != "retrieval"}
        if rows_turned_off(None, i.get("sourceDefaults"), table_rows=self.table_rows):
            kept[TABLE_ROWS_OFF] = True
        if rows_turned_on(None, i.get("sourceDefaults"), table_rows=self.table_rows):
            kept[TABLE_ROWS_ON] = True
        row: NewBase = {
            "tenant_id": who.tenant_id,
            "id": i.get("id") or new_id("kb"),
            "team_id": who.team_id,
            "name": name,
            "slug": slug,
            "description": str(i.get("description") or ""),
            "color": str(i.get("color") or "blue"),
            "owner": owner,
            "collections": list(i.get("collections") or []),
            "retrieval": narrow.an_object(chosen["retrieval"], "retrieval"),
            "settings": kept,
            "created_by": who.email,
            "created_at": datetime.now(UTC),
            "last_refreshed_at": None,
            "template_id": i.get("templateId"),
            "protection": i.get("protection"),
        }
        await self.store.create_base(row, source_ids)
        # Read back: linking an indexed source marks the new base refreshed.
        made = await self.store.base(who.tenant_id, row["id"])
        assert made is not None
        return self._base(
            made, source_ids, await self._counts(who.tenant_id), named=await self._owner_names(who, [made.owner])
        )

    @staticmethod
    def _may_change(
        who: Who, team_id: str | None, what: str, step: str = "edit", protection: str | None = None
    ) -> None:
        """Who changes knowledge (bases, sources, items, links): any builder or admin of the team that owns it.
        Knowledge is shared by the team; `owner` names who answers for the content, not
        who may change it. Viewers and reviewers get 403; the decision is `can()`'s. A system record is
        changed by the provisioning service only."""
        who.require_builder(team_id, what, step, protection=protection)

    def _rights(self, who: Who, team_id: str | None, what: str, protection: str | None) -> Rights:
        """`canEdit`, `canDelete` and `canPublish` for a detail response, from the check the write routes run,
        so the console never disagrees with them. Knowledge is changed in place, never published."""

        def may(step: str) -> bool:
            try:
                self._may_change(who, team_id, what, step, protection=protection)
            except Forbidden:
                return False
            return True

        return {"canPublish": False, "canEdit": may("edit"), "canDelete": may("delete")}

    async def _changeable(self, who: Who, kb_id: str, step: str = "edit") -> BaseRow:
        """The knowledge base, when the caller may change it (`_may_change`)."""
        b = await self.store.base(who.tenant_id, kb_id)
        # A person who may not read the base gets the made-up id's answer, so a refusal never names it.
        if b is None or not who.reads(b.team_id):
            raise NotFound("No knowledge base with that id.")
        self._may_change(who, b.team_id, b.name, step, protection=b.protection)
        return b

    async def update_base(self, who: Who, kb_id: str, patch: dict[str, Any]) -> BaseView:
        b = await self._changeable(who, kb_id)
        who.require_provisioner_for(patch)
        values: BaseChanges = {}
        if patch.get("templateId"):
            values["template_id"] = patch["templateId"]
        if patch.get("protection"):
            values["protection"] = patch["protection"]
        if patch.get("name") is not None:
            name = str(patch["name"]).strip()
            if not name:
                raise ValidationFailed("Give the knowledge base a name.")
            taken = any(x.id != kb_id for x in await self.store.taken(who.tenant_id, name=name))
            if taken:
                raise Conflict("A knowledge base with this name already exists.", code="name_taken")
            values["name"] = name
            values["slug"] = _slug(name)
        if patch.get("owner") is not None:
            if not str(patch["owner"]).strip():
                raise ValidationFailed("A knowledge base always has an owner.", code="collection_without_owner")
            values["owner"] = str(patch["owner"]).strip()
        if patch.get("description") is not None:
            values["description"] = patch["description"]
        if patch.get("color") is not None:
            values["color"] = patch["color"]
        if patch.get("collections") is not None:
            values["collections"] = patch["collections"]
        # The route dumps the patch by field name, so the source defaults arrive as source_defaults.
        sections = {k: patch.get(k, patch.get(re.sub(r"([A-Z])", r"_\1", k).lower())) for k in SECTIONS}
        if any(v is not None for v in sections.values()):
            current = settings_of(b, table_rows=self.table_rows)
            after = settled(current, sections)
            if after["retrieval"] != dict(b.retrieval):
                values["retrieval"] = narrow.an_object(after["retrieval"], "retrieval")
            rest = {k: v for k, v in narrow.an_object(after, "settings").items() if k != "retrieval"}
            if rows_turned_off(b.settings, sections["sourceDefaults"], table_rows=self.table_rows):
                rest[TABLE_ROWS_OFF] = True
            if rows_turned_on(b.settings, sections["sourceDefaults"], table_rows=self.table_rows):
                rest[TABLE_ROWS_ON] = True
            if rest != dict(b.settings or {}):
                values["settings"] = rest
        if values:
            entry = audit_entry(who, "knowledge.base.settings", "knowledge_base", kb_id, b.name, b.model_dump(), values)
            await self.store.update_base(who.tenant_id, kb_id, values, audit=entry)
        by_kb, _ = await self._joined(who.tenant_id)
        after = b.model_copy(update=values)
        return self._base(
            after,
            by_kb.get(kb_id, []),
            await self._counts(who.tenant_id),
            named=await self._owner_names(who, [after.owner]),
        )

    async def attach(self, who: Who, kb_id: str, source_ids: list[str]) -> BaseView:
        b = await self._changeable(who, kb_id)
        await self._known_sources(who, source_ids)
        await self.store.attach(who.tenant_id, kb_id, source_ids)
        b = await self.store.base(who.tenant_id, kb_id) or b
        by_kb, _ = await self._joined(who.tenant_id)
        return self._base(
            b, by_kb.get(kb_id, []), await self._counts(who.tenant_id), named=await self._owner_names(who, [b.owner])
        )

    async def remove_base(self, who: Who, kb_id: str) -> None:
        """Deletes the base with the sources it made for itself (Add documents' and the written pages'), which hold
        their files in Files until removed. One another base also reads stays. They go first: a source that is
        syncing answers 409 and the base stays, so a retry finishes the job."""
        b = await self._changeable(who, kb_id, "delete")
        for source_id in await self._own_sources(who.tenant_id, b):
            await self.remove_source(who, source_id)
        if not await self.store.remove_base(who.tenant_id, kb_id, by=who.email):
            raise NotFound("No knowledge base with that id.")

    async def _own_sources(self, tenant: str, b: BaseRow) -> list[str]:
        """The documents source and the pages source the base made (`add_documents`, `add_page`), by the ids it
        records, that no other base, in any team, reads."""
        by_kb, _ = await self._joined(tenant)
        attached = await self.store.sources(tenant, by_kb.get(b.id, []))
        own = [s.id for s in attached if s.id in (b.documents_source_id, b.pages_source_id)]
        # Read across every team: `_joined` shows only the caller's team's links.
        read = await self.store.other_readers(tenant, own, b.id)
        return [s for s in own if not read.get(s)]

    async def _base_split(self, tenant: str, kb_id: str) -> Json:
        """The splitting values a base's source defaults set apart from the defaults: what a new source copies."""
        b = await self.store.base(tenant, kb_id)
        if b is None:
            return {}
        default = narrow.an_object(
            sections_of(b.slug, {}, None, table_rows=self.table_rows)["sourceDefaults"], "sourceDefaults"
        )
        split = narrow.an_object(settings_of(b, table_rows=self.table_rows)["sourceDefaults"], "sourceDefaults")
        return {k: v for k, v in split.items() if default.get(k) != v}

    async def _feeding(
        self, tenant: str, by_kb: dict[str, list[str]] | None = None
    ) -> dict[str, list[tuple[BaseRow, Sync]]]:
        """Each source's bases, each with its own sync rules. `by_kb` is `_joined`'s, from a caller that has read it."""
        if by_kb is None:
            by_kb, _ = await self._joined(tenant)
        found: dict[str, list[tuple[BaseRow, Sync]]] = {}
        for b in await self.store.bases(tenant):
            for source_id in by_kb.get(b.id, []):
                found.setdefault(source_id, []).append((b, settings_of(b)["sync"]))
        return found

    async def _shown(self, who: Who, s: SourceRow) -> SourceView:
        """One source as a write answers with it."""
        by_kb, by_source = await self._joined(who.tenant_id)
        feeding = (await self._feeding(who.tenant_id, by_kb)).get(s.id, [])
        return self._source(s, by_source.get(s.id, []), feeding)

    async def sync_rules(self, tenant: str, source_id: str) -> Sync:
        """How syncs of a source treat what they find, from the bases it feeds (`strictest`)."""
        return strictest([rule for _, rule in (await self._feeding(tenant)).get(source_id, [])])

    async def _known_sources(self, who: Who, source_ids: list[str]) -> None:
        found = {s.id for s in await self.store.sources(who.tenant_id, source_ids)}
        if missing := [s for s in source_ids if s not in found]:
            raise NotFound(f"No source with id {missing[0]}.")

    # ── Sources ──────────────────────────────────────────────────────────

    async def list_sources(self, who: Who, q: ListParams, *, not_in_kb: str | None = None) -> ListPage:
        if not_in_kb is not None:
            b = await self.store.base(who.tenant_id, not_in_kb)
            # A person who may not read the base gets the made-up id's answer, so a refusal never names it.
            if b is None or not who.reads(b.team_id):
                raise NotFound("No knowledge base with that id.")
        found = await self.store.source_page(who.tenant_id, q, not_in_kb=not_in_kb)
        rules = {b.id: settings_of(b)["sync"] for feeds in found.feeds.values() for b in feeds}
        found.page["data"] = [
            {
                **self._source(s, [b.id for b in feeds], feeding),
                "syncRules": rules_in_force(who, feeding),
                "usedBy": [{"id": b.id, "name": b.name} for b in feeds],
                "running": s.id in found.running,
            }
            for s in found.sources
            for feeds in [found.feeds.get(s.id, [])]
            for feeding in [[(b, rules[b.id]) for b in feeds]]
        ]
        return found.page

    async def plugin_sources(self, who: Who, plugin: str) -> list[PluginSourceView]:
        """The sources the caller's team made from one plugin's knowledge sources, each with the bases it feeds. Read
        by the team the call names, a service's included, so an app's resource list shows only that team's."""
        if not who.team_id:
            raise ValidationFailed(
                "Plugin sources are listed for one team; this call names none.", code="team_required"
            )
        _, by_source = await self._joined(who.tenant_id)
        return [
            {
                "id": s.id,
                "name": s.name,
                "source": str(cfg.get("source") or ""),
                "kbIds": by_source.get(s.id, []),
            }
            for s in await self.store.sources(who.tenant_id)
            if s.type == "tool" and s.team_id == who.team_id and (cfg := dict(s.config or {})).get("plugin") == plugin
        ]

    async def get_source(self, who: Who, source_id: str) -> SourceDetailView:
        by_kb, by_source = await self._joined(who.tenant_id)
        readers = [b for b in await self.store.bases(who.tenant_id) if b.id in by_source.get(source_id, [])]
        # This source and every source its readers read, in one read: a reader's health counts the problems of all
        # its sources, so a count from this source alone would call a base degraded by another source healthy.
        found = await self.store.sources(
            who.tenant_id, sorted({source_id, *(sid for b in readers for sid in by_kb.get(b.id, []))})
        )
        s = next((x for x in found if x.id == source_id), None)
        if s is None:
            raise NotFound("No source with that id.")
        counts = {str(x.id): self._count_of(x) for x in found}
        recent = [_run(r) for r in (await self.store.runs(who.tenant_id, source_id=source_id))[:5]]
        items = await self.store.items(who.tenant_id, source_ids=[source_id])
        feeding = (await self._feeding(who.tenant_id, by_kb)).get(source_id, [])
        copies = await self._copies(who, items, source_id=source_id)
        return {
            **self._source(s, by_source.get(source_id, []), feeding),
            "syncRules": rules_in_force(who, feeding),
            "readers": [
                {
                    "id": b.id,
                    "name": b.name,
                    "slug": b.slug,
                    "color": b.color,
                    # Judged as the base's own page judges it, from the counts of every source it reads.
                    "health": self._base(b, by_kb.get(b.id, []), counts)["health"],
                }
                for b in readers
            ],
            "recentRuns": recent,
            "running": next((r for r in recent if r["status"] in WAITING), None),
            "rebuild": next((r for r in recent if r["status"] in WAITING and r["trigger"] == "settings"), None),
            **self._rights(who, s.team_id, s.name, None),
            # The Last sync tile's "Took ..." hint; absent until a first run.
            **cast(LastRun, {"lastRunDurationSec": recent[0]["durationSec"]} if recent else {}),
            "errorGroups": [],
            "itemCount": item_total(s.item_counts),
            "reindexNeeded": any(self.built_under_other_settings(s, i) for i in items),
            "requiredMetadata": [],
            "governance": {
                "excluded": 0,
                "held": 0,
                "duplicates": sum(1 for i in items if copies[i.id].duplicate_of or i.status == "skipped"),
                "superseded": 0,
            },
        }

    async def create_source(self, who: Who, i: SourceInput) -> CreatedSourceView:
        who.require_builder(who.team_id, "a source", "create")
        kind = str(i.get("type") or "")
        if kind not in SOURCE_TYPES_IN_PHASE:
            raise ValidationFailed(
                f"{kind or 'That'} sources are not built yet; upload files instead.", code="type_unsupported_in_phase"
            )
        name = str(i.get("name") or "").strip()
        if not name:
            raise ValidationFailed("Give the source a name.")
        sensitivity = str(i.get("sensitivity") or "internal")
        if sensitivity not in SENSITIVITIES:
            raise ValidationFailed(f"Sensitivity is one of {', '.join(SENSITIVITIES)}.")
        access = i.get("access")
        if access is not None and access != SOURCE_ACCESS:
            raise ValidationFailed(
                "Only team access is available: everyone on the team that uses the base reads its documents.",
                code="access_unavailable",
            )
        kb_ids = list(dict.fromkeys(i.get("kbIds") or []))
        # Linking a source changes what each base cites, so it takes the right to change every base named.
        for kb_id in kb_ids:
            await self._changeable(who, kb_id)
        if who.team_id is None:
            raise ValidationFailed("A source is made in one team; this call names none.", code="team_required")
        now = datetime.now(UTC)
        row = SourceRow(
            id=new_id("src"),
            team_id=who.team_id,
            type=kind,
            name=name,
            collection=str(i.get("collection") or ""),
            owner=str(i.get("owner") or who.email),
            sensitivity=sensitivity,
            access=SOURCE_ACCESS,
            status="draft" if i.get("status") == "draft" else "active",
            tags=list(i.get("tags") or []),
            file_ids=[],
            file_names=None,
            created_by=who.email,
            created_at=now,
            last_sync_at=None,
            last_run_status=None,
            # Read through a connection's tools: what tools-service declares for the team, checked now. A source made
            # while table rows are the default is marked as moved: the old steps on it are a person's choice.
            config=await self._made_config(who, i, kind),
            lease_until=None,
            lease_owner=None,
            settings=None,
            last_good_sync_at=None,
            failing_since=None,
            failures_in_row=0,
            db_now=now,
            item_counts={},
        )
        given = {k: v for k in SETTINGS_KEYS if (v := i.get(k)) is not None}
        # A new source is cleaned as Add source offers for its kind, so a page someone uploads or pushes loses its menus
        # and footer whichever way the source is made; what the create sends wins. A source saved with no settings
        # keeps reading `defaults`, so its cleaning does not change under it.
        start = offered(kind_of(row), ocr=self.ocr, table_rows=self.table_rows)
        given["cleaning"] = {**json_object(wire(start)["cleaning"]), **json_object(given.get("cleaning") or {})}
        # Short sections are joined in a new source, unless its base or the create says otherwise.
        given["ingest"] = {"joinSections": start.ingest.join_sections, **dict(given.get("ingest") or {})}
        if kb_ids and (split := await self._base_split(who.tenant_id, kb_ids[0])):
            # A new source of a base splits as the base says, where it says something other than the default; the
            # source keeps its own copy, and what the create sends wins.
            given["ingest"] = {**given["ingest"], **split, **dict(i.get("ingest") or {})}
        if "strategies" not in dict(i.get("ingest") or {}):
            # A new source chooses the document card unless the create names its steps; a base's own split says only
            # how text is cut. It waits for the owner's approval like any AI step; a source saved before this keeps
            # the steps it had.
            steps = [x for x in self._merged(self.settings_of(row), given).ingest.strategies if x != "card"]
            given["ingest"] = {**dict(given.get("ingest") or {}), "strategies": [*steps, "card"]}
        row = row.model_copy(update={"settings": wire(self._merged(self.settings_of(row), given))})
        # Files named at creation are checked and referenced like any added later, before the source exists.
        as_names = _names_of(i.get("names"), i.get("fileIds") or [])
        used = [await self._use_file(who, row, f) for f in dict.fromkeys(i.get("fileIds") or [])]
        newest: dict[str | None, str] = {}
        added = [_added(f, as_names.get(f, filed), newest) for f, filed in used]
        row = row.model_copy(
            update={"file_ids": [a["fileId"] for a in added], "file_names": {a["fileId"]: a["name"] for a in added}}
        )
        await self.store.create_source(new_source(row, who.tenant_id), kb_ids)
        if i.get("sync"):
            # Add source's Create and sync: the first run is queued now and shows on the source.
            await self.queue_run(who, row, "first_sync", trigger="manual")
        return {**await self._shown(who, row), "files": added}

    async def _made_config(self, who: Who, i: SourceInput, kind: str) -> Json | None:
        """The `config` a new source is saved with: a tool source's reading, and, for any source made while table rows
        are the default, the mark that it already follows it, so the schedule never moves it (`split_upgrade`)."""
        cfg: Json = dict(await source_config(self.tools, who, i.get("config") or {})) if kind == "tool" else {}
        if self.table_rows:
            cfg[TABLE_ROWS_MOVED] = datetime.now(UTC).isoformat(timespec="seconds")
        return cfg or None

    async def source_kinds(self, who: Who) -> list[SourceKindView]:
        """Files, then each knowledge source the team's apps offer (none when this service reads no tools)."""
        out: list[SourceKindView] = [
            {
                "type": t,
                "kind": t,
                "group": "built_in",
                "title": KIND_LABEL[t],
                **kind_defaults(t, self.ocr, table_rows=self.table_rows),
            }
            for t in ("file", *WRITTEN_TYPES)
        ]
        if self.tools is None or not who.team_id:
            return out
        found = await declared_sources(self.tools, who.tenant_id, str(who.team_id))
        if who.credentials:
            off = await self.tools.declared_off(who.tenant_id, str(who.team_id), who.credentials)
            found += [Declared.model_validate(d) for d in off]
        may_manage = who.may_manage_apps()
        for d in found:
            needs = d.needsConnection
            connected = not needs or (bool(d.connectionId) and d.connectionStatus == "healthy")
            refusal = refusal_of(d)
            state: SourceAppState = "ready" if connected else "not_connected"
            if d.appState == "needs_auth_config":
                state, connected = "needs_sign_in_setup", False
                refusal = ("app_off", f"{d.title} needs a sign-in setup before its app can be turned on.")
            elif d.appState is not None:
                state, connected = "off", False
                refusal = ("app_off", f"{d.title} is off for this team.")
            out.append(
                {
                    "type": "tool",
                    "group": "apps",
                    "title": d.title,
                    "plugin": d.plugin,
                    "source": d.source,
                    "site": d.site,
                    "files": d.files,
                    "connectionId": d.connectionId,
                    "needsConnection": needs,
                    "connected": connected,
                    "canCreate": refusal is None,
                    "state": state,
                    "mayManage": may_manage,
                    **cast(
                        AppKindParts,
                        {"cannotCreateCode": refusal[0], "cannotCreateBecause": refusal[1]} if refusal else {},
                    ),
                    "previews": bool(d.previewTool),
                    "pickers": bool(d.scopesTool),
                    "inputs": d.inputs,
                    # What a new source of this kind starts with, so Add source's Review shows the defaults it applies.
                    "kind": (kind := "web" if d.site else "tool"),
                    **kind_defaults(kind, self.ocr, table_rows=self.table_rows, plugin_schedule=d.schedule),
                }
            )
        return out

    async def preview_source(self, who: Who, i: PreviewIn) -> SourcePreview:
        """A plugin source's preview before it is made: its settings checked as a create checks them, then the
        plugin's preview tool asked what they would take in."""
        who.require_builder(who.team_id, "a source, so it cannot preview one", "create")
        cfg = await source_config(self.tools, who, i.config)
        tool = cfg.get("previewTool")
        if not tool or self.tools is None:
            raise ValidationFailed("This kind of source has no preview.", code="preview_unavailable")
        if waiting := waiting_in(cfg):
            # The preview fetches from the site too, so it waits for the same approval a sync does.
            raise Conflict(
                f"Waiting for an admin to approve {waiting[0]}. The source can be added now; it syncs once approved.",
                code="host_waiting",
            )
        given: dict[str, JsonValue] = {"source": cfg["values"]} if cfg.get("values") else {}
        answer = await self.tools.call(who.tenant_id, str(who.team_id), str(tool), given, act="kb-preview")
        if not answer.ok:
            # The plugin or the site failed, not this request: said as the store being unavailable, with its reason.
            # An app that did not answer has only the failure's class name for a reason, so what to do is said instead.
            title = str(cfg.get("title") or "The app")
            check = "Check the address, then try again." if cfg.get("site") else "Try again in a few minutes."
            silent = answer.code == "UPSTREAM_UNREACHABLE"
            raise ServiceUnavailable(
                f"{title} did not answer. {check}"
                if silent
                else f"The preview could not run: {answer.message or answer.code}",
                code="preview_failed",
            )
        return preview_of(answer.output, MAX_FILE_BYTES if i.reader == "knowledge" else WHOLE_BYTES)

    async def source_scopes(self, who: Who, i: ScopesIn) -> ScopesPage:
        """A plugin source's pickers: its scopes tool asked, as the team's connection, for what matches `query` (or
        what `parent` holds). Refused for a kind of source that has no pickers."""
        who.require_builder(who.team_id, "a source, so it cannot pick what one takes in", "create")
        found = await declared_source(self.tools, who, i.plugin, i.source)
        if self.tools is None:
            raise ValidationFailed(f"{found.title} has nothing to pick.", code="scopes_unavailable")
        places, following = await find_places(
            self.tools, who.tenant_id, str(who.team_id), found, query=i.query, parent=i.parent, cursor=i.cursor,
            act="kb-scopes",
        )  # fmt: skip
        return scopes_of(places, following)

    async def remove_source(self, who: Who, source_id: str) -> None:
        """Lets go of every file the source held in Files (its versions, its items' files and the PDFs they were drawn
        into), then removes it, under its lease so no sync takes a reference meanwhile. A release Files refuses keeps
        the source and answers 503, so the caller retries and no file stays undeletable in Files for a source that is
        gone."""
        s = await self._changeable_source(who, source_id, "delete")
        lease = await self.take_lease(who.tenant_id, source_id)
        if lease is None:
            raise Conflict(f"{s.name} is syncing or rebuilding now; wait for that run to end.", code="sync_running")
        try:
            s = await self._source_row(who, source_id)
            items = await self.store.items(who.tenant_id, source_ids=[source_id])
            await self._let_go(
                who,
                s,
                {*s.file_ids, *(f for i in items for f in (i.file_id, i.answering_file_id, i.rendition_id) if f)},
                strict=True,
            )
            if not await self.store.remove_source(who.tenant_id, source_id):
                raise NotFound("No source with that id.")
        finally:
            await lease.release()

    # ── Files and sync ───────────────────────────────────────────────────

    async def _source_row(self, who: Who, source_id: str) -> SourceRow:
        found = await self.store.sources(who.tenant_id, [source_id])
        if not found:
            raise NotFound("No source with that id.")
        return found[0]

    async def _changeable_source(self, who: Who, source_id: str, step: str = "edit") -> SourceRow:
        """The source, when the caller may change what it holds (`_may_change`)."""
        s = await self._source_row(who, source_id)
        if not who.reads(s.team_id):
            raise NotFound("No source with that id.")
        self._may_change(who, s.team_id, s.name, step)
        return s

    async def upload(self, who: Who, source_id: str, data: bytes, *, name: str, mime: str) -> Uploaded:
        """Stores bytes kb-service writes itself (a page, a pushed item, the demo seed) and adds them to the source
        as `name`'s newest version. The sync that indexes it takes its Files reference and lets go of the version it
        replaces (`_sync`), so the earlier version stays held through this one's scan. `name` in the answer is the name
        the source holds the file under: another name's, when that name already holds the same content. People add
        files through Files and `add_files`."""
        s = await self._changeable_source(who, source_id)
        if not data:
            raise ValidationFailed("The file is empty.")
        if not name.strip():
            raise ValidationFailed("The file needs a name.")
        try:
            stored = await self.files.put(who.tenant_id, source_team(s), data, name=name, mime=mime, actor=who.email)
        except ValueError as e:
            raise ValidationFailed(str(e), code="file_not_ready") from e
        held = await self.store.add_file(who.tenant_id, source_id, stored.file_id, name, writer=who.email)
        return {
            "fileId": stored.file_id,
            # The name the source indexes it by; the stored blob may carry an earlier one.
            "name": held,
            "mime": stored.mime,
            "size": stored.size,
            "digest": stored.digest,
            "deduplicated": stored.deduplicated,
        }

    async def _let_go(self, who: Who, s: SourceRow, file_ids: set[str], *, strict: bool = False) -> None:
        """Releases the source's reference on files it no longer reads: versions a sync replaced, or every file of a
        removed source. A release Files refuses is logged: the source no longer reads the file, and Files keeps it
        until someone deletes it there. `strict` raises after trying them all, so a removal keeps its source."""
        refused: ServiceUnavailable | None = None
        for file_id in sorted(file_ids):
            try:
                await self.files.release(who.tenant_id, source_team(s), file_id, source_id=s.id)
            except ServiceUnavailable as e:
                logger.warning("kb_file_release_failed", source=s.id, file=file_id)
                refused = e
        if strict and refused is not None:
            raise refused

    async def _use_file(self, who: Who, s: SourceRow, file_id: str) -> tuple[str, str]:
        try:
            name = await self.files.use(who.tenant_id, source_team(s), file_id, source_id=s.id, source_name=s.name)
        except FileMissing as e:
            raise UnknownFile(f"No file {file_id} in this team's Files.") from e
        except FileNotScanned as e:
            raise Conflict(
                f"{file_id} is not scanned clean yet, so it cannot be added; try again once Files shows it clean.",
                code="file_not_ready",
            ) from e
        return file_id, name

    async def add_files(
        self,
        who: Who,
        source_id: str,
        file_ids: list[str],
        as_names: dict[str, str] | None = None,
        *,
        replace: bool = True,
    ) -> list[AddedFileView]:
        """Adds files already in Files to the source by id. Every id is checked before any is added, so a refused id
        leaves the source as it was, and the references Files took for the ids before it are released; an id the
        source holds is added once. A file is `replaced` when another file already has its name in the source, or
        came before it in this add: the newer one takes that document's place. One already held by a retired document
        is `retired`: nothing answers from it until that document is restored. `as_names` gives the name to keep a
        file under in place of the one Files holds. Without `replace`, an add that would replace a document is
        refused with the names, and nothing is added."""
        s = await self._changeable_source(who, source_id)
        as_names = _names_of(as_names, file_ids)
        held = set(s.file_ids)
        names = {(s.file_names or {}).get(f): f for f in s.file_ids}
        used: list[tuple[str, str]] = []
        try:
            for f in dict.fromkeys(file_ids):
                used.append(await self._use_file(who, s, f))
            if not replace:
                kept, newest = {**dict(used), **as_names, **(s.file_names or {})}, dict(names)
                _refuse_replacing([_added(f, kept[f], newest) for f, _ in used])
        except Exception:
            # Every reference taken is let go, a refused release only logged, so the caller learns the first refusal.
            await self._let_go(who, s, {f for f, _ in used if f not in held})
            raise
        added: list[AddedFileView] = []
        for file_id, filed in used:
            name = await self.store.add_file(who.tenant_id, source_id, file_id, as_names.get(file_id, filed))
            one = _added(file_id, name, names)
            if file_id in held:
                one["alreadyHeld"] = True
            added.append(one)
        if any(one.get("alreadyHeld") for one in added):
            items = await self.store.items(who.tenant_id, source_ids=[source_id])
            retired = {i.path for i in items if i.retired_at is not None}
            for one in added:
                if one.get("alreadyHeld") and one["name"] in retired:
                    one["retired"] = True
        return added

    async def sync(self, who: Who, source_id: str, *, full: bool = False, retry: bool = False) -> RunView:
        """Queues the sync and answers its run, `queued`, without waiting for it; the caller reads the run by id."""
        s = await self._changeable_source(who, source_id)
        await self._syncable(who, s)
        await self._connected(who, s)
        trigger = "full" if full else "retry" if retry else "manual"
        return await self._queued(who, s, trigger)

    async def _queued(self, who: Who, s: SourceRow, trigger: str) -> RunView:
        run_id = await self.queue_run(who, s, "sync", trigger=trigger)
        view = _run((await self.store.runs(who.tenant_id, run_id=run_id))[0])
        # What was asked for, even when this server's worker claimed the job before the row was read back.
        view["status"] = "queued"
        return view

    async def waited(self, who: Who, runs: list[RunView]) -> list[RunView]:
        """Each run once it has ended, waiting up to `kb_sync_wait_s` over them all; one still going is answered
        `queued`. For a request that answers with what its sync did; the job carries on either way."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.sync_wait_s
        while True:
            found = [_run((await self.store.runs(who.tenant_id, run_id=r["id"]))[0]) for r in runs]
            going = [r for r in found if r["status"] in WAITING]
            if not going or loop.time() >= deadline:
                break
            await asyncio.sleep(min(RUN_POLL_S, deadline - loop.time()))
        for run in going:
            run["status"] = "queued"
        return found

    async def scheduled_sync(self, who: Who, s: SourceRow) -> RunView:
        """A sync the schedule asks for, of either kind, queued with trigger `schedule`."""
        await self._syncable(who, s)
        run_id = await self.queue_run(who, s, "sync", trigger="schedule")
        return _run((await self.store.runs(who.tenant_id, run_id=run_id))[0])

    async def _syncable(self, who: Who, s: SourceRow) -> None:
        """Refuses, before anything is queued, a sync that could not run."""
        if s.type == "tool" and self.tools is None:
            raise Conflict("This service reads no tools, so the source cannot sync.", code="tools_unavailable")
        if s.status == "paused":
            raise Conflict(f"{s.name} is paused; resume it to sync.", code="source_paused")
        if s.type == "tool":
            await self.hosts_waiting(who, s)

    async def _connected(self, who: Who, s: SourceRow) -> None:
        """A person asking to sync a source whose connection refused its sign-in is told now, not by a failed run."""
        cfg = dict(s.config or {})
        if s.type == "tool" and self.tools is not None and cfg.get("paused") == "needs_reconnect":
            await refuse_while_disconnected(self.tools, who.tenant_id, str(s.team_id), cfg.get("connectionId"))

    async def queue_run(
        self,
        who: Who,
        s: SourceRow,
        kind: str,
        *,
        trigger: str,
        total: int | None = None,
        options: dict[str, JsonValue] | None = None,
        alone: bool = False,
    ) -> str:
        """The id of the run queued for the source: a new one with its job, or the one of this kind already waiting.
        `alone` is as for the store's `queue_run`."""
        counts = {} if total is None else {"total": total, "checked": 0, "rebuilt": 0}
        run: RunWrite = {
            "tenant_id": who.tenant_id,
            "id": new_id("run"),
            "source_id": str(s.id),
            "trigger": trigger,
            "started_at": datetime.now(UTC),
            "duration_sec": 0.0,
            "status": "queued",
            "counts": counts,
            "errors": [],
            "log": [],
            "started_by": who.email,
        }
        run_id = await self.store.queue_run(run, kind=kind, options=options or {}, jobs=self.jobs, alone=alone)
        self._claim_now()
        return run_id

    def _claim_now(self) -> None:
        """A job just queued is claimed now rather than at the next poll (by `claim_queued`)."""
        self._queued_job.set()

    async def claim_queued(self) -> None:
        """Claims when a job is queued. The app's lifespan starts it, so a claim holds nothing of a request."""
        while True:
            await self._queued_job.wait()
            self._queued_job.clear()
            for runner in (self.worker, self.readers):
                if runner is None:
                    continue
                try:
                    await runner.pump()
                except Exception as e:  # the poll claims it, and reports a queue that stays unreadable
                    logger.warning("kb_claim_failed", error=type(e).__name__)

    async def queue_review_due(self, tenant: str, team: str, now: datetime) -> bool:
        """Queues the team's daily job that tells owners of passed review dates."""
        day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        queued = await self.store.queue_daily(tenant, team, kind=REVIEW_DUE_JOB, since=day.timestamp(), jobs=self.jobs)
        if queued:
            self._claim_now()
        return queued

    async def began(self, tenant: str) -> JobRun | None:
        """Marks the job's run running, once its source's lease is held, and returns it as it then stands; None
        outside a job. Until here a save or a sync asked for joins the waiting run (`queue_run`) and queues nothing
        itself, so what the run works from, its source and what was asked of it, is read after this and not before."""
        held = HELD.get()
        if held is None:
            return None
        job = held[1]
        await self.store.update_run(
            tenant,
            job.key,
            {"status": "running", "started_at": datetime.now(UTC), "attempt": job.attempts, "next_try_at": None},
        )
        return await self.store.job_run(tenant, job.key)

    def or_retry(self, status: str, errors: list[RunError], log: list[str]) -> None:
        """A job's listing that failed in a way that may pass is tried again before anything is settled."""
        held = HELD.get()
        if held is None or status != "failed" or not errors:
            return
        first = errors[0]
        name, message = str(first.get("errorClass")), str(first.get("message"))
        if first.get("phase") != "list" or name not in PASSING:
            return
        if held[1].attempts < TRIES:
            raise Retry(name, message, errors)
        if not any(message in line for line in log):
            log.append(message)

    async def or_carry_on(self, tenant: str, named: float | None, errors: list[RunError], log: list[str]) -> str:
        """A job's run the app slowed down waits and carries on (SlowedDown) before anything is settled. Returned is
        the line of a run that ends here instead: one outside a job, or one that has waited SLOW_DOWNS times."""
        held = HELD.get()
        if held is None:
            return "Stopped at the system's rate limit; the next run continues from here."
        run = await self.store.job_run(tenant, held[1].key)
        waits = int(str((run.job_options or {}).get(SLOWED) or 0)) if run else 0
        if waits >= SLOW_DOWNS:
            return f"The app asked to slow down {SLOW_DOWNS} times; the next sync carries on from here."
        wait = min(SLOW_DOWN_WAIT_S if named is None else max(0.0, named), SLOW_DOWN_MAX_S)
        raise SlowedDown(wait, waits + 1, errors, log)

    @contextlib.asynccontextmanager
    async def kept_tries(self, tenant: str) -> AsyncGenerator[None]:
        """Holds what a job's run does across its tries: what earlier tries kept on the run is read once, and what this
        one did is written only if it fails or is cancelled, so an item costs no write."""
        held = HELD.get()
        run = await self.store.job_run(tenant, held[1].key) if held else None
        if held is None or run is None:
            yield
            return
        kept = json_object((run.job_options or {}).get("tried"))
        tries = Tries(
            {str(n) for n in a_list(kept.get("indexed") or [], "indexed")},
            int(str(kept.get("deleted") or 0)),
            fetched={str(n) for n in a_list(kept.get("fetched") or [], "fetched")},
        )
        for row in a_list(kept.get("changed") or [], "changed"):
            document = cast(RunDocument, row)
            tries.changed[document["itemId"]] = document
        token = TRIES_KEPT.set(tries)
        try:
            yield
        except BaseException:
            # A run that has ended holds its counts already.
            if HELD.get() is not None and (tries.new or tries.removed or tries.fetched):
                done = {
                    "indexed": [*sorted(tries.indexed | tries.new)],
                    "deleted": tries.deleted + tries.removed,
                    "fetched": sorted(tries.fetched),
                    "changed": [*tries.changed.values()],
                }
                try:
                    now = await self.store.job_run(tenant, held[1].key)
                    options = {**((now.job_options if now else None) or {}), "tried": as_json(done)}
                    await self.store.update_run(tenant, held[1].key, {"job_options": options})
                except Exception as error:
                    logger.warning("kb_tries_not_kept", run=held[1].key, error=type(error).__name__)
            raise
        finally:
            TRIES_KEPT.reset(token)

    async def take_lease(self, tenant: str, source_id: str) -> Lease | None:
        """The source's lease, renewed in the background until released; None when another run holds it."""
        held = HELD.get()
        takes, owner = (None, new_id("lease")) if held is None else job_lease(held[1])
        until = time.monotonic() + LEASE.total_seconds()
        if not await self.store.claim(tenant, source_id, owner=owner, seconds=LEASE.total_seconds(), takes=takes):
            return None
        return Lease(self.store, tenant, source_id, owner, until=until)

    async def _held_sync(
        self,
        who: Who,
        s: SourceRow,
        *,
        full: bool,
        retry: bool,
        trigger: str | None = None,
        only: str | None = None,
    ) -> RunView:
        """A file source's sync under its lease, so a rebuild, the schedule and a manual sync never run it at once.
        `only` names the one item to read (an item just written), so a write costs one file, not the whole source."""
        source_id = str(s.id)
        lease = await self.take_lease(who.tenant_id, source_id)
        if lease is None:
            raise Conflict(f"{s.name} is syncing or rebuilding now; wait for that run to end.", code="sync_running")
        try:
            # Read again under the lease: a sync takes and lets go of the source's Files references, so it works from
            # the files the source holds now, not from a row read before another write or sync changed them.
            if run := await self.began(who.tenant_id):
                trigger, full, retry = run.trigger, run.trigger == "full", run.trigger == "retry"
            s = await self._source_row(who, source_id)
            with ai_run(self.ai_clients, who.tenant_id, ceiling=self.settings_of(s).ai_ceiling):
                ended = await self._sync(who, s, lease, full=full, retry=retry, trigger=trigger, only=only)
        finally:
            await lease.release()
        if only is None:
            # A document whose newest file waits for a decision, or was rejected: the sync read that file alone.
            await self.read_older_again(who, s)
        return ended

    async def read_older_again(self, who: Who, s: SourceRow) -> None:
        """Reads again, in the background, the documents a sync left with an older reader's text, when the source's
        `readAgain` is on."""
        if any(self.to_read_again(s, i) for i in await self.store.items(who.tenant_id, source_ids=[str(s.id)])):
            await self.start_rebuild(who, s)

    async def _write_queued(self, who: Who, s: SourceRow, name: str, before: ItemRow | None) -> WrittenItemView:
        """The stored write's sync, queued behind whatever holds the source. It reads every changed file, so writes
        waiting together share one run."""
        run_id = await self.queue_run(who, s, "sync", trigger=_written_by(s))
        run = _run((await self.store.runs(who.tenant_id, run_id=run_id))[0])
        run["status"] = "queued"
        item = None
        if before is not None:
            named = await self._item_people(who, [before], {}, {before.source_id: s})
            item = self._item(before, s, {}, named, {})
        return {"outcome": "queued", "item": item, "run": run}

    async def save_addresses(self, who: Who, source_id: str) -> None:
        """Sets the web addresses sent with writes on their documents. One whose document is not there yet, or answers
        from an earlier file than the one the address came with (not read, the run cancelled, the change held for
        review), stays on the source for what brings that file in: a sync, a late reading or an approval."""
        s = await self._source_row(who, source_id)
        waiting = json_object(dict(s.config or {}).get("addresses") or {})
        if not waiting:
            return
        newest = newest_files(s)
        done: dict[str, str] = {}
        for item in await self.store.items(who.tenant_id, source_ids=[source_id]):
            if url := waiting.get(item.path):
                if item.chunk_count and item.answering_file_id != newest.get(item.path):
                    continue
                if item.url != url:
                    await self.store.update_item(who.tenant_id, item.id, {"url": str(url)})
                done[item.path] = str(url)
        if done:
            await self.store.change_addresses(who.tenant_id, source_id, done=done)

    async def _drop_replaced_address(self, who: Who, s: SourceRow, item: ItemRow, file_id: str) -> None:
        """Lets go of the web address that came with a change still held for review, once `file_id` takes its place
        with no address: approving the newer text does not approve that address. `s` is the source before the write."""
        held = newest_files(s).get(item.path)
        url = json_object(dict(s.config or {}).get("addresses") or {}).get(item.path)
        if not url or held is None or held == file_id:
            return
        if await self.store.holds_file(who.tenant_id, item.id, held):
            await self.store.change_addresses(who.tenant_id, s.id, done={item.path: str(url)})

    async def _drop_address(self, who: Who, rejected: ChangeRow) -> None:
        """Lets go of the web address that waited for a change now rejected; one sent since with another file stays."""
        item = HELD_VERSION.validate_python(_from_json_safe(detail_of(rejected)["held"]))["item"]
        s = next(iter(await self.store.sources(who.tenant_id, [str(rejected.source_id)])), None)
        if s is None:
            return  # deleted since, with its addresses
        name = item["path"]
        url = json_object(dict(s.config or {}).get("addresses") or {}).get(name)
        if url and newest_files(s).get(name) == item["file_id"]:
            await self.store.change_addresses(who.tenant_id, s.id, done={name: str(url)})

    async def hosts_waiting(self, who: Who, s: SourceRow) -> None:
        """409 `host_waiting` naming the first host the source still waits on, read again from tools-service as this
        service, so nothing is fetched from a site no admin approved. It saves nothing, so it needs no lease: a source
        waiting for its host answers so whoever holds the lease for the moment."""
        cfg = dict(s.config or {})
        waiting = waiting_in(cfg)
        if not waiting or self.tools is None:
            return
        answers = HOSTS.validate_python(await self.tools.source_hosts(who.tenant_id, str(s.team_id), cfg))
        still = [h for h in waiting if any(a.host == h and a.state != "allowed" for a in answers)]
        if still:
            raise Conflict(f"Waiting for an admin to approve {still[0]}.", code="host_waiting")

    async def hosts_approved(self, who: Who, s: SourceRow) -> SourceRow:
        """The source once every host it waits on is approved, as saved: only the waiting hosts are written, into the
        config as it is then."""
        if not waiting_in(dict(s.config or {})) or self.tools is None:
            return s
        await self.hosts_waiting(who, s)
        cfg = await self.store.change_config(who.tenant_id, str(s.id), lambda now: {**now, "waitingHosts": []})
        return s.model_copy(update={"config": cfg})

    async def sync_files(self, who: Who, s: SourceRow, *, trigger: str) -> RunView:
        """A file source's queued sync, as its job runs it."""
        async with self.kept_tries(who.tenant_id):
            return await self._held_sync(who, s, full=trigger == "full", retry=trigger == "retry", trigger=trigger)

    async def sync_tool(self, who: Who, s: SourceRow, *, full: bool, trigger: str) -> RunView:
        """A tool source's sync under its lease, so a manual sync and the schedule never run it at once."""
        if self.tools is None:
            raise Conflict("This service reads no tools, so the source cannot sync.", code="tools_unavailable")
        if s.status == "paused":
            raise Conflict(f"{s.name} is paused; resume it to sync.", code="source_paused")
        # Asked before the lease, saving nothing: a site's first sync holds the lease while it checks its host, and a
        # sync asked for in that moment must still be told the host is waiting.
        await self.hosts_waiting(who, s)
        lease = await self.take_lease(who.tenant_id, str(s.id))
        if lease is None:
            raise Conflict(f"{s.name} is syncing now; wait for that run to end.", code="sync_running")
        try:
            # Read again under the lease: the sync saves the source's config whole, from this row, so a row read before
            # the schedule saved its table rows marks under the same lease would write them away. Clearing the waiting
            # hosts saves the config whole too, so it runs on this row and under the lease, never before it.
            if run := await self.began(who.tenant_id):
                trigger, full = run.trigger, run.trigger == "full"
            s = await self.hosts_approved(who, await self._source_row(who, str(s.id)))
            with ai_run(self.ai_clients, who.tenant_id, ceiling=self.settings_of(s).ai_ceiling):
                async with self.kept_tries(who.tenant_id):
                    done = await sync_tool_source(self, self.tools, who, s, lease, full=full, trigger=trigger)
                ended = _run(run_row(done))
        finally:
            await lease.release()
        s = await self.settle_repeats(who, str(s.id))
        # A page that did not change is not fetched, so it is read again from its snapshot.
        await self.read_older_again(who, s)
        return ended

    async def lines_repeated(self, who: Who, source_id: str) -> list[str]:
        """The lines on more than half of the source's indexed pages, as last read."""
        items = [i for i in await self.store.items(who.tenant_id, source_ids=[source_id]) if i.status == "indexed"]
        return repeated([str(x) for x in i.lines] if i.lines is not None else None for i in items)

    async def settle_repeats(self, who: Who, source_id: str, *, rebuild: bool = True) -> SourceRow:
        """Counts the lines repeated across a website source's pages, after a sync or a save that turns the setting
        on (a sync made while it was off counted none); when the set changed, the pages built under the old set are
        rebuilt in the background from their snapshots, with nothing fetched. With `rebuild` False the caller starts
        that rebuild from the source this returns, which holds the lines as now counted. The count saves the config
        whole, so it is made under the source's lease, from the row read under it; while another run holds the source
        nothing is counted, and the sync that ends next counts them."""
        s = await self._source_row(who, source_id)
        if not self.settings_of(s).cleaning.site_repeats:
            return s
        lease = await self.take_lease(who.tenant_id, source_id)
        if lease is None:
            return s
        try:
            s = await self._source_row(who, source_id)
            found = await self.lines_repeated(who, source_id)
            cfg: Json = dict(s.config or {})
            if found == list(json_list(cfg.get("repeats"))):
                return s
            counted: JsonValue = [*found]
            cfg = await self.store.change_config(who.tenant_id, source_id, lambda now: {**now, "repeats": counted})
            s = s.model_copy(update={"config": cfg})
        finally:
            await lease.release()
        if rebuild:
            await self.start_rebuild(who, s)
        return s

    async def settle_run(self, who: Who, s: SourceRow, status: str, *, activate: bool) -> None:
        """Records a run's outcome on the source; the second failure in a row, or a failure a day into a failing
        streak, raises the failing event once, with the source and its last error. `activate`: it holds documents."""
        before = s.failing_since
        in_row = await self.store.mark_synced(who.tenant_id, str(s.id), status, activate=activate)
        # A run that failed part way may have brought documents in before it did.
        if status != "failed" or activate:
            await self.embed_now(who.tenant_id)
        if status != "failed":
            return
        long_failing = isinstance(before, datetime) and datetime.now(UTC) - before >= FAILING_AFTER
        if not (await self.sync_rules(who.tenant_id, str(s.id)))["notifyOnFailure"]:
            # Every base the source feeds turned the alert off; the run is still recorded as failed.
            return
        if in_row == FAILING_AFTER_RUNS or (long_failing and in_row > FAILING_AFTER_RUNS and in_row % 24 == 0):
            payload: dict[str, JsonValue] = {
                "sourceId": s.id,
                "sourceName": s.name,
                "owner": s.owner,
                "failedRuns": in_row,
                "failingSince": _iso(before) if isinstance(before, datetime) else None,
            }
            await self.store.record_event(who.tenant_id, str(s.id), name=FAILING_EVENT, payload=payload)

    async def embed_now(self, tenant: str) -> int:
        """Embeds the tenant's units that have no vector yet, as a sync settles, and waits a while for those another
        process is embedding; a model that cannot answer leaves them to the embedding beat, and the sync is not failed
        for it."""
        if self.embedder is None or self.vectors is None:
            return 0
        try:
            with stages.stage("embedding"):
                return await embed_pending(self.vectors, self.embedder, tenant, wait_s=EMBED_WAIT_S)
        except EmbedFailed as e:
            logger.warning("kb_embed_deferred", tenant=tenant, code=e.code)
            return 0

    async def start_rebuild(
        self, who: Who, s: SourceRow, *, cards: bool = False, reread: bool = True, alone: bool = False
    ) -> RunView | None:
        """Rebuilds, in the background, every item of the source built under other settings: split again from its
        stored reading, or read again when the OCR mode changed or `to_read_again` (not with `reread` False, which the
        schedule asks so that it rebuilds only what was split under other steps). Nothing is fetched from where the
        item came from. The job holds the source's lease, so no sync runs beside it, and stops between two items when
        cancelled. `cards` adds the indexed items that have no card for their text, for a card step just approved: the
        card is not part of the settings key, so only this call finds them. `alone` is the schedule's: refused while
        another rebuild it started for the team waits or runs. None when no item needs it."""
        tenant, source_id = who.tenant_id, str(s.id)
        stale = [
            i
            for i in await self.store.items(tenant, source_ids=[source_id])
            if self.built_under_other_settings(s, i, reread=reread)
            or (reread and self.to_read_again(s, i))
            or (cards and await self._lacks_card(tenant, i))
        ]
        if not stale:
            return None
        run_id = await self.queue_run(
            who, s, "rebuild", trigger="settings", total=len(stale), options={"cards": cards, "reread": reread},
            alone=alone,
        )  # fmt: skip
        return _run((await self.store.runs(tenant, run_id=run_id))[0])

    async def _lacks_card(self, tenant: str, item: ItemRow) -> bool:
        """Whether an indexed document has no card written for its current text."""
        if item.status != "indexed":
            return False
        async with isolation.request_transaction():
            held = await self.store.card(tenant, item.id)
        return held is None or held.content_digest != item.content_digest

    async def rebuild(self, who: Who, s: SourceRow, run: JobRun) -> None:
        """A rebuild job's work, under the source's lease. A try that follows another carries its count on: what that
        one rebuilt is no longer stale."""
        # A sync of the source that is queued goes first; one still running keeps the lease from a new rebuild too.
        behind = run.status == "queued" and await self.store.sync_waiting(who.tenant_id, str(s.id))
        lease = None if behind else await self.take_lease(who.tenant_id, str(s.id))
        if lease is None:
            raise Conflict(f"{s.name} is syncing or rebuilding now; wait for that run to end.", code="sync_running")
        try:
            run = await self.began(who.tenant_id) or run
            s = await self._source_row(who, str(s.id))
            with ai_run(self.ai_clients, who.tenant_id, ceiling=self.settings_of(s).ai_ceiling, fresh=True):
                await self._rebuild_items(who, s, run, lease)
        finally:
            await lease.release()

    async def _rebuild_items(self, who: Who, s: SourceRow, run: JobRun, lease: Lease) -> None:
        held = HELD.get()
        assert held is not None
        job = held[1]
        tenant, source_id, run_id = who.tenant_id, str(s.id), job.key
        options = run.job_options or {}
        reread, cards = bool(options.get("reread", True)), bool(options.get("cards"))
        stale = [
            i
            for i in await self.store.items(tenant, source_ids=[source_id])
            if self.built_under_other_settings(s, i, reread=reread)
            or (reread and self.to_read_again(s, i))
            or (cards and await self._lacks_card(tenant, i))
        ]
        done_before = run.counts.get("rebuilt", 0)
        counts = {
            "total": done_before + len(stale), "checked": done_before, "rebuilt": done_before,
            "reading": 0, "failed": 0, "skipped": 0,
        }  # fmt: skip
        stages.timed(counts)
        log: list[str] = []
        errors: list[RunError] = []
        status: RunStatus = "success"
        at: ItemRow | None = None
        phase = "parse"
        started = datetime.now(UTC)
        failure: Exception | None = None
        try:
            for item in stale:
                at = item
                if await lease.gone():
                    status = "cancelled"
                    log.append(LEASE_GONE)
                    break
                current = (await self.store.runs(tenant, run_id=run_id))[0]
                if current.cancelled_by:
                    status = "cancelled"
                    log.append(f"Cancelled by {current.cancelled_by} after {counts['checked']} of {counts['total']}.")
                    break
                counts["checked"] += 1
                if not item.file_id:
                    # Content read through a connection's tools keeps no copy yet: it is rebuilt when next fetched.
                    counts["skipped"] += 1
                    log.append(f"{item.title}: rebuilt at the next sync, which fetches it again")
                else:
                    found = Stored(item.file_id, item.path, item.mime, item.size, item.digest, False)
                    origin = Origin(item.path, item.title) if s.type == "tool" else None
                    done = await self._read_file(
                        who, s, item, name=item.path, found=found, rebuild=True, origin=origin, run=run_id
                    )
                    outcome = {"indexed": "rebuilt", "reading": "reading", "skipped": "skipped"}.get(
                        done.status, "failed"
                    )
                    counts[outcome] += 1
                    if outcome == "failed":
                        errors.append(parse_error(done))
                    elif outcome == "skipped":
                        log.append(f"{done.title}: left out, as the same text is already in another document")
                await self.store.update_run(tenant, run_id, {"counts": dict(counts)})
            # What follows the last item is not that item's failure.
            at, phase = None, "finish"
            if status == "success" and counts["failed"]:
                status = "partial"
            if counts["rebuilt"]:
                _, by_source = await self._joined(tenant)
                await self.store.refreshed(tenant, by_source.get(source_id, []))
                await self.embed_now(tenant)
        except LeaseLost:
            raise
        except Exception as e:
            failure, status = e, "failed"
            # The class and a fixed message only: an exception's own text can carry a document's content.
            error: RunError = {
                "phase": phase,
                "errorClass": type(e).__name__,
                "message": "The rebuild stopped on an unexpected error.",
            }
            if at is not None:
                error["itemId"], error["itemTitle"] = at.id, at.title
            errors.append(error)
            logger.error("kb_rebuild_failed", source=source_id, run=run_id, error=type(e).__name__)
        if failure is not None and passing(failure) and job.attempts < TRIES:
            raise Retry(type(failure).__name__, f"The rebuild stopped on an error ({type(failure).__name__}).", errors)
        if failure is not None:
            log.append("Stopped on an error; save the settings again or sync to finish.")
        spent_on(counts, log)
        ended = datetime.now(UTC)
        await lease.finish(
            run_id,
            {
                "status": status,
                "counts": counts,
                "errors": errors,
                "log": [*run.log, *log],
                "finished_at": ended,
                "duration_sec": round((ended - started).total_seconds(), 2),
            },
        )

    async def cancelled_by(self, tenant: str, run_id: str) -> str | None:
        """Who asked the running run to stop, read between two items. Only a job's run can be asked."""
        if HELD.get() is None:
            return None
        return next((r.cancelled_by for r in await self.store.runs(tenant, run_id=run_id)), None)

    async def stops(self, lease: Lease, run_id: str) -> bool:
        """Whether a sync stops before its next item: it lost the source's lease, or a person asked."""
        return await lease.gone() or bool(await self.cancelled_by(lease.tenant, run_id))

    async def cancel_run(self, who: Who, run_id: str) -> RunView:
        """Ends a queued run, or asks a running one to stop between two items; 409 when it is neither."""
        found = await self.store.runs(who.tenant_id, run_id=run_id)
        if not found:
            raise NotFound("No sync run with that id.")
        await self._changeable_source(who, found[0].source_id)
        if not await self.store.cancel_run(who.tenant_id, run_id, by=who.email):
            raise Conflict("This run is not running.", code="run_not_running")
        return _run((await self.store.runs(who.tenant_id, run_id=run_id))[0])

    async def _sync(
        self,
        who: Who,
        s: SourceRow,
        lease: Lease,
        *,
        full: bool,
        retry: bool,
        trigger: str | None = None,
        only: str | None = None,
    ) -> RunView:
        """Reads every file of the source and indexes what changed: a new name is a new document, a known name with
        different content is its next version, identical content is unchanged. `full` rebuilds every document from its
        content and `retry` rebuilds the failed ones, both keeping their version. One file failing does not stop the
        rest; its item says why. Every sync is recorded as a run."""
        source_id = s.id
        if s.status == "paused":
            raise Conflict(f"{s.name} is paused; resume it to sync.", code="source_paused")
        started = datetime.now(UTC)
        # Named now, so an item this run leaves reading keeps it and its late outcome is counted on this run.
        run_id = next_run_id()
        settings = self.settings_of(s)
        items = {i.path: i for i in await self.store.items(who.tenant_id, source_ids=[source_id])}
        changing = await self.store.items_with_change(who.tenant_id, source_id)
        # Each name's digest, the store's or the one this run just read, for the same content under another name.
        digests = {name: i.digest for name, i in items.items()}
        counts = {"listed": 0, "unchanged": 0, "upserted": 0, "deleted": 0, "failed": 0, "skipped": 0, "excluded": 0}
        errors: list[RunError] = []
        log: list[str] = []
        # Each document is read from the newest file under its name that its scan has settled; a newer one still being
        # scanned waits, and the earlier version keeps answering and stays held in Files. Once the newest is read, the
        # earlier files of its name are let go and dropped, here and nowhere else, under the sync's lease.
        latest: dict[str, Stored] = {}
        # A newest version its scan refused, with the verdict: the document says so and nothing of it is read.
        refused: dict[str, str] = {}
        superseded: dict[str, set[str]] = {}
        uploaded: dict[str, str] = s.file_names or {}
        counts["reading"] = 0
        stages.timed(counts)
        for file_id in s.file_ids if only is None else [f for f in s.file_ids if uploaded.get(f) == only]:
            try:
                found = await self.files.describe(who.tenant_id, source_team(s), file_id)
            except FileMissing:
                counts["listed"] += 1
                counts["failed"] += 1
                log.append(f"{file_id}: the file is no longer in storage")
                continue
            except FileRejected as e:
                name = uploaded.get(file_id) or e.stored.name
                if name in latest:
                    superseded.setdefault(name, set()).add(latest[name].file_id)
                latest[name], refused[name] = e.stored, e.verdict
                continue
            except FileNotScanned:
                # Stays pending on the source; the next sync after the scan reads it.
                counts["listed"] += 1
                counts["skipped"] += 1
                log.append(f"{uploaded.get(file_id, file_id)}: not scanned yet, so not read")
                continue
            # Indexed under the name it was uploaded under in this source (kb_0005), not the blob's first name.
            name = uploaded.get(file_id) or found.name
            if name in latest:
                superseded.setdefault(name, set()).add(latest[name].file_id)
            latest[name] = found
            refused.pop(name, None)
        excluded: list[str] = []
        tries = TRIES_KEPT.get() or Tries()
        # The names whose newest version is indexed, so their earlier files are let go after the loop.
        settled: set[str] = set()
        for name, found in latest.items():
            if await self.stops(lease, run_id):
                break
            counts["listed"] += 1
            existing = items.get(name)
            if (verdict := refused.get(name)) is not None:
                # The earlier version, if any, stays held: nothing newer was read in its place.
                superseded.pop(name, None)
                counts["failed"] += 1
                log.append(f"{name}: its scan found it {verdict}, so it is not read")
                why = ("scan", f"The scan found this version {verdict}, so it was not read; send a clean copy.")
                if existing is not None and existing.status not in ("failed", "reading"):
                    # The indexed version keeps answering; the item and the run say the newer one was refused.
                    errors.append({"itemId": existing.id, "itemTitle": existing.title, "phase": "parse",
                                   "errorClass": why[0], "message": why[1]})  # fmt: skip
                    note = f"{SCAN_NOTE} its scan found it {verdict}. Send a clean copy."
                    kept = _without_scan_note(existing.warning)
                    if existing.warning != (both := f"{kept} {note}" if kept else note):
                        await self.store.update_item(who.tenant_id, existing.id, {"warning": both})
                elif not (existing and existing.status == "failed" and existing.digest == found.digest):
                    errors.append(parse_error(await self._failed(who, s, existing, name=name, found=found, error=why)))
                continue
            # The file's own date; a Files too old to send one leaves the time of this sync.
            facts = ItemFacts(
                path=name, title=name, mime=found.mime, modified=found.uploaded_at or started, size=found.size
            )
            # Its title is known before it is read when its caller sent one, or while its content is the one indexed.
            known = title_sent(s, name)
            if known is None and existing is not None and existing.digest == found.digest:
                known = existing.title if existing.status not in NEWEST_NOT_INDEXED else None
            if (why_out := ruled_out(settings.rules, facts, known)) is not None:
                counts["excluded"] += 1
                log.append(f"{name}: {why_out}")
                if existing is not None:
                    excluded.append(existing.id)
                continue
            # files-service's digest, the key documents-service keeps the file's reading under.
            # A version its scan refused was never read, so once Files clears it, it is read like a new one.
            unread = existing is not None and (existing.status == "reading" or existing.error_class == "scan")
            same = existing is not None and existing.digest == found.digest and not unread
            if same and existing is not None and existing.id in changing and existing.status != "failed":
                # The newest file is the one that answers again.
                await self.store.close_changes(who.tenant_id, existing.id)
            stale = existing is not None and (
                self.built_under_other_settings(s, existing)
                or self.to_read_again(s, existing)
                or self.titled_by_placeholder(s, existing, name)
                or (existing.status == "indexed" and title_sent(s, name) not in (None, existing.title))
            )
            if same and existing is not None and not (stale or full or (retry and existing.status == "failed")):
                counts["unchanged"] += 1
                settled.add(name)
                if (kept := _without_scan_note(existing.warning)) != existing.warning:
                    # The refused newer version is no longer the newest: its note goes, any other warning stays.
                    await self.store.update_item(who.tenant_id, existing.id, {"warning": kept})
                continue
            if not same and any(d == found.digest and other != name for other, d in digests.items()):
                # The same content under another name in this source: indexed once, so this name's earlier file stays.
                superseded.pop(name, None)
                counts["skipped"] += 1
                log.append(f"{name}: the same content is already indexed in this source")
                continue
            # The reference is taken as the file is read, under the lease that also lets go of replaced files, so two
            # writes of one name cannot leave a file held that a sync let go of. A file gone since the describe fails
            # its read below, which says so. A rebuild of the same content keeps the reference its first read took.
            if not same:
                with contextlib.suppress(FileMissing, FileNotScanned):
                    await self.files.use(
                        who.tenant_id, source_team(s), found.file_id, source_id=s.id, source_name=s.name
                    )
            rebuild = same
            item = await self._read_file(who, s, existing, name=name, found=found, rebuild=rebuild, run=run_id)
            if item.status == EXCLUDED:
                counts["excluded"] += 1
                log.append(f"{name}: {item.error}")
                if existing is not None:
                    excluded.append(existing.id)
                continue
            if item.status not in ("failed", "reading"):
                # Indexed: the earlier version no longer answers. A read still going or failed keeps it until a sync
                # finds this version unchanged.
                settled.add(name)
            digests[name] = item.digest
            # A file whose text is what answers already, or waits for a person's decision, changed no document.
            if item.status != "indexed" or not item.unchanged:
                tries.read.add(name)
            if item.status == "indexed" and not item.unchanged:
                tries.new.add(name)
            if item.status != "failed" and not item.unchanged:
                tries.took(item.id, item.title, new=existing is None)
            if item.status == "failed":
                counts["failed"] += 1
                errors.append(parse_error(item))
            elif item.status == "reading":
                counts["reading"] += 1
                log.append(f"{name}: being read (scanned pages take a while); it is indexed when the reading ends")
            elif item.waiting:
                counts["waiting"] = counts.get("waiting", 0) + 1
                log.append(f"{name}: changed; the new version waits in Changes for approval")
            elif item.unchanged:
                counts["unchanged"] += 1
            elif item.status == "skipped":
                counts["skipped"] += 1
                log.append(f"{name}: left out, as the same text is already in another document")
            else:
                counts["upserted"] += 1
        if not await lease.holds():
            stopped = await self.stopped_run(
                who, s, run_id=run_id, started=started,
                trigger=trigger or ("full" if full else "retry" if retry else "manual"),
                counts=counts, errors=errors, log=log, tries=tries,
            )  # fmt: skip
            return _run(run_row(stopped))
        # An item a rule now excludes leaves search with its pieces; the file stays in the source.
        counts["deleted"] += await self.store.remove_items(who.tenant_id, excluded)
        tries.dropped(i for i in items.values() if i.id in set(excluded))
        tries.count(counts)
        # A file replaced by a version this run read is no longer read by anything: out of the source, out of Files.
        # Dropped under the source's row lock, and only while this run still holds the lease and each name's newest
        # file is still the one it read: a write during the run (earlier content sent again) leaves its file be.
        replaced = {f for name, files in superseded.items() if name in settled for f in files}
        read = {name: latest[name].file_id for name in settled}
        dropped = await self.store.drop_files(who.tenant_id, source_id, replaced, owner=lease.owner, newest=read)
        if dropped is None:
            lease.lost = True
            stopped = await self.stopped_run(
                who, s, run_id=run_id, started=started,
                trigger=trigger or ("full" if full else "retry" if retry else "manual"),
                counts=counts, errors=errors, log=log, tries=tries,
            )  # fmt: skip
            return _run(run_row(stopped))
        await self._let_go_unused(who, s, [*dropped, *(i.rendition_id for i in items.values() if i.file_id in dropped)])
        # Before the run ends, so a fault here is tried again with it.
        await self.save_addresses(who, source_id)
        status = run_status(counts, trigger=trigger or "manual")
        if by := await self.cancelled_by(who.tenant_id, run_id):
            status = "cancelled"
            log.append(f"Cancelled by {by} after {counts['listed']} of {len(latest)}.")
        # A draft activates on its first sync that indexes something, as the source page promises; a sync that
        # indexed nothing (no files, or all failed) leaves it draft so its setup is finished first.
        indexed = any(counts.get(k) for k in ("upserted", "unchanged", "waiting"))
        await self.settle_run(who, s, status, activate=indexed)
        _, by_source = await self._joined(who.tenant_id)
        if counts["upserted"] or counts["deleted"]:
            await self.store.refreshed(who.tenant_id, by_source.get(source_id, []))
        spent_on(counts, log)
        run: RunWrite = {
            "tenant_id": who.tenant_id,
            "id": run_id,
            "source_id": source_id,
            "trigger": trigger or ("full" if full else "retry" if retry else "manual"),
            "started_at": started,
            "duration_sec": round((datetime.now(UTC) - started).total_seconds(), 2),
            "status": status,
            "counts": counts,
            "errors": errors,
            "log": log,
            "started_by": who.email,
            "documents": tries.documents(),
        }
        return _run(run_row(await self.store.add_run(run)))

    async def stopped_run(
        self,
        who: Who,
        s: SourceRow,
        *,
        run_id: str,
        started: datetime,
        trigger: str,
        counts: dict[str, int],
        errors: list[RunError],
        log: list[str],
        tries: Tries,
    ) -> RunWrite:
        """The record of a sync that lost its source's lease: from then on it removes and lets go of nothing, and
        leaves the source's state to the run that holds the lease now."""
        log.append(LEASE_GONE)
        run: RunWrite = {
            "tenant_id": who.tenant_id,
            "id": run_id,
            "source_id": s.id,
            "trigger": trigger,
            "started_at": started,
            "duration_sec": round((datetime.now(UTC) - started).total_seconds(), 2),
            "status": "cancelled",
            "counts": counts,
            "errors": errors,
            "log": log,
            "started_by": who.email,
            "documents": tries.documents(),
        }
        return await self.store.add_run(run)

    async def _chunks(
        self, who: Who, s: SourceRow, doc: ParsedDocument, *, item_id: str, version: int, title: str
    ) -> tuple[list[PieceWrite], SplitResult]:
        """The item's pieces under the source's settings, each with its index units and its mapped metadata. With an
        approved AI step the split asks the model in a worker thread, on the run's client and ceiling, and only for
        pieces whose text has no questions yet."""
        settings = split_settings(self.settings_of(s))
        if not ai_steps_on(settings):
            result = split(doc, settings)
        else:
            with ai_run(self.ai_clients, who.tenant_id, ceiling=self.settings_of(s).ai_ceiling) as run:
                if run.client is None:
                    run.notes.add("AI steps are on, but this stack has no models-service to ask.")
                    result = split(doc, settings.model_copy(update={"approval": IngestApproval()}))
                else:
                    known = await self._known_questions(who.tenant_id, item_id)
                    drafted = {str(detail_of(d).get("sectionDigest")) for d in await self._drafts(who, item_id)}
                    result = await asyncio.to_thread(
                        split,
                        doc,
                        settings,
                        model=run.client,
                        known_questions=known,
                        known_sections=drafted,
                    )
                    run.notes.update(n for n in result.notes if "stopped" in n)
        return pieces(who.tenant_id, item_id, version, title, result, self._metadata(s, doc.source.fields)), result

    async def _drafts(self, who: Who, item_id: str) -> list[ChangeRow]:
        """The item's FAQ drafts that still stand (a superseded one was replaced by a newer draft of its section)."""
        return [d for d in await self.store.drafts(who.tenant_id, item_id) if d.status != "superseded"]

    async def _settle_drafts(self, who: Who, s: SourceRow, item_id: str, rows: list[PieceWrite], faq: SplitFaq) -> None:
        """After a split: its new pairs wait for review; a section whose text changed supersedes its pending drafts
        and marks its approved ones source_changed for a second look; every approved pair whose quote is still in a
        live piece is searchable again as a unit of that piece."""
        if not faq["sections"] and not faq["pairs"]:
            return
        now = datetime.now(UTC)
        live = set(faq["sections"])
        for d in await self._drafts(who, item_id):
            detail = detail_of(d)
            if detail.get("sectionDigest") in live or d.status == "rejected":
                continue
            if d.status == "pending" and await self.store.update_change(who.tenant_id, d.id, {"status": "superseded"}):
                continue
            # Whatever it read above: an approval made since is due the second look too.
            await self.store.update_change(who.tenant_id, d.id, {"status": "source_changed"})
        rows_by_index = {r["position"]: r for r in rows}
        drafts: list[DraftWrite] = [
            {
                "id": new_id("chg"),
                "item_id": item_id,
                "source_id": str(s.id),
                "title": rows_by_index[p.chunk_index]["title"],
                "section": " > ".join(p.section_path)[:400],
                "from_version": rows_by_index[p.chunk_index]["version"],
                "to_version": rows_by_index[p.chunk_index]["version"],
                "before": "",
                "after": f"Q: {p.question}\nA: {p.answer}",
                "changed_by": "FAQ drafts",
                "changed_at": now,
                "origin": "faq",
                "status": "pending",
                "detail": {
                    "question": p.question,
                    "answer": p.answer,
                    "quote": p.quote,
                    "sectionDigest": p.section_digest,
                    "sectionPath": [*p.section_path],
                },
            }
            for p in faq["pairs"]
        ]
        await self.store.add_drafts(who.tenant_id, drafts)
        await self._faq_units(who, item_id)

    async def _faq_units(self, who: Who, item_id: str) -> int:
        """The item's approved pairs (and those whose source changed) as units of the live piece holding each quote,
        which search returns and cites; the number made. A pair whose quote is no longer in any piece makes none."""
        live = await self.store.chunks(who.tenant_id, item_id)
        units: list[FaqUnitWrite] = []
        for d in await self._drafts(who, item_id):
            if d.status not in ("approved", "source_changed"):
                continue
            detail = detail_of(d)
            quote = " ".join(str(detail.get("quote") or "").split()).lower()
            holder = next((c for c in live if quote and quote in " ".join(c.text.split()).lower()), None)
            if holder is None:
                continue
            heading = " ".join(p for p in (str(d.title), holder.section) if p)
            units.append(
                {
                    "id": new_id("unt"),
                    "chunk_id": holder.id,
                    "item_id": item_id,
                    "kind": "faq",
                    "position": FAQ_POSITION + len(units),
                    "heading": heading[:800],
                    "text": str(detail.get("question") or ""),
                }
            )
        await self.store.replace_faq_units(who.tenant_id, item_id, units)
        return len(units)

    async def decide_drafts(
        self, who: Who, ids: list[str], *, decision: str, edit: dict[str, str] | None = None, reason: str | None = None
    ) -> list[ChangeView]:
        """Approve, reject or edit FAQ drafts and held versions, each by itself and by the knowledge owner of its
        source. An approved pair is searchable at once (embedded with the rest of the tenant's units); an edit keeps it
        waiting for review. When some are refused the others stay decided, and the 409 names both."""
        found = {
            c.id: c
            for c in await self.store.changes(who.tenant_id, ids=ids)
            if c.origin == "faq" or "held" in detail_of(c)
        }
        if missing := [i for i in ids if i not in found]:
            raise NotFound(f"No FAQ draft or held change {missing[0]}.")
        written: list[ChangeRow] = []
        refused: dict[str, ApiError] = {}
        try:
            for change_id, change in ((i, found[i]) for i in dict.fromkeys(ids)):
                try:
                    if await self._decide_one(who, change, decision=decision, edit=edit, reason=reason):
                        written.append(change)
                except ApiError as e:
                    refused[change_id] = e
        finally:
            # What was decided is saved, so its pairs are searchable whatever became of the others.
            for item_id in sorted({str(d.item_id) for d in written if d.origin == "faq"}):
                await self._faq_units(who, item_id)
            if written:
                await self.embed_now(who.tenant_id)
        if refused:
            raise _not_all_decided(decision, [i for i in dict.fromkeys(ids) if i not in refused], refused)
        decided = {c["id"]: c for c in await self._changes_out(who, await self.store.changes(who.tenant_id, ids=ids))}
        return [decided[i] for i in ids]

    async def _decide_one(
        self, who: Who, d: ChangeRow, *, decision: str, edit: dict[str, str] | None, reason: str | None
    ) -> bool:
        """Records one decision or edit; False when the change was already decided the same way, so a call sent again
        writes nothing. A change decided the other way, or whose document changed since, is refused."""
        await self._changeable_source(who, str(d.source_id))
        if d.status not in DECIDABLE:
            return _decided_before(d.status, decision)
        values: ChangeChanges = {"decided_by": who.email, "decided_at": datetime.now(UTC)}
        if decision == "edit":
            if d.origin == "sync":
                raise Conflict("A synced version is approved or rejected, not edited.", code="draft_decided")
            detail: dict[str, JsonValue] = {**detail_of(d), **(edit or {})}
            values = {"detail": detail, "after": f"Q: {detail['question']}\nA: {detail['answer']}"}
        else:
            values["decision_reason"] = reason.strip() or None if reason else None
            values["status"] = "approved" if decision == "approve" else "rejected"
        if d.origin == "sync" and decision == "approve":
            if await self._apply_held(who, d, values):
                return True
            # Another decision was first, or the document moved on and nothing was indexed: the change is closed.
            values["status"] = "superseded"
            await self.store.update_change(who.tenant_id, d.id, values)
        elif await self.store.update_change(who.tenant_id, d.id, values):
            if d.origin == "sync":
                await self._drop_address(who, d)
            return True
        [now] = await self.store.changes(who.tenant_id, ids=[d.id])
        return _decided_before(now.status, decision)

    async def _known_questions(self, tenant: str, item_id: str) -> dict[str, list[str]]:
        """The questions the item's live pieces have, by piece_digest of their text: a piece split again with the same
        text keeps them, and the model is not asked again."""
        texts = {c.id: c.text for c in await self.store.chunks(tenant, item_id)}
        known: dict[str, list[str]] = {}
        for u in await self.store.units(tenant, item_id):
            if u.kind == "question" and u.chunk_id in texts:
                known.setdefault(piece_digest(texts[u.chunk_id]), []).append(u.text)
        return known

    def _metadata(self, s: SourceRow, fields: Mapping[str, JsonValue] | None) -> dict[str, str]:
        """The details the passages of a split carry (`passage_details`). What they take from the source is read
        again where they are written."""
        source = SourceAsSaved(s.settings, str(s.owner), str(s.collection), str(s.sensitivity))
        return passage_details(source, fields)

    async def _is_own_file(self, who: Who, existing: ItemRow, digest: str) -> bool:
        """Whether `digest` is that of the file the item's current version was built from. While a newer file is
        waited for or has failed, the item holds that file's digest and the version row holds its own."""
        if existing.current_file_id == "":
            return False
        if existing.status not in NEWEST_NOT_INDEXED:
            return existing.digest == digest
        rows = await self.store.versions(who.tenant_id, existing.id)
        return any(v.status == "current" and v.digest == digest for v in rows)

    async def _reindex(
        self,
        who: Who,
        s: SourceRow,
        existing: ItemRow,
        *,
        name: str,
        found: Stored,
        doc: ParsedDocument,
        read_with: str,
        readers: dict[str, str] | None = None,
        title_given: str | None = None,
        lines: list[str] | None = None,
        late: bool = False,
        extra: ItemFetched | None = None,
    ) -> Settled:
        """The same content split again from its stored reading under its current version: no new version, no change
        row, and the file's bytes are not read again."""
        error: tuple[str, str] | None = None
        warning: str | None = None
        title, pages = item_title(s, name, doc, title_given), doc.source.page_count
        settings = self.settings_of(s)
        with stages.stage("splitting"):
            chunks, result = await self._chunks(who, s, doc, item_id=existing.id, version=existing.version, title=title)
        drawing = not chunks and _drawing(doc)
        if chunks or drawing:
            warning = _unread(doc, drawing=drawing)
        else:
            error = _empty(doc)
        if error and existing.status in NEWEST_NOT_INDEXED and existing.chunk_count:
            # Writing no pieces would withdraw the ones that answer now.
            failed = await self._failed(who, s, existing, name=name, found=found, error=error, late=late)
            return replace(failed, set_aside=True)
        values: ItemChanges = {
            # A fetched item read again keeps its new markers and address, as a new version would.
            **(extra or {}),
            "file_id": found.file_id,
            "digest": found.digest,
            "mime": found.mime,
            "size": found.size,
            "title": title,
            "page_count": pages,
            "status": "failed" if error else "indexed",
            "error_class": error[0] if error else None,
            "error": error[1] if error else None,
            "warning": None if error else warning,
            "chunk_count": len(chunks),
            "read_with": read_with,
            "page_readers": readers,
            "lines": lines,
            "indexed_with": self.key_of(s),
            "content_digest": None if error else _text_digest(doc, split_settings(settings), found.digest),
            "processed_at": datetime.now(UTC),
        }
        if existing.duplicate_of == SKIPPED_COPY:
            values["duplicate_of"] = None
        waiting = "reading" if existing.status == "reading" else None
        try:
            await self.store.reindex(
                who.tenant_id, existing.id, values, chunks, source_id=s.id, version=existing.version,
                only_if=waiting, late=late and waiting is not None,
            )  # fmt: skip
        except ItemSettled:
            # Set aside, so the caller takes no hold in Files for a source that may be gone.
            return replace(settled_row(existing, {}, unchanged=True), set_aside=True)
        if existing.status in NEWEST_NOT_INDEXED:
            # Its newest file is the one that answers again. A rebuild of an indexed item reads no newer file.
            await self.store.close_changes(who.tenant_id, existing.id)
        if existing.answering_file_id not in (existing.file_id, found.file_id):
            await self._let_go_unused(who, s, [existing.answering_file_id])
        await self._settle_drafts(who, s, existing.id, chunks, _faq_of(result))
        if not error:
            await self._write_card(
                who, s, existing.id, version=existing.version, digest=values["content_digest"], title=title,
                chunks=chunks,
            )  # fmt: skip
        return await self._duplicates(who, s, settled_row(existing, values), retired=existing.retired_at is not None)

    @staticmethod
    def titled_by_placeholder(s: SourceRow, item: ItemRow, name: str) -> bool:
        """Whether an indexed file was titled by a placeholder ("(anonymous)") rather than its file name, so the next
        sync splits it again from its stored reading and its citations name the file. A file whose own name reads like
        a placeholder ("Untitled", "Microsoft Word - x.pdf") is already titled by that name and is left as it is."""
        return (
            s.type == "file"
            and item.status == "indexed"
            and placeholder_title(item.title)
            and item.title != PurePosixPath(name).name
        )

    def built_under_other_settings(self, s: SourceRow, item: ItemRow, *, reread: bool = True) -> bool:
        """Whether an indexed item's pieces were split, or its file read, under settings the source no longer has.
        An item indexed before items recorded their settings was split with its kind's defaults of the time, which
        are not today's once table rows are a default. `reread` False leaves out a file read under another OCR mode."""
        return bool(self.stale_items(s, [item], reread=reread))

    def to_read_again(self, s: SourceRow, item: ItemRow) -> bool:
        """Whether an indexed item with a file to read again holds an older reader's text and its source's `readAgain`
        is on, the one gate every sync and rebuild asks: reading costs money, so it never starts unasked. Kept apart
        from `built_under_other_settings`, which is what a page says of the source's settings."""
        return (
            item.status == "indexed"
            and bool(item.file_id)
            and older_reader(item.read_with, item.path, item.mime)
            and self.settings_of(s).parsing.read_again
        )

    def stale_items(self, s: SourceRow, items: Iterable[ItemRow], *, reread: bool = True) -> list[ItemRow]:
        """The indexed `items` built under other settings than the source has (`built_under_other_settings`), with the
        source's settings and key worked out once: the schedule asks this of every item of every source each pass. With
        `reread` False only the split counts (its recorded key, or the legacy one, against the current key): a file read
        under another OCR mode is left for a save or a sync, since the schedule would otherwise read every file of
        every tenant again when the environment's OCR mode changes."""
        settings, key = self.settings_of(s), self.key_of(s)
        legacy = legacy_key(kind_of(s), ocr=self.ocr)
        stale: list[ItemRow] = []
        for item in items:
            if item.status != "indexed" and not (item.status == "skipped" and item.indexed_with == READ_AGAIN):
                continue
            read_ocr = (item.read_with or "").split(":")
            other_ocr = reread and s.type != "tool" and len(read_ocr) > 1 and read_ocr[1] != settings.parsing.ocr
            if (item.indexed_with or legacy) != key or other_ocr:
                stale.append(item)
        return stale

    def split_elsewhere(self, s: SourceRow, keys: Iterable[str | None]) -> bool:
        """Whether any of `keys`, the settings keys documents of the source were split under, is not the one it has
        now: `stale_items` with `reread` False, for a caller that has the keys and not the documents."""
        key, legacy = self.key_of(s), legacy_key(kind_of(s), ocr=self.ocr)
        return any((was or legacy) != key for was in keys)

    async def split_keys(self, tenant: str) -> dict[str, set[str | None]]:
        return await self.store.split_keys(tenant, read_again=READ_AGAIN)

    async def _read_file(
        self,
        who: Who,
        s: SourceRow,
        existing: ItemRow | None,
        *,
        name: str,
        found: Stored,
        rebuild: bool,
        origin: Origin | None = None,
        settle: bool = False,
        run: str | None = None,
    ) -> Settled:
        """One file of a source from its reading: indexed when the reading is ready, marked reading while
        documents-service reads it in the background (or is out of reach), failed with the reader's reason. A file
        source's item is keyed by its name; a fetched item gives its `origin` (the system's id, title and marker).
        `settle` reads the reading as it is and asks for it only when nobody has, since asking for a failed reading
        reads the file again, and an outcome it reads moves the counts of the run that left the item reading. `run` is
        the run reading it, kept on an item left reading."""
        origin = origin or Origin(name, title_sent(s, name))
        if self.readings is None:
            return await self._failed(
                who, s, existing, name=name, found=found, error=NO_READER, origin=origin, late=settle
            )
        try:
            ocr = self.settings_of(s).parsing.ocr
            team = source_team(s)
            with stages.stage("reading"):
                raw = (
                    await self.readings.reading_now(who.tenant_id, team, found.file_id, ocr=ocr, pictures=s.sensitivity)
                    if settle
                    else None
                )
                if raw is None or raw.get("status") == "none" or never_read_again(raw):
                    raw = await self.readings.reading(
                        who.tenant_id, team, found.file_id, ocr=ocr, pictures=s.sensitivity
                    )
            answer = ReadingAnswer.model_validate(todays(raw) if settle else raw)
        except (DocumentsRefused, ValidationError) as e:
            if isinstance(e, ValidationError):
                # documents-service sent a reading this build does not know, such as during an upgrade.
                _log_unusable(found.file_id, e)
                failed = (
                    "parse",
                    f"The file's reading could not be used. {READ_AGAIN_BY} If it fails again, ask an admin.",
                )
            else:
                failed = ("parse", e.message)
            return await self._failed(
                who, s, existing, name=name, found=found, error=failed, origin=origin, late=settle
            )
        except ServiceUnreachable:
            # The owner's rule: a sync waits for documents-service while it is down; the item stays queued.
            return await self._mark_reading(who, s, existing, name=name, found=found, origin=origin, run=run)
        status = answer.status
        if status in READING_PENDING:
            return await self._mark_reading(who, s, existing, name=name, found=found, origin=origin, run=run)
        if status != "done":
            failed = _reading_failed(answer)
            return await self._failed(
                who, s, existing, name=name, found=found, error=failed, origin=origin, late=settle
            )
        # A fetched item's fields (from its fetch, or kept on it for a rebuild) feed the metadata mapping.
        kept_fields = {k: str(v) for k, v in existing.fields.items()} if existing and existing.fields else None
        fields = origin.extra.get("fields") or kept_fields
        with stages.stage("cleaning"):
            doc, lines = cleaned_reading(answer, self.settings_of(s).cleaning, repeats_of(s), fields=fields)
        # Another file than the one indexed is judged now that its own title is read.
        if existing is None or existing.status in NEWEST_NOT_INDEXED or existing.digest != found.digest:
            why = await self._left_out(who, s, name, found, item_title(s, name, doc, origin.title))
            if why is not None:
                return Settled(existing.id if existing else "", name, EXCLUDED, found.digest, error=why)
        # A version is split again only from its own file. Anything else is the next version, so a first success
        # after a failed read is version 1.
        if existing is not None and (rebuild or existing.status in NEWEST_NOT_INDEXED):
            rebuild = await self._is_own_file(who, existing, found.digest)
        if rebuild and existing is not None:
            settled = await self._reindex(
                who, s, existing, name=name, found=found, doc=doc, read_with=read_with(answer),
                readers=page_readers(answer), title_given=origin.title, lines=lines, late=settle, extra=origin.extra,
            )  # fmt: skip
        else:
            fetched: ItemFetched = {**origin.extra, "lines": lines}
            settled = await self._index(
                who, s, existing, file_id=found.file_id, name=name, mime=found.mime, doc=doc, size=found.size,
                digest=found.digest, read_with=read_with(answer), readers=page_readers(answer), path=origin.path,
                extra=fetched,
                title_given=origin.title, allowed=origin.allowed, late=settle,
            )  # fmt: skip
            if settled.set_aside and not settle and existing is not None:
                now = await self._approved_since(who, existing, found.digest)
                if now is not None:
                    # Its source is not asked for this file again. Each round takes another decision by a person.
                    done = await self._read_file(
                        who, s, now, name=name, found=found, rebuild=False, origin=origin, run=run
                    )
                    if not done.set_aside:
                        await self._let_go_unused(who, s, [now.file_id])
                    return done
        if not settled.set_aside:
            await self._keep_rendition(who, s, existing, settled.id, answer.renditionId)
        return settled

    async def _left_out(self, who: Who, s: SourceRow, name: str, found: Stored, title: str) -> str | None:
        """Why the source's rules leave out a file now that its title is read; None when they take it in, and always for
        an app's or a website's item, judged by its own title before it is fetched."""
        rules = self.settings_of(s).rules
        if s.type == "tool" or not has_title_rule(rules):
            return None
        if found.uploaded_at is None:
            # A reading that ended late comes with no date, and a rule may ask for one.
            with contextlib.suppress(FileMissing, FileNotScanned):
                found = await self.files.describe(who.tenant_id, source_team(s), found.file_id)
        at = found.uploaded_at or datetime.now(UTC)
        return ruled_out(rules, ItemFacts(path=name, title=name, mime=found.mime, modified=at, size=found.size), title)

    async def _approved_since(self, who: Who, read: ItemRow, digest: str) -> ItemRow | None:
        """The item at the version made since it was `read`, when that version is not of the file being indexed
        (`digest`); None when there is none. A sync holds its source, so only a decision on an earlier file or an
        earlier file's late reading can come in between, and the file being indexed is the newest."""
        now = next(iter(await self.store.items(who.tenant_id, item_id=read.id)), None)
        return now if now is not None and now.version != read.version and now.digest != digest else None

    async def _reading_shown(self, who: Who, s: SourceRow, file_id: str) -> dict[str, JsonValue]:
        """The file's reading for a look at a document, never asked for. documents-service keeps a reading under the
        sensitivity its pictures were sent at, so once the source's changed there is none under the new one until the
        file is next read: the document still answers from the earlier one, which is the one to show. Raises as
        `Readings.reading_now` does."""
        assert self.readings is not None
        ocr = self.settings_of(s).parsing.ocr
        first: dict[str, JsonValue] | None = None
        for level in (s.sensitivity, *(x for x in SENSITIVITIES if x != s.sensitivity)):
            answer = await self.readings.reading_now(who.tenant_id, source_team(s), file_id, ocr=ocr, pictures=level)
            if answer.get("status") == "done":
                return answer
            first = first or answer
        assert first is not None
        return first

    async def _keep_rendition(
        self, who: Who, s: SourceRow, existing: ItemRow | None, item_id: str, rendition_id: str | None
    ) -> None:
        """Holds a Files reference on the PDF the item's file was drawn into, as the source, and lets go of the one
        it showed before; a PDF Files no longer has, or has not cleared, is not named, and one Files cannot be asked
        about is tried again later."""
        before = existing.rendition_id if existing is not None else None
        if rendition_id == before:
            return
        if rendition_id is not None:
            try:
                await self.files.use(
                    who.tenant_id, source_team(s), rendition_id, source_id=s.id, source_name=s.name
                )  # fmt: skip
            except (FileMissing, FileNotScanned):
                rendition_id = None
            except ServiceUnavailable:
                # The document is indexed all the same. Split again by the next sync or rebuild, it takes the PDF then.
                logger.warning("kb_picture_deferred", source=s.id, item=item_id)
                await self.store.update_item(who.tenant_id, item_id, {"indexed_with": READ_AGAIN})
                return
        await self.store.update_item(who.tenant_id, item_id, {"rendition_id": rendition_id})
        if before is not None:
            await self._let_go_unused(who, s, [before])

    async def _let_go_unused(self, who: Who, s: SourceRow, file_ids: Iterable[str | None]) -> None:
        """Releases the files (and the PDFs they were drawn into) among `file_ids` that no item or file of the source
        still uses; Files keeps a released snapshot or drawing for its retention days, then deletes it."""
        left = await self.store.items(who.tenant_id, source_ids=[str(s.id)])
        row = await self.store.sources(who.tenant_id, [str(s.id)])
        held = {f for i in left for f in (i.file_id, i.answering_file_id, i.rendition_id) if f}
        held |= set(row[0].file_ids) if row else set()
        await self._let_go(who, s, {f for f in file_ids if f and f not in held})

    async def _mark_reading(
        self,
        who: Who,
        s: SourceRow,
        existing: ItemRow | None,
        *,
        name: str,
        found: Stored,
        origin: Origin,
        run: str | None = None,
    ) -> Settled:
        """The item waits for its reading; an indexed version keeps answering until the new one is indexed. It keeps
        `run`, the run that counts it as reading; with none (the schedule looking again) the run kept before stays."""
        if existing is not None:
            values: ItemChanges = {
                "status": "reading",
                "digest": found.digest,
                "file_id": found.file_id,
                "mime": found.mime,
                "size": found.size,
                "error_class": None,
                "error": None,
            }
            if run is not None:
                values["reading_run"] = run
            await self._keep_answering(who, existing, values)
            await self.store.update_item(who.tenant_id, existing.id, values)
            return settled_row(existing, values)
        item = self._placeholder(who, s, name, found, origin)
        item["reading_run"] = run
        await self.store.add_item(who.tenant_id, item)
        return settled_new(item)

    async def _keep_answering(self, who: Who, existing: ItemRow, values: ItemChanges) -> None:
        """Before `values` mark an item as waiting for, or failed on, a newer file: what answers now is recorded."""
        if existing.status not in ("indexed", "skipped"):
            return
        # A version that names no file stays so: the item's file is not the one that answers.
        if existing.current_file_id != "":
            await self.store.keep_current_version(
                who.tenant_id, existing.id, version=existing.version, file_id=existing.file_id, digest=existing.digest
            )
        if existing.status == "skipped":
            values["duplicate_of"] = SKIPPED_COPY

    async def _failed(
        self,
        who: Who,
        s: SourceRow,
        existing: ItemRow | None,
        *,
        name: str,
        found: Stored,
        error: tuple[str, str],
        origin: Origin | None = None,
        late: bool = False,
    ) -> Settled:
        """`late` is a reading that ended after the run that left the item reading: that run counts it failed."""
        if existing is not None:
            values: ItemChanges = {"status": "failed", "error_class": error[0], "error": error[1],
                                   "digest": found.digest, "file_id": found.file_id}  # fmt: skip
            # `processed_at` is when the version that answers was indexed, which orders the copies of one text, so a
            # newer file that failed does not move it while an earlier version answers.
            if not existing.chunk_count:
                values["processed_at"] = datetime.now(UTC)
            waiting = "reading" if existing.status == "reading" else None
            settling = late and waiting is not None
            await self._keep_answering(who, existing, values)
            if not await self.store.update_item(who.tenant_id, existing.id, values, only_if=waiting, late=settling):
                return settled_row(existing, {}, unchanged=True)
            return settled_row(existing, values)
        item = self._placeholder(who, s, name, found, origin or Origin(name, title_sent(s, name)))
        item["status"] = "failed"
        item["error_class"], item["error"], item["processed_at"] = error[0], error[1], datetime.now(UTC)
        await self.store.add_item(who.tenant_id, item)
        return settled_new(item)

    def _placeholder(self, who: Who, s: SourceRow, name: str, found: Stored, origin: Origin) -> ItemWrite:
        """An item with no version yet: its first indexed version is 1."""
        return {
            "tenant_id": who.tenant_id, "id": new_id("itm"), "source_id": s.id, "path": origin.path,
            "title": origin.title or name, "mime": found.mime, "size": found.size, "file_id": found.file_id,
            "digest": found.digest, "version": 0, "status": "reading", "chunk_count": 0, "owner": s.owner,
            "created_at": datetime.now(UTC), **origin.extra,
        }  # fmt: skip

    async def queue_reading(
        self, who: Who, file_id: str, *, redescribed: tuple[str, str] | None = None, event_key: str = ""
    ) -> int:
        """Queues the job that indexes the documents waiting on this file (`finish_reading`), after its event; the
        number of documents a job now holds, 0 when none waits. A job already queued or running for the file is left
        as it is: a document it leaves waiting is found by the knowledge schedule."""
        waiting = await self._read_for(who, file_id, redescribed)
        if not waiting:
            return 0
        job = ReadingJob.after(file_id, redescribed, event_key)
        queued = await self.queue_readings(who, [job.key], again=redescribed is None)
        return len(waiting) if job.key in (*queued.added, *queued.open) else 0

    async def queue_readings(self, who: Who, keys: Sequence[str], *, again: bool = True) -> QueuedKeys:
        """Queues the reading jobs of `keys` in the caller's team. The documents of a job whose worker was lost too
        often are failed with the reason, since another try would stop the next worker too."""
        assert who.team_id is not None
        queued = await self.store.queue_keys(
            who.tenant_id, who.team_id, kind=READING_JOB, keys=keys, jobs=self.jobs, again=again
        )
        for key in queued.lost:
            await self.fail_reading(who, ReadingJob.of(key))
        if queued.added:
            self._claim_now()
        return queued

    async def fail_reading(self, who: Who, job: ReadingJob) -> None:
        """Fails the documents still waiting on the job's file, which was read and could not be indexed. A job for a
        page described later fails none: its documents already answer from the text they were indexed with."""
        if job.redescribed is not None:
            return
        for item, source in await self._read_for(who, job.file_id, None):
            found = Stored(item.file_id, item.path, item.mime, item.size, item.digest, False)
            await self._failed(who, source, item, name=item.path, found=found, error=NOT_INDEXED, late=True)

    async def _read_for(
        self, who: Who, file_id: str, redescribed: tuple[str, str] | None
    ) -> list[tuple[ItemRow, SourceRow]]:
        """The documents this file's finished reading is for, each with its source: those waiting on it and, with
        `redescribed`, those indexed from the reading it names."""
        statuses = ("reading", "indexed") if redescribed else ("reading",)
        items = await self.store.reading_items(who.tenant_id, file_id=file_id, statuses=statuses)
        if not items:
            return []
        found = await self.store.sources(who.tenant_id, sorted({str(i.source_id) for i in items}))
        sources = {str(s.id): s for s in found}
        return [
            (i, s)
            for i in items
            if (s := sources.get(str(i.source_id))) is not None
            and (i.status != "indexed" or (redescribed is not None and _read_under(i, s, *redescribed)))
        ]

    async def finish_reading(self, who: Who, file_id: str, *, redescribed: tuple[str, str] | None = None) -> int:
        """Indexes, or fails with the reader's reason, the source items waiting on this file's reading, once
        documents-service has finished it: the work of the job its event or the knowledge schedule queues
        (`queue_reading`); the number of items it settled. The reading is read as it is, never asked for again. With
        `redescribed` (the reader version and settings key of a reading a retry described more of) the items already
        indexed from that reading are indexed again, so the new page reaches search; an item whose text did not change
        (the same event delivered twice) settles nothing."""
        settled = 0
        for item, source in await self._read_for(who, file_id, redescribed):
            found = Stored(item.file_id, item.path, item.mime, item.size, item.digest, False)
            # A fetched item keeps the system's id as its key and its own title; a file's title comes from its reading.
            origin = Origin(item.path, item.title) if source.type == "tool" else None
            # An indexed item reads as a new version only when its text changed, so the same event twice keeps it.
            # A run of its own for the model calls this reading makes; its spend and what its AI steps say are added
            # to the run that left it reading.
            with ai_run(self.ai_clients, who.tenant_id, ceiling=self.settings_of(source).ai_ceiling, fresh=True) as run:
                done = await self._read_file(
                    who, source, item, name=item.path, found=found, rebuild=False, origin=origin, settle=True
                )
                # Another job indexed the document while this one read it: what this page adds goes on that version.
                # Each round takes another save of the document, so it ends.
                while redescribed and done.set_aside and (now := await self._moved_on(who, item)) is not None:
                    item = now  # noqa: PLW2901 - the same document, as it stands
                    done = await self._read_file(
                        who, source, item, name=item.path, found=found, rebuild=False, origin=origin, settle=True
                    )
            # An item its run did not leave reading keeps no run: it was read by the one under way when it was indexed.
            counted = item.reading_run or await self.store.run_under_way(who.tenant_id, source.id, item.processed_at)
            if counted:
                said = [f"{done.title}, read after the run: {line}" for line in run.said()]
                await self.store.add_to_run(who.tenant_id, source.id, counted, run.spend(), log=said)
            if done.status == EXCLUDED:
                if await self.store.leave_out(who.tenant_id, item.id, f"{item.path}: {done.error}"):
                    settled += 1
                continue
            if done.status != "reading" and not (item.status == "indexed" and done.unchanged):
                settled += 1
                if done.status == "indexed":
                    with contextlib.suppress(NotFound):  # deleted since, with the version just indexed
                        await self.save_addresses(who, str(source.id))
                    # No sync ran: the source's last sync and its failures stay as its runs left them.
                    await self.store.activate(who.tenant_id, str(source.id))
                    await self.embed_now(who.tenant_id)
                    _, by_source = await self._joined(who.tenant_id)
                    await self.store.refreshed(who.tenant_id, by_source.get(str(source.id), []))
        return settled

    async def _moved_on(self, who: Who, read: ItemRow) -> ItemRow | None:
        """The item at the version made since it was `read`, while it is still of the same file; None otherwise."""
        now = next(iter(await self.store.items(who.tenant_id, item_id=read.id)), None)
        return now if now is not None and now.version != read.version and now.file_id == read.file_id else None

    async def _index(
        self,
        who: Who,
        s: SourceRow,
        existing: ItemRow | None,
        *,
        file_id: str,
        name: str,
        mime: str,
        digest: str,
        doc: ParsedDocument,
        size: int,
        read_with: str | None = None,
        readers: dict[str, str] | None = None,
        path: str | None = None,
        extra: ItemFetched | None = None,
        title_given: str | None = None,
        allowed: list[str] | None = None,
        late: bool = False,
    ) -> Settled:
        """The item's next version from its reading's document (`doc`): every file and every fetched item is read by
        documents-service, never here. `path` keys the document in its source (a file's name, or the system's id for
        a fetched item), `extra` adds a fetched item's marker, parent and address, and `title_given` is the system's
        own title for it."""
        now = datetime.now(UTC)
        cleaned = _text_digest(doc, split_settings(self.settings_of(s)), digest)
        if (
            existing is not None
            and existing.status == "indexed"
            and existing.content_digest == cleaned
            and not self.built_under_other_settings(s, existing)
        ):
            # The same text after cleaning (a page with no change signal, served with a new timestamp or token): no new
            # version. It keeps the snapshot just read and its markers, so the next run compares against them.
            if not late:
                # Read late, an indexed item's file is the one that answers, not the newest: its change still waits.
                await self.store.close_changes(who.tenant_id, existing.id)
            kept: ItemChanges = {
                "file_id": file_id, "digest": digest, "size": size, "page_readers": readers, "read_with": read_with,
            }  # fmt: skip
            fetched = extra or {}
            if "fields" in fetched and fetched["fields"] != existing.fields:
                kept["fields"] = fetched["fields"]
            if "marker" in fetched:
                kept["marker"] = fetched["marker"]
            if "tag" in fetched:
                kept["tag"] = fetched["tag"]
            if "gone_count" in fetched:
                kept["gone_count"] = fetched["gone_count"]
            if not await self.store.update_item(who.tenant_id, existing.id, kept, version=existing.version):
                # A version approved since this read keeps its own file.
                return replace(settled_row(existing, {}, unchanged=True), set_aside=True)
            if existing.current_file_id == "":
                # The newest file holds the text that answers, so it is the one to cite again.
                await self.store.keep_current_version(
                    who.tenant_id, existing.id, version=existing.version, file_id=file_id, digest=digest
                )
            return settled_row(existing, kept, unchanged=True)
        # A changed text a base feeding this source reviews before it answers.
        reviewed = (
            existing is not None
            and bool(existing.version or existing.chunk_count)
            and existing.content_digest != cleaned
            and (await self.sync_rules(who.tenant_id, str(s.id)))["changes"] == "review"
        )
        if reviewed and existing is not None and await self._offered(who, existing, cleaned):
            # Before the split, whose model steps are paid for: nothing of it would be kept.
            await self.store.close_changes(who.tenant_id, existing.id, but=cleaned)
            return await self._put_back(who, s, existing, late=late)
        item_id = existing.id if existing else new_id("itm")
        version = (existing.version + 1) if existing else 1
        chunks: list[PieceWrite] = []
        error: tuple[str, str] | None = None
        warning: str | None = None
        settings = self.settings_of(s)
        title, pages = item_title(s, name, doc, title_given), doc.source.page_count
        with stages.stage("splitting"):
            chunks, result = await self._chunks(who, s, doc, item_id=item_id, version=version, title=title)
        drawing = not chunks and _drawing(doc)
        if chunks or drawing:
            warning = _unread(doc, drawing=drawing)
        else:
            error = _empty(doc)
        if error and existing is not None and existing.chunk_count:
            # index_version would withdraw the pieces that answer now.
            found = Stored(file_id, name, mime, size, digest, False)
            failed = await self._failed(who, s, existing, name=name, found=found, error=error, late=late)
            return replace(failed, set_aside=True)
        item: ItemWrite = {
            "tenant_id": who.tenant_id,
            "id": item_id,
            "source_id": s.id,
            "path": path or name,
            "title": title,
            "mime": mime,
            "size": size,
            "file_id": file_id,
            "digest": digest,
            "version": version,
            "status": "failed" if error else "indexed",
            "error_class": error[0] if error else None,
            "error": error[1] if error else None,
            "warning": None if error else warning,
            "page_count": pages,
            "chunk_count": len(chunks),
            "owner": s.owner,
            "created_at": existing.created_at if existing else now,
            "processed_at": now,
            "read_with": read_with,
            "page_readers": readers,
            "indexed_with": None if error else self.key_of(s),
            "content_digest": None if error else _text_digest(doc, split_settings(settings), digest),
            "duplicate_of": None,
            **(extra or {}),
        }
        version_row: VersionWrite = {
            "tenant_id": who.tenant_id,
            "item_id": item_id,
            "version": version,
            "file_id": file_id,
            "digest": digest,
            "status": "current",
            "allowed": allowed,
            "created_by": who.email,
            "created_at": now,
        }
        change = None
        # An item that was only waiting for its first reading has nothing to compare. One stored as version 0 with
        # pieces answering has.
        if existing is not None and (existing.version > 0 or existing.chunk_count):
            before = await self.store.chunks(who.tenant_id, item_id)
            change = _change(who, s, item, existing.version, before, chunks, now)
        if reviewed and change is not None and existing is not None and not error:
            built = HeldVersion(item=item, version=version_row, chunks=chunks, faq=_faq_of(result))
            return await self._hold(who, s, existing, built, change, late=late)
        # An item waiting on its reading is written only while it still waits: of two workers settling one reading,
        # the second writes nothing.
        waiting = "reading" if existing is not None and existing.status == "reading" else None
        try:
            await self.store.index_version(
                who.tenant_id, item, version_row, chunks, new=existing is None, change=change, only_if=waiting,
                late=late and waiting is not None,
            )  # fmt: skip
        except ItemSettled:
            # Another worker settled it, or a version was approved since this read: that one stands, with its picture.
            # `_read_file` indexes a newer file again, on that version. Or the document was deleted, with its source.
            if existing is None:
                raise
            return replace(settled_row(existing, {}, unchanged=True), set_aside=True)
        if existing is not None:
            await self.store.close_changes(who.tenant_id, item_id)
        if existing is not None and existing.answering_file_id not in (existing.file_id, file_id):
            # The version that answered while this one was read is replaced now.
            await self._let_go_unused(who, s, [existing.answering_file_id])
        await self._settle_drafts(who, s, item_id, chunks, _faq_of(result))
        if not error:
            await self._write_card(
                who, s, item_id, version=version, digest=item["content_digest"], title=title, chunks=chunks
            )
        retired = existing is not None and existing.retired_at is not None
        return await self._duplicates(who, s, settled_new(item), retired=retired)

    async def _write_card(
        self,
        who: Who,
        s: SourceRow,
        item_id: str,
        *,
        version: int,
        digest: str | None,
        title: str,
        chunks: list[PieceWrite],
    ) -> None:
        """The version's document card, written by the model on the run's client and ceiling under the source's approved
        card step; nothing is asked for a source whose card step is off or not approved. A card that cannot be written
        leaves the document indexed without one, and the run's log counts it with the reason. A card already written for
        the same text (`digest`) stays, so a rebuild or a version that changes no words does not pay for it again. Its
        claims follow their pieces: a split that replaced the piece a claim names (a table's text, withdrawn for its
        rows) changes no word of the document, so the card stays and each claim is tied to the live piece that holds its
        quote."""
        settings = split_settings(self.settings_of(s))
        if not card_on(settings) or not chunks:
            return
        if digest is not None:
            async with isolation.request_transaction():
                held = await self.store.card(who.tenant_id, item_id)
            if held is not None and held.content_digest == digest:
                async with isolation.request_transaction():
                    live = [(c.id, c.page, c.text) for c in await self.store.chunks(who.tenant_id, item_id)]
                if (claims := repointed(held.claims, live)) is not None:
                    if len(claims) < len(held.claims):
                        card_lost_claims()
                    kept: CardWrite = {
                        "type": held.type,
                        "author": held.author,
                        "doc_date": held.doc_date,
                        "summary": held.summary,
                        "claims": claims,
                    }
                    await self.store.put_card(
                        who.tenant_id, s.team_id, item_id, version=held.version, digest=digest, card=kept
                    )
                return
        with ai_run(self.ai_clients, who.tenant_id, ceiling=self.settings_of(s).ai_ceiling) as run:
            if run.client is None:
                return
            ask = on_step(run.client, CARD_STEP)
            try:
                card = await asyncio.to_thread(
                    write_card, ask, title, chunks, alias=settings.model, limits=self.card_limits
                )
            except CardNotWritten as e:
                run.cards_missed[str(e)] = run.cards_missed.get(str(e), 0) + 1
                return
        async with isolation.request_transaction():
            live = [(c.id, c.page, c.text) for c in await self.store.chunks(who.tenant_id, item_id)]
        card.claims = on_stored_pieces(card.claims, live)
        stored: CardWrite = {
            "type": card.type,
            "author": card.author,
            "doc_date": card.date,
            "summary": card.summary,
            "claims": [{"text": c.text, "pieceId": c.piece_id, "page": c.page, "quote": c.quote} for c in card.claims],
        }
        await self.store.put_card(who.tenant_id, s.team_id, item_id, version=version, digest=digest, card=stored)

    async def _offered(self, who: Who, existing: ItemRow, digest: str) -> bool:
        """Whether a change to this content (`digest`) already waits for a decision on the item, or was rejected."""
        return await self.store.sync_change_of(who.tenant_id, existing.id, digest, ("pending", "rejected"))

    async def _hold(
        self, who: Who, s: SourceRow, existing: ItemRow, built: HeldVersion, change: ChangeWrite, *, late: bool
    ) -> Settled:
        """A changed version a base feeding this source reviews: kept in Changes as a pending change with the version
        built, while search keeps serving the current one. Approving it indexes the version as built. The caller asks
        `_offered` first, so the same content is not held twice. A version approved since `existing` was read leaves
        nothing held: the change would start from a version that no longer answers, and could not be approved."""
        digest = str(built["item"].get("content_digest"))
        detail: dict[str, JsonValue] = {"digest": digest, "held": _json_safe(built)}
        # Written with the drafts' insert: one change row, waiting for a decision.
        draft: DraftWrite = {
            "id": change["id"],
            "item_id": change["item_id"],
            "source_id": change["source_id"],
            "title": change["title"],
            "section": change["section"],
            "from_version": change["from_version"],
            "to_version": change["to_version"],
            "before": change["before"],
            "after": change["after"],
            "changed_by": change["changed_by"],
            "changed_at": change["changed_at"],
            "status": "pending",
            "detail": detail,
        }
        if not await self.store.hold_change(who.tenant_id, draft):
            return replace(settled_row(existing, {}, unchanged=True), set_aside=True)
        return replace(await self._put_back(who, s, existing, late=late), waiting=True)

    async def _put_back(self, who: Who, s: SourceRow, existing: ItemRow, *, late: bool) -> Settled:
        """The item of a held change is left as it was before the newer file was waited for: the status, file and
        digest of the version that answers. `late` is as for `_failed`."""
        unchanged = replace(settled_row(existing, {}, unchanged=True), set_aside=True)
        if existing.status not in NEWEST_NOT_INDEXED or not (existing.version or existing.chunk_count):
            return unchanged
        rows = await self.store.versions(who.tenant_id, existing.id)
        current = next((v for v in rows if v.status == "current"), None)
        # A document left waiting with no version row has no earlier file to go back to. It keeps the newest one,
        # and a row naming no file records that this is not the file that answers.
        file_id = existing.current_file_id or existing.file_id
        skipped = existing.duplicate_of == SKIPPED_COPY
        values: ItemChanges = {
            "status": "skipped" if skipped else "indexed",
            "file_id": file_id,
            "digest": current.digest if current and existing.current_file_id else existing.digest,
            "error_class": None,
            "error": None,
        }
        if skipped:
            values["duplicate_of"] = None
        with contextlib.suppress(FileMissing, FileNotScanned):
            found = await self.files.describe(who.tenant_id, source_team(s), file_id)
            values["mime"], values["size"] = found.mime, found.size
        waiting = existing.status == "reading"
        async with isolation.request_transaction():
            if not await self.store.update_item(
                who.tenant_id, existing.id, values, only_if=existing.status, late=late and waiting
            ):
                return unchanged
            if current is None:
                await self.store.keep_current_version(
                    who.tenant_id, existing.id, version=existing.version, file_id="", digest=""
                )
        return replace(settled_row(existing, values, unchanged=True), set_aside=True)

    @rerun_as_victim
    async def _index_held(
        self, tenant: str, change_id: str, decided: ChangeChanges, held: HeldVersion, now: ItemRow, *,
        newer: ItemChanges | None,
    ) -> bool:  # fmt: skip
        """The one transaction of `_apply_held`; False when another decision was first."""
        async with isolation.request_transaction():
            # First: a second decision waits on this row and then finds it decided, before anything is indexed.
            if not await self.store.update_change(tenant, change_id, decided):
                return False
            await self.store.index_version(
                tenant, held["item"], held["version"], held["chunks"], new=False, change=None, only_if=now.status,
                only_file=now.file_id,
            )  # fmt: skip
            if newer is not None:
                await self.store.update_item(tenant, now.id, newer)
            return True

    async def _apply_held(self, who: Who, change: ChangeRow, decided: ChangeChanges) -> bool:
        """Indexes the version a held change carries, as a sync would have when it found it, and records the approval
        (`decided`) in the same transaction; False when the document moved on since (its version is no longer the one
        the change started from) or another decision was first, and nothing is written."""
        held = HELD_VERSION.validate_python(_from_json_safe(detail_of(change)["held"]))
        while True:
            now = next(iter(await self.store.items(who.tenant_id, item_id=change.item_id)), None)
            if now is None or now.version != change.from_version:
                return False
            # A newer file being read, or that failed, stays the item's newest: its source is not asked for it again.
            newer: ItemChanges | None = None
            if now.status in NEWEST_NOT_INDEXED and now.file_id != held["item"]["file_id"]:
                newer = {
                    "status": now.status, "file_id": now.file_id, "digest": now.digest, "mime": now.mime,
                    "size": now.size, "error_class": now.error_class, "error": now.error,
                }  # fmt: skip
            try:
                if not await self._index_held(who.tenant_id, change.id, decided, held, now, newer=newer):
                    return False
                break
            except ItemSettled:
                # A sync took a newer file, or settled one, since the item was read: nothing was written, so look again.
                continue
        s = next(iter(await self.store.sources(who.tenant_id, [change.source_id])), None)
        if s is None:
            return True  # deleted since, with the version just approved
        faq = held.get("faq")
        if faq and faq["sections"]:
            await self._settle_drafts(who, s, now.id, held["chunks"], faq)
        else:
            await self._faq_units(who, now.id)
        try:
            await self._let_go_unused(who, s, [now.answering_file_id])
            await self._keep_rendition(who, s, now, now.id, await self._rendition_of(who, s, held["item"]["file_id"]))
        except ValidationError as e:
            # The approval stands. The next sync reads the file again, or says why it cannot be read.
            _log_unusable(held["item"]["file_id"], e)
            await self.store.update_item(who.tenant_id, now.id, {"indexed_with": READ_AGAIN})
        with contextlib.suppress(NotFound):  # deleted since, with the version just approved
            await self.save_addresses(who, str(s.id))
        return True

    async def _rendition_of(self, who: Who, s: SourceRow, file_id: str) -> str | None:
        """The PDF an approved version's file was drawn into, from its stored reading; None with no reading now.
        Raises ValidationError for a reading this build cannot use."""
        if self.readings is None:
            return None
        try:
            answer = await self._reading_shown(who, s, file_id)
        except (DocumentsRefused, ServiceUnreachable):
            return None
        return ReadingAnswer.model_validate(answer).renditionId if answer.get("status") == "done" else None

    async def _duplicates(self, who: Who, s: SourceRow, item: Settled, *, retired: bool = False) -> Settled:
        """A source set to skip copies keeps out an item whose cleaned text other indexed items already hold, when
        every base that reads this one also reads one of them, so no base loses the text; it says which hold it. A
        `retired` item answers nothing, so nothing is left out for it. Flagged (the default) writes nothing: which
        copy answers is decided at each search (`scope.last_copy`), so it stays right when a copy goes."""
        digest = item.content_digest
        if retired or item.status != "indexed" or not digest or self.settings_of(s).cleaning.duplicates != "skip":
            return item
        same = await self.store.same_content(who.tenant_id, item.id, digest)
        if not same:
            return item
        readers = await self.store.bases_reading(who.tenant_id, [s.id, *(d.source_id for d in same)])
        if not readers[s.id] <= set().union(*(readers[d.source_id] for d in same)):
            return item
        names = ", ".join(sorted(d.title for d in same))
        skipped: ItemChanges = {"status": "skipped", "warning": f"Not indexed: the same text is already in {names}."}
        await self.store.update_item(who.tenant_id, item.id, skipped)
        return replace(item, status="skipped")

    async def hold_with_copies(self, who: Who, kept: Iterable[ItemRow]) -> None:
        """Holds the documents and the copies `free_copies` writes for them, first in the transaction of the change."""
        held: set[str] = set()
        for i in kept:
            copies = await self.store.copies_of(who.tenant_id, str(i.id), i.content_digest)
            held |= {str(i.id), *(str(copy.id) for copy in copies)}
        await self.store.hold(who.tenant_id, sorted(held))

    async def free_copies(self, who: Who, kept: ItemRow) -> tuple[bool, list[str]]:
        """After `kept` is retired or marked outdated: the documents left out of search for it answer again from
        their own pieces, and one never indexed because `kept` held its text (a skipped copy has no pieces) is marked
        to be read again, unless another live document still holds the text for every base that reads it. Writes
        only, so the caller keeps them in the transaction of its change. Whether `kept` says it is the copy kept,
        which is no longer so, and the sources whose rebuild reads the marked copies."""
        tenant = who.tenant_id
        copies = await self.store.copies_of(tenant, str(kept.id), kept.content_digest)
        to_rebuild: list[str] = []
        for copy in copies:
            waiting = copy.duplicate_of == SKIPPED_COPY  # skipped, then given a newer file that is not read yet
            if copy.status != "skipped" and not waiting:
                await self.store.update_item(tenant, str(copy.id), {"duplicate_of": None, "warning": None})
                continue
            if not (waiting or copy.file_id):
                continue  # nothing of it is held to read from: its next fetch reads it
            same = await self.store.same_content(tenant, str(copy.id), str(kept.content_digest))
            readers = await self.store.bases_reading(tenant, [copy.source_id, *(d.source_id for d in same)])
            if same and readers[copy.source_id] <= set().union(*(readers[d.source_id] for d in same)):
                continue
            if waiting:
                # It holds the pieces it was skipped with, so they answer until the newer file is read.
                await self.store.update_item(tenant, str(copy.id), {"duplicate_of": None, "warning": None})
                continue
            await self.store.update_item(tenant, str(copy.id), {"indexed_with": READ_AGAIN})
            to_rebuild.append(copy.source_id)
        return bool(copies) and (kept.warning or "").startswith(KEPT_NOTE), to_rebuild

    # ── Retrieval ────────────────────────────────────────────────────────

    async def readable_bases(self, who: Who) -> list[BaseRow]:
        """Every base of the tenant for a service, which checks its callers' grants itself; for a person, those of
        their team and those no team owns."""
        if who.caller is not None and who.caller.kind == "service":
            return await self.store.bases(who.tenant_id)
        return await self.store.team_bases(who.tenant_id, who.team_id)

    async def search(
        self,
        who: Who,
        kb_ids: list[str],
        question: str,
        *,
        limit: int | None = None,
        asked: Narrowed | None = None,
        deadline_ms: int | None = None,
    ) -> Json:
        """Passages for `question` across `kb_ids` in the caller's tenant, best first, by the bases' own retrieval
        settings; empty when nothing reaches the threshold, with `noAnswer` true when none of them answers. Unknown ids
        are refused, never silently searched as empty, and a base a person may not read is unknown to them; a retired
        base is skipped, so an agent that still names it answers from its other bases. `limit`, when given, caps the
        pieces below what the bases allow, and `deadline_ms`, the caller's remaining wait, shortens the search's own."""
        tenant = who.tenant_id
        readable = {b.id: b for b in await self.readable_bases(who)}
        retired = await self.store.retired(tenant, [k for k in kb_ids if k not in readable])
        if missing := [k for k in kb_ids if k not in readable and k not in retired]:
            raise NotFound(f"No knowledge base with id {missing[0]}.")
        live = [k for k in dict.fromkeys(kb_ids) if k in readable]
        multi_base.check_count(live)
        within_s = self.search_wait_s if deadline_ms is None else min(self.search_wait_s, deadline_ms / 1000)
        found = await self._retrieve(
            tenant, [readable[k] for k in live], question, limit=limit, asked=asked, within_s=within_s
        )
        out = found_out(found).model_dump(by_alias=True, exclude_unset=True)
        answers: dict[str, Answer] = {k: settings_of(readable[k])["answer"] for k in live}
        out["answers"] = answers
        return out

    async def _retrieve(
        self,
        tenant: str,
        bases: list[BaseRow],
        question: str,
        *,
        limit: int | None = None,
        asked: Narrowed | None = None,
        within_s: float | None = None,
        explain: bool = False,
    ) -> Found:
        """The one search every caller goes through: the question rewritten when a base asks, the lanes, then the best
        fused pieces reranked when a base asks. `within_s` is set for a caller that is waiting (the search route): the
        whole search, rerank included, ends inside it and scores twice the piece limit; without it the rerank has its
        own wait and a larger pool. A step that fails leaves the search as it was and says why. `explain` also
        finds what matched and was left out."""
        how = dataclasses.replace(search_settings(bases, limit=limit), explain=explain)
        if asked is not None:
            how = narrowed(how, asked)
        settings = [{**narrow.an_object(DEFAULT_RETRIEVAL, "retrieval"), **b.retrieval} for b in bases]
        steps = steps_for(settings, self.query_alias)
        deadline = asyncio.get_running_loop().time() + (self.search_wait_s if within_s is None else within_s)
        groups = multi_base.rewrite_groups(list(zip(bases, settings, strict=True)), self.query_alias)
        rewriting, reranking = StepSpend(), StepSpend()
        rewrite, questions = await self._rewritten(tenant, question, groups, deadline, rewriting)
        # A rerank judges one question: the rewritten one when every base was searched with it.
        sent = {questions.get(b.id, question) for b in bases}
        judged = sent.pop() if len(sent) == 1 else question
        scored = max(how.limit, RERANK_POOL) if within_s is None else 2 * how.limit
        # A reranked search is fused with a wider per-document cap and without the bases' limits: the reranker sees a
        # long document's later matches beside other documents' pieces, and the caps are applied to its order
        # (`_reranked`).
        pool = how.pool(scored) if steps.rerank_alias else how
        pool = dataclasses.replace(pool, questions=questions)
        found = await self.retriever.search(tenant, [b.id for b in bases], question, pool, deadline=deadline)
        found = await self._with_trust(tenant, dataclasses.replace(found, rewrite=rewrite))
        if steps.rerank_alias is not None:
            by = None if within_s is None else deadline - RERANK_MARGIN_S
            found = await self._reranked(tenant, found, judged, steps.rerank_alias, how, by=by, spend=reranking)
            if found.rerank is not None and found.rerank["ran"]:
                found.rerank["limits"] = "query" if within_s is None else "agent"
        left = left_out(found.left, found.passages) if explain else ()
        found = dataclasses.replace(
            found, no_answer=none_answers(found, how), left=left,
            rewrite_cost=rewriting.out(), rerank_cost=reranking.out(),
        )  # fmt: skip
        await usage.record(self.store, tenant, [p.item_id for p in found.passages])
        if not found.passages and not found.cut_short():
            from . import questions  # noqa: PLC0415 - questions.py builds on this module

            await questions.unanswered(self, tenant, bases, question)
        return found

    async def _with_trust(self, tenant: str, found: Found) -> Found:
        """Each passage with its document's trust, read now from its source's settings."""
        ids = list(dict.fromkeys(p.item_id for p in (*found.passages, *found.over)))
        if not ids:
            return found
        places = await self.store.item_places(tenant, ids)
        trusts = {i.id: Trust.model_validate((i.settings or {}).get("trust") or {}) for i in places}
        levels = {i.id: level_of(trusts[i.id], ItemPlace(i.path, i.title)) for i in places}

        def told(passages: list[Passage]) -> list[Passage]:
            return [dataclasses.replace(p, trust=levels.get(p.item_id, "normal")) for p in passages]

        return dataclasses.replace(found, passages=told(found.passages), over=told(found.over))

    async def _rewritten(
        self,
        tenant: str,
        question: str,
        groups: list[tuple[str, str, list[str]]],
        deadline: float,
        spend: StepSpend,
    ) -> tuple[RewriteTrace | None, dict[str, str]]:
        """The question rewritten once for each instruction the bases give, at most three a call, side by side inside
        the same wait; (the trace, the rewritten question by base id)."""
        if not groups:
            return None, {}
        started = time.monotonic()

        async def one(alias: str, instruction: str) -> tuple[str | None, str | None]:
            try:
                if self.query_model is None:
                    raise QueryStepFailed("no_query_model")
                async with asyncio.timeout_at(deadline):
                    said = await self.query_model.rewrite(
                        question, instruction, alias=alias, tenant=tenant, deadline=deadline, spend=spend
                    )
            except QueryStepFailed as e:
                return None, e.reason
            except TimeoutError:
                return None, "timeout"
            return said, None

        asked = groups[: multi_base.REWRITES_PER_CALL]
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(one(alias, instruction)) for alias, instruction, _ in asked]
        done = [t.result() for t in tasks]
        questions = {kb_id: said for (_, _, ids), (said, _) in zip(asked, done, strict=True) if said for kb_id in ids}
        rewrite: RewriteTrace = {"asked": question, "rewritten": next((said for said, _ in done if said), None)}
        why = next((why for _, why in done if why), "too_many_rewrites" if len(groups) > len(asked) else None)
        if why:
            rewrite["skipped"] = why
        rewrite["ms"] = ms_since(started)
        return rewrite, questions

    async def _scores(
        self,
        tenant: str,
        question: str,
        texts: list[str],
        alias: str,
        *,
        deadline: float | None = None,
        spend: StepSpend | None = None,
    ) -> list[float | None]:
        """The rerank score of each text, asking the model only for texts this question and model have not scored: the
        same question over the same piece keeps its score, so the order cannot move between asks. None for a text the
        model's reply left out, which is not a score of 0. `deadline` is the time on the event loop's clock the rerank
        stops waiting."""
        if self.query_model is None:
            raise QueryStepFailed("no_query_model")
        q = hashlib.sha256(question.encode()).hexdigest()
        # The key uses the alias name until models-service exposes the model an alias resolves to, so repointing an
        # alias to another model reuses its old scores.
        # A score belongs to the alias, the prompt and the length read that made it: a changed one must not reuse it.
        scorer = f"{alias}:{hashlib.sha256(f'{RERANK_CHARS}:{RERANK_SYSTEM}'.encode()).hexdigest()[:12]}"
        digests = [hashlib.sha256(t.encode()).hexdigest() for t in texts]
        have = await self.store.cached_scores(tenant, q, scorer, list(dict.fromkeys(digests)))
        missing = list(dict.fromkeys(d for d in digests if d not in have))
        if missing:
            first = dict(zip(digests, texts, strict=True))
            asked = await self.query_model.scores(
                question, [first[d] for d in missing], alias=alias, tenant=tenant, deadline=deadline, spend=spend
            )
            fresh = {d: v for d, v in zip(missing, asked, strict=True) if v is not None}
            # A piece the reply left out is stored with no score, so a later ask scores it; this ask has none for it.
            await self.store.save_scores(tenant, q, scorer, fresh)
            have = {**have, **fresh}
        return [have.get(d) for d in digests]

    async def _reranked(
        self,
        tenant: str,
        found: Found,
        question: str,
        alias: str,
        how: Search,
        *,
        by: float | None = None,
        spend: StepSpend | None = None,
    ) -> Found:
        """The fused pieces in the order the reranker scores them, cut by `how`: the call's limit, and each base's own
        limits of its pieces and of one document's. A piece scored under its base's lowest rank score is dropped and
        counted in the trace, so it never fills a place, unless its text was longer than the model was shown; a piece
        the reranker's reply left out has no score and follows the scored ones. Among the pieces that answer, the more
        trusted come first (`by_trust`), before the cut. A piece under its base's own floors
        stays only when it is scored RESCUE_SCORE or more. When the reranker cannot answer, the pieces over the floors
        stand in the fused order, cut the same way, and nothing is dropped. `by` is the time on the event loop's clock a
        waiting caller's rerank ends; with none left, no call is made."""
        started = time.monotonic()
        pool = found.passages
        rerank: RerankTrace = {"ran": False, "model": alias, "scored": 0}
        left: list[LeftOut] = []
        passages = kept(found.over, how, left=left if how.explain else None)
        left += [LeftOut(p, "below_floor", how.under(p)) for p in pool if how.explain and not how.passes(p)]
        if pool:
            try:
                if self.query_model is None:
                    raise QueryStepFailed("no_query_model")
                now = asyncio.get_running_loop().time()
                deadline = now + self.rerank_wait_s if by is None else by
                if deadline <= now:
                    raise QueryStepFailed("timeout")
                async with asyncio.timeout_at(deadline):
                    scores = await self._scores(
                        tenant, question, [_judged_text(p) for p in pool], alias, deadline=deadline, spend=spend
                    )
                # Scores within one point are a tie (the model's decimals differ run to run for the same fit); a tie is
                # ordered by the fused score, then the piece id, so the same question returns the same first piece.
                judged = list(zip(pool, scores, strict=True))
                ranked = order_by_band([(p, s) for p, s in judged if s is not None], tie=self.rerank_tie)
                # A piece longer than the model was shown may hold its answer past the cut: its low score is of the
                # part read, so it keeps its place in the order and is never dropped for it.
                weak = {p.chunk_id for p, s in judged if not how.passes(p) and (s is None or s < RESCUE_SCORE)}
                ranked = [(p, s) for p, s in ranked if p.chunk_id not in weak]
                answering = [
                    dataclasses.replace(p, reranked=s)
                    for p, s in ranked
                    if s >= how.rule(p.kb_id).rerank_threshold or len(_judged_text(p)) > RERANK_CHARS
                ]
                unscored = [p for p, s in judged if s is None and p.chunk_id not in weak]
                left.clear()
                in_order = by_trust([*answering, *unscored])
                passages = kept(in_order, how, left=left if how.explain else None)
                stays = {p.chunk_id for p in answering}
                left += [
                    LeftOut(dataclasses.replace(p, reranked=s), "reranked_out")
                    for p, s in ranked
                    if how.explain and p.chunk_id not in stays
                ]
                left += [
                    LeftOut(dataclasses.replace(p, reranked=s), "below_floor", how.under(p))
                    for p, s in judged
                    if how.explain and p.chunk_id in weak
                ]
                rerank["ran"], rerank["scored"] = True, len(pool)
                rerank["dropped"] = len(ranked) - len(answering)
            except QueryStepFailed as e:
                rerank["skipped"] = e.reason
            except TimeoutError:
                rerank["skipped"] = "timeout"
        rerank["ms"] = ms_since(started)
        return dataclasses.replace(found, passages=passages, rerank=rerank, left=(*left, *found.left))

    async def query(
        self,
        who: Who,
        kb_id: str,
        question: str,
        *,
        asked: Narrowed | None = None,
        agent_limits: bool = False,
        also: Sequence[str] = (),
        trial: Trial | None = None,
    ) -> QueryView:
        """The query route and the console's Playground: the passages one knowledge base returns for a question, with
        each lane's score, which lanes ran, and the tokens each step cost. A base whose answer shape is
        answer_with_citations also gets an answer written from the passages (`_written`); when no model can write one,
        the passages come back as chunks with the reason in answerSkipped. `agent_limits` reranks as an agent's search
        does: twice the piece limit, inside the search's whole wait. `also` names further bases to search with it, each
        by its own settings; one the caller may not read is left out, as `answer_over` leaves it, and the first base's
        answer settings write the answer."""
        b = await self.store.base(who.tenant_id, kb_id)
        if b is None:
            raise NotFound("No knowledge base with that id.")
        if b.last_refreshed_at is None:
            raise Conflict("This knowledge base has not indexed anything yet; sync a source first.", code="not_indexed")
        if trial is not None:
            self._may_change(who, b.team_id, b.name, "edit", protection=b.protection)
            b = tried(b, trial)
        started = datetime.now(UTC)
        within_s = self.search_wait_s if agent_limits else None
        readable = {r.id: r for r in await self.readable_bases(who)} if also else {}
        further = [readable[k] for k in dict.fromkeys(also) if k in readable and k != b.id]
        found = await self._retrieve(
            who.tenant_id, [b, *further], question, asked=asked, within_s=within_s, explain=True
        )
        passages = found.passages
        sources = {s.id: s for s in await self.store.sources(who.tenant_id)}
        items = {i.id: i for i in await self.store.items(who.tenant_id)}

        def source_name(p: Passage) -> str:
            item = items.get(p.item_id)
            return sources[item.source_id].name if item and item.source_id in sources else ""

        retrieval_ms = int((datetime.now(UTC) - started).total_seconds() * 1000)
        read_by = await self._read_by(who, passages, items, sources)
        w = await self._answer_from(who.tenant_id, question, passages, b)
        answer, shape, synthesis_ms, skipped, declined = w.answer, w.shape, w.synthesis_ms, w.skipped, w.declined
        cites = set(cited_numbers(answer)) if shape == "answer_with_citations" and not declined else set[int]()
        out = found_out(found, answer=w.cost)
        parts = cast(FoundParts, out.model_dump(by_alias=True, exclude_unset=True, exclude={"no_answer"}))
        return {
            "id": new_id("qry"),
            "question": question,
            "matchers": [],
            "answer": answer,
            # A declined answer cites nothing: the pieces that matched did not support it.
            "citations": []
            if declined
            else [
                {
                    "n": n + 1,
                    "cited": n + 1 in cites,
                    "documentId": p.item_id,
                    "title": p.title,
                    "section": p.section,
                    **page_parts(p.page, p.page_end),
                    **piece_parts(p.position),
                    **cast(CitationParts, {"readBy": r} if (r := _reader_of(read_by, p)) else {}),
                    **trust_parts(p),
                    "version": f"v{p.version}",
                    "snippet": p.snippet,
                }
                for n, p in enumerate(passages)
            ],
            "chunks": [
                {
                    "chunkId": p.chunk_id or f"{p.item_id}:{n}",
                    "documentId": p.item_id,
                    "documentTitle": p.title,
                    "sourceName": source_name(p),
                    "score": p.score,
                    "lanes": p.lanes,
                    "location": _location(p.section, p.page, p.page_end),
                    "text": p.text,
                    "rejected": declined,
                    "cited": n + 1 in cites,
                    "version": f"v{p.version}",
                    **cast(ChunkView, {"readBy": r} if (r := _reader_of(read_by, p)) else {}),
                }
                for n, p in enumerate(passages)
            ],
            "leftOut": [left_view(entry) for entry in found.left],
            # A written answer says itself whether the passages held it; without one the search's own signal stands.
            **cast(FoundParts, {"noAnswer": True} if declined or (shape == "chunks" and found.no_answer) else {}),
            **parts,
            "retrievalMs": retrieval_ms,
            "synthesisMs": synthesis_ms,
            "shape": shape,
            **cast(FoundParts, {"answerSkipped": skipped} if skipped else {}),
        }

    async def _answer_from(self, tenant: str, question: str, passages: list[Passage], b: BaseRow) -> Written:
        """The answer to `question` from `passages` under base `b`'s answer settings and query model: the first
        passage's snippet for a chunks base, a written answer otherwise, declined with the base's message when it
        cites nothing the base allows, says the passages do not hold it, or names a subject no cited passage does."""
        rule = settings_of(b)["answer"]
        if not passages or rule["shape"] != "answer_with_citations":
            return Written(passages[0].snippet if passages else rule["noAnswerMessage"], "chunks", 0, None, False)
        alias = str(settings_of(b)["retrieval"].get("queryModel") or self.query_alias)
        synthesis, spend = time.monotonic(), StepSpend()
        try:
            written = await self._written(tenant, question, passages, alias, spend)
        except QueryStepFailed as e:
            # The passages are listed below; they are not the answer, so the answer says none was written.
            said = ANSWER_WORDS.get(e.reason, ANSWER_NOT_WRITTEN)
            return Written(said, "chunks", 0, e.reason, False, spend.out())
        used = [p for n, p in enumerate(passages, 1) if n in cited_numbers(written)]
        cited = [f"{p.title} {p.section} {p.text}" for p in used]
        absent = names_absent(question, cited, [p.title for p in used]) if rule["declineOtherSubjects"] and used else []
        # A subject no cited passage mentions is declined whatever the base's withhold setting or message.
        shape, took = "answer_with_citations", ms_since(synthesis)
        if absent or isinstance(written, NotFoundAnswer) or states_no_answer(written):
            return Written(rule["noAnswerMessage"] or NO_ANSWER, shape, took, None, True, spend.out())
        held = withheld(
            written,
            shape=rule["shape"],
            withhold_uncited=bool(rule["withholdUncited"]),
            no_answer_message=rule["noAnswerMessage"],
        )
        if held is None:
            return Written(written, shape, took, None, False, spend.out())
        said = ANSWER_NOT_TIED if held == NO_ANSWER else held
        return Written(said, shape, took, NOT_CITED, True, spend.out())

    async def answer_over(self, who: Who, kb_ids: list[str], question: str) -> Json:
        """One answer from several bases, for a risk project's Ask (its own base, then the team's corpus) and the Risk
        home's Ask (the corpus alone). The first base must be one the caller may read and not deleted, or the answer is
        refused as search refuses an unknown id, so a deleted project base never answers from the corpus alone. Each
        further base is read only when the caller may read it, and `read` lists the bases read, so a caller learns that
        one was left out without a second request. The first base's answer settings and query model write the answer,
        as the single-base query does; an answer citing a passage number the reply does not list is declined."""
        readable = {b.id: b for b in await self.readable_bases(who)}
        ids = list(dict.fromkeys(kb_ids))
        if ids[0] not in readable:
            raise NotFound(f"No knowledge base with id {ids[0]}.")
        bases = [readable[k] for k in ids if k in readable]
        started = time.monotonic()
        found = await self._retrieve(who.tenant_id, bases, question)
        passages = found.passages
        retrieval_ms = ms_since(started)
        w = await self._answer_from(who.tenant_id, question, passages, bases[0])
        answer, no_answer = w.answer, w.declined
        # A number past the listed passages points at nothing the person can check, so the answer is not shown.
        written = w.shape == "answer_with_citations"
        unlisted = written and any(n < 1 or n > len(passages) for n in cited_numbers(answer))
        if not passages or (unlisted and not no_answer):
            answer, no_answer = settings_of(bases[0])["answer"]["noAnswerMessage"] or NO_ANSWER, True
        cites = set(cited_numbers(answer)) if written else set[int]()
        # A declined answer cites nothing: the pieces that matched did not support it.
        citations: list[JsonValue] = []
        for n, p in enumerate([] if no_answer else passages, 1):
            cited: Json = {
                "n": n,
                "cited": n in cites,
                "kbId": p.kb_id,
                "documentId": p.item_id,
                "title": p.title,
                "section": p.section,
            }
            cited.update(cast(Json, page_parts(p.page, p.page_end)))
            if (piece := piece_parts(p.position).get("pieceNumber")) is not None:
                cited["pieceNumber"] = piece
            trusted = cast(Json, trust_parts(p))
            citations.append({**cited, **trusted, "version": f"v{p.version}", "snippet": p.snippet})
        return {
            "id": new_id("qry"),
            "question": question,
            "answer": answer,
            "read": [b.id for b in bases],
            "citations": citations,
            # A written answer says itself whether the passages held it; without one the search's own signal stands.
            **({"noAnswer": True} if no_answer or (not written and found.no_answer) else {}),
            "lanes": cast(Json, found.lanes_out()),
            "shape": w.shape,
            **({"answerSkipped": w.skipped} if w.skipped else {}),
            "retrievalMs": retrieval_ms,
            "synthesisMs": w.synthesis_ms,
        }

    async def _read_by(
        self, who: Who, passages: list[Passage], items: dict[str, ItemRow], sources: dict[str, SourceRow]
    ) -> dict[tuple[str, int], str]:
        """How each returned page was read (text, ocr or model), by (item, page): from what the item kept when it was
        indexed, or for an item indexed before it kept that, from documents-service's reading of its file once. A file
        with no reading at hand has no entry, and its citations say nothing about it."""
        out: dict[tuple[str, int], str] = {}
        asked: list[str] = []
        for item_id in dict.fromkeys(p.item_id for p in passages):
            kept = items[item_id].page_readers if item_id in items else None
            if kept is None:
                asked.append(item_id)
                continue
            for number, reader in kept.items():
                out[(item_id, int(number))] = reader
        if self.readings is None or not asked:
            return out

        async def read(item_id: str) -> tuple[str, dict[str, JsonValue] | None]:
            i = items.get(item_id)
            s = sources.get(i.source_id) if i else None
            if i is None or s is None or not i.answering_file_id:
                return item_id, None
            try:
                answer = await self._reading_shown(who, s, i.answering_file_id)
            except (DocumentsRefused, ServiceUnreachable):
                return item_id, None
            return item_id, answer

        # One reading per file, asked together: each is a call to documents-service.
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(read(n)) for n in asked]
        for item_id, answer in (t.result() for t in tasks):
            for page in json_list(answer.get("pages")) if answer else []:
                row = json_object(page)
                out[(item_id, narrow.field(row, "number", int, 0))] = str(row.get("source") or "text")
        return out

    async def _written(self, tenant: str, question: str, passages: list[Passage], alias: str, spend: StepSpend) -> str:
        """The answer a chat model writes from the passages, numbered as the citations are, so its [n] is citation n.
        Bounded by its own wait, longer than the search's: a model writes for seconds where retrieval takes
        milliseconds, and a slow one gives the passages back with the reason instead of holding the Playground."""
        if self.query_model is None:
            raise QueryStepFailed("no_query_model")
        try:
            deadline = asyncio.get_running_loop().time() + self.answer_wait_s
            async with asyncio.timeout_at(deadline):
                return await self.query_model.answer(
                    question, passages, alias=alias, tenant=tenant, deadline=deadline, spend=spend
                )
        except TimeoutError as e:
            raise QueryStepFailed("timeout") from e

    async def embedding_coverage(self, who: Who, kb_id: str) -> EmbeddingView | None:
        """How many of the base's units have a vector of the environment's model; None without one."""
        if self.embedder is None or self.vectors is None or not await self.vectors.ready():
            return None
        # Read with no model call: the model last heard from for this account, else the one its vectors were made by.
        width = self.embedder.width
        model = await current_model(self.vectors, self.embedder, who.tenant_id)
        embedded, total = await self.vectors.coverage(who.tenant_id, [kb_id], model=model, width=width)
        refusal = self.embedder.refused.get(who.tenant_id)
        return {"model": model, "width": width, "embedded": embedded, "units": total, "refusal": refusal}

    # ── Runs, source settings, refresh ───────────────────────────────────

    async def source_runs(self, who: Who, source_id: str, q: ListParams) -> ListPage:
        await self._source_row(who, source_id)
        page, runs = await self.store.run_page(who.tenant_id, source_id, q)
        page["data"] = [{**_run(r)} for r in runs]
        return page

    async def get_run(self, who: Who, run_id: str) -> RunView:
        found = await self.store.runs(who.tenant_id, run_id=run_id)
        if not found:
            raise NotFound("No sync run with that id.")
        return _run(found[0])

    async def update_source(self, who: Who, source_id: str, patch: SourcePatchInput) -> SourceRebuilt:
        s = await self._changeable_source(who, source_id)
        values: SourceChanges = {}
        if (name := patch.get("name")) is not None:
            if not str(name).strip():
                raise ValidationFailed("Give the source a name.")
            values["name"] = str(name).strip()
        if (sensitivity := patch.get("sensitivity")) is not None:
            if sensitivity not in SENSITIVITIES:
                raise ValidationFailed(f"Sensitivity is one of {', '.join(SENSITIVITIES)}.")
            values["sensitivity"] = sensitivity
        if (owner := patch.get("owner")) is not None:
            if not str(owner).strip():
                raise ValidationFailed("A source always has an owner.")
            values["owner"] = str(owner).strip()
        if (collection := patch.get("collection")) is not None:
            values["collection"] = collection
        if (tags := patch.get("tags")) is not None:
            values["tags"] = tags
        own_keys: Json | None = None
        if (own := patch.get("values")) is not None:
            own_keys = await self._values_changed(who, s, json_object(own))
            values["config"] = {**(s.config or {}), **own_keys}
        given = {k: v for k in SETTINGS_KEYS if (v := patch.get(k)) is not None}
        before = self.settings_of(s)
        if given:
            values["settings"] = wire(self._merged(before, given))
        after = s.model_copy(update=values)
        if values:
            entry = audit_entry(
                who, "knowledge.source.settings", "knowledge_source", source_id, s.name, s.model_dump(), values
            )
            if own_keys is None:
                await self.store.update_source(who.tenant_id, source_id, values, audit=entry)
            else:
                # Only its own keys, into the config as it is now: a sync that saved its place since the source was
                # read keeps it.
                mine, rest = own_keys, values.copy()
                del rest["config"]
                values["config"] = await self.store.change_config(
                    who.tenant_id, source_id, lambda now: {**now, **mine}, values=rest, audit=entry
                )
        rebuild = None
        if given and rebuild_for(before, self.settings_of(after)) != "none":
            if self.settings_of(after).cleaning.site_repeats and not before.cleaning.site_repeats:
                # Just turned on: the lines are counted now, from the pages as last read, so this rebuild drops them.
                after = await self.settle_repeats(who, source_id, rebuild=False)
            rebuild = await self.start_rebuild(who, after)
        return {**await self._shown(who, after), "rebuild": rebuild}

    async def _values_changed(self, who: Who, s: SourceRow, given: Json) -> Json:
        """A plugin source's own settings (a site's start, include and exclude rules, depth, pace), merged over the
        saved ones and checked against what its plugin declares, as a create checks them: the config keys this save
        owns, and nothing else of the config."""
        if s.type != "tool":
            raise ValidationFailed("Only a source read through an app has settings of its own.")
        cfg: Json = dict(s.config or {})
        merged = {**json_object(cfg.get("values")), **given}
        checked = await source_config(
            self.tools, who, {"plugin": cfg.get("plugin"), "source": cfg.get("source"), "values": merged}
        )
        # The hosts it waits on are those of the settings as they are now: a start address moved to a host no admin
        # has approved waits, and one moved off such a host no longer does.
        return {"values": checked["values"], "waitingHosts": checked["waitingHosts"]}

    async def decide_ai_steps(self, who: Who, source_id: str, *, approve: bool) -> SourceRebuilt:
        """The knowledge owner's approval of the source's AI steps as now chosen, or its revocation; the one audit log
        records it as a settings change, and a change in what the split asks the model rebuilds the pieces."""
        s = await self._changeable_source(who, source_id)
        before = self.settings_of(s)
        chosen = [step for step in before.ingest.strategies if step in AI_STEPS]
        if approve and not chosen:
            raise ValidationFailed("Turn on an AI step before approving it.")
        approval = IngestApproval(
            status="approved" if approve else "pending" if chosen else "not_needed",
            approved_steps=chosen if approve else [],
            requested_by=before.ingest.approval.requested_by,
            decided_by=who.email,
            decided_at=datetime.now(UTC).isoformat(),
        )
        after = before.model_copy(update={"ingest": before.ingest.model_copy(update={"approval": approval})})
        values: SourceChanges = {"settings": wire(after)}
        entry = audit_entry(
            who, "knowledge.source.settings", "knowledge_source", source_id, s.name, s.model_dump(), values
        )
        await self.store.update_source(who.tenant_id, source_id, values, audit=entry)
        changed = s.model_copy(update=values)
        after = self.settings_of(changed)
        rebuild = None
        newly_carded = card_on(after.ingest) and not card_on(before.ingest)
        if newly_carded or rebuild_for(before, after) != "none":
            rebuild = await self.start_rebuild(who, changed, cards=newly_carded)
        return {**await self._shown(who, changed), "rebuild": rebuild}

    def split_upgrade(self, s: SourceRow) -> SourceChanges | None:
        """What the schedule saves on a source to settle the table rows default on it (settings.kb_table_rows_default),
        once, in its marks in `config`. Rows are the default: a source on the steps before table rows moves to the steps
        with them. Any other source, on rows already, on other steps, or saved with none, is only marked, and the change
        has no `settings`: a person who later saves the old steps on it chose them, which an unmarked source could not
        tell from the old default. With the switch off, a source the schedule saw under the default moves back the same
        way, and one on other steps is only marked. A source never seen under the default stays unmarked while the
        switch is off, so the move to rows still reaches it when the switch is turned on. None once it is settled, and
        for a website's pages, whose help centre steps the default never changes."""
        if kind_of(s) == "web":
            return None
        now = self.settings_of(s)
        marks: Json = dict(s.config or {})
        steps = list(now.ingest.strategies)
        beside = [x for x in steps if x in ("card", "ai_clean")]
        plain = [x for x in steps if x not in beside]
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        if self.table_rows:
            # Each way is decided once; forward is skipped once either mark exists, so mixed switches settle.
            if TABLE_ROWS_MOVED in marks or TABLE_ROWS_REVERTED in marks:
                return None
            if plain != LEGACY_DOCUMENTS_SPLIT:
                return {"config": {**marks, TABLE_ROWS_MOVED: stamp}}
            moved, mark = list(FILE_SPLIT), TABLE_ROWS_MOVED
        else:
            if TABLE_ROWS_MOVED not in marks or TABLE_ROWS_REVERTED in marks:
                return None
            if plain != FILE_SPLIT:
                return {"config": {**marks, TABLE_ROWS_REVERTED: stamp}}
            moved, mark = list(LEGACY_DOCUMENTS_SPLIT), TABLE_ROWS_REVERTED
        settings = wire(self._merged(now, {"ingest": {"strategies": [*moved, *beside]}}))
        return {"settings": settings, "config": {**marks, mark: stamp}}

    async def upgrade_split(self, who: Who, s: SourceRow, *, rebuild: bool = True) -> RunView | None:
        """Saves what `split_upgrade` names (the settings change as the schedule's own entry in the audit log, and the
        marks in `config`), then, with `rebuild`, rebuilds the items split under other steps from their stored
        readings. The source's lease is held for the save and the source is read again under it: a running sync saves
        its config whole from the row it read and would erase a mark written beside it, so a source a run holds waits
        for the next pass. None when no run started: no item split under other steps keeps a file to rebuild from (one
        fetched before fetched content was kept is rebuilt at its next sync, so a run for it would end the same and
        start again), a run holds the source, or another server's pass has just queued a rebuild of the team."""
        tenant, source_id = who.tenant_id, str(s.id)
        lease = await self.take_lease(tenant, source_id)
        if lease is None:
            return None
        try:
            found = await self.store.sources(tenant, [source_id])
            if not found:
                return None
            s = found[0]
            if (values := self.split_upgrade(s)) is not None:
                if "settings" in values:
                    # The audit entry is the record a person reads, so it names the steps; the marks are not shown.
                    entry = audit_entry(
                        who, "knowledge.source.settings", "knowledge_source", source_id, s.name, s.model_dump(),
                        {"settings": values["settings"]}, actor=who.email,
                    )  # fmt: skip
                    await self.store.update_source(tenant, source_id, values, audit=entry)
                else:
                    await self.store.update_source(tenant, source_id, values)
                s = s.model_copy(update=values)
        finally:
            await lease.release()
        if not rebuild:
            return None
        items = await self.store.items(tenant, source_ids=[source_id])
        if not any(i.file_id for i in self.stale_items(s, items, reread=False)):
            return None
        try:
            return await self.start_rebuild(who, s, reread=False, alone=True)
        except TeamBusy:
            return None

    async def estimate_ai_steps(self, who: Who, source_id: str) -> AiEstimateView:
        """The chosen AI steps' calls and tokens, from a preview split of up to ESTIMATE_SAMPLE indexed items with a
        model that answers nothing (no call is made), scaled to every indexed item of the source."""
        s = await self._source_row(who, source_id)
        settings = split_settings(self.settings_of(s))
        steps = [step for step in settings.strategies if step in AI_STEPS]
        indexed = [i for i in await self.store.items(who.tenant_id, source_ids=[source_id]) if i.status == "indexed"]
        sample = indexed[:ESTIMATE_SAMPLE]
        counter = CountingModel()
        read = 0
        for item in sample if steps else []:
            doc = await self._stored_document(who, s, item)
            if doc is not None:
                result = await asyncio.to_thread(split, doc, settings, model=counter, preview=True)
                read += 1
                if "card" in steps:  # one card call per document, on its pieces up to the card's character limit
                    counter.calls += 1
                    counter.input_tokens += min(sum(len(c.text) for c in result.chunks), self.card_limits.chars) // 4
        scale = len(indexed) / read if read else 0.0
        return {
            "steps": steps,
            "model": settings.model,
            "sampledItems": read,
            "totalItems": len(indexed),
            "calls": round(counter.calls * scale),
            "inputTokens": round(counter.input_tokens * scale),
            "outputTokens": {
                "low": round(counter.calls * scale * OUTPUT_LOW),
                "high": round(counter.calls * scale * OUTPUT_HIGH),
            },
            "basis": (
                f"A split of {read} of {len(indexed)} indexed items, scaled to all; one call per piece"
                f"{AI_CLEAN_CALLS if 'ai_clean' in steps else ''}, input counted "
                f"from the prompts at about four characters a token, output {OUTPUT_LOW} to {OUTPUT_HIGH} tokens a "
                "call. A sync asks again only for pieces whose text changed. The price per token is the alias's at "
                "models-service and is not included."
            ),
        }

    async def _stored_document(self, who: Who, s: SourceRow, item: ItemRow) -> ParsedDocument | None:
        """The item's document as its last split read it, from documents-service's kept reading; None when there is
        no reading to read now."""
        if self.readings is None or not item.file_id:
            return None
        try:
            answer = ReadingAnswer.model_validate(await self._reading_shown(who, s, item.file_id))
        except (DocumentsRefused, ServiceUnreachable):
            return None
        except ValidationError as e:
            _log_unusable(item.file_id, e)
            return None
        if answer.status != "done":
            return None
        fields = {k: str(v) for k, v in item.fields.items()} if item.fields else None
        return cleaned_reading(answer, self.settings_of(s).cleaning, repeats_of(s), fields=fields)[0]

    async def tombstones(self, who: Who, source_id: str) -> list[Tombstone]:
        """The addresses removed after answering gone twice, with when and why; the next sync leaves them out."""
        s = await self._source_row(who, source_id)
        marks = json_object(json_object(s.config).get("tombstones"))
        return [
            Tombstone(id=k, at=narrow.field(mark, "at", str), reason=narrow.field(mark, "reason", str))
            for k, mark in ((k, json_object(v)) for k, v in sorted(marks.items()))
        ]

    async def lift_tombstones(self, who: Who, source_id: str, ids: list[str]) -> list[Tombstone]:
        """Lets the next sync take those addresses in again, if the source still lists them."""
        s = await self._changeable_source(who, source_id)
        cfg: Json = dict(s.config or {})
        marks = dict(narrow.an_object(cfg.get("tombstones") or {}, "tombstones"))
        if missing := [i for i in ids if i not in marks]:
            raise NotFound(f"No tombstone for {missing[0]}.")

        def lifted(now: Json) -> Json:
            held = narrow.an_object(now.get("tombstones") or {}, "tombstones")
            return {**now, "tombstones": {k: v for k, v in held.items() if k not in ids}}

        # Taken out of the removed addresses as they are now, so one a sync removed meanwhile stays removed.
        await self.store.change_config(who.tenant_id, source_id, lifted)
        return await self.tombstones(who, source_id)

    def _merged(self, current: SourceSettings, given: dict[str, JsonValue]) -> SourceSettings:
        try:
            return merged(current, given, table_rows=self.table_rows)
        except InvalidSettings as e:
            raise ValidationFailed(str(e), code="invalid_settings") from e

    async def preview_split(
        self,
        who: Who,
        source_id: str,
        item_id: str,
        given: Json,
        *,
        page: int | None = None,
        ai_cleaning: bool = False,
    ) -> SplitPreviewView:
        """One document split as its source is saved and as it would be with `given` (its cleaning and its split)
        saved, from its kept reading, with its text cleaned that way (`page` of a paged file). No model is asked unless
        `ai_cleaning`, which runs AI cleaning on this document where the settings have it on, approved or not, within
        the source's ceiling. Nothing is stored or queued."""
        async with isolation.request_transaction():
            s = await self._changeable_source(who, source_id)
            i = next(iter(await self.store.items(who.tenant_id, item_id=item_id)), None)
            if i is None or i.source_id != s.id:
                raise NotFound("No item with that id.")
            before = self.settings_of(s)
            after = self._merged(before, given)
            repeats = repeats_of(s)
            if after.cleaning.site_repeats and not before.cleaning.site_repeats:
                # A save that turns it on counts the lines first.
                repeats = await self.lines_repeated(who, source_id)
        if self.readings is None or not i.answering_file_id:
            raise Conflict(NO_READING_KEPT, code="no_reading")
        try:
            raw = await self._reading_shown(who, s, i.answering_file_id)
        except DocumentsRefused as e:
            raise Conflict(NO_READING_KEPT, code="no_reading") from e
        if raw.get("status") in READING_PENDING:
            raise Conflict("This document is still being read; try again when the reading ends.", code="reading")
        if raw.get("status") != "done":
            raise Conflict(NO_READING_KEPT, code="no_reading")
        fields = {k: str(v) for k, v in i.fields.items()} if i.fields else None
        asks = ai_cleaning and "ai_clean" in after.ingest.strategies
        # A long document takes seconds to split, and other requests are answered meanwhile.
        try:
            with ai_run(self.ai_clients if asks else None, who.tenant_id, ceiling=after.ai_ceiling, fresh=True) as run:
                if asks and run.client is None:
                    raise Conflict("This stack has no models-service to ask.", code="no_models")
                return await asyncio.to_thread(
                    compare_splits,
                    raw,
                    (before, repeats_of(s)),
                    (after, repeats),
                    item=i,
                    fields=fields,
                    page=page,
                    model=run.client,
                )
        except ValidationError as e:
            _log_unusable(i.answering_file_id, e)
            raise Conflict(NO_READING_KEPT, code="no_reading") from e

    async def set_paused(self, who: Who, source_id: str, *, paused: bool) -> SourceView:
        s = await self._changeable_source(who, source_id)
        status = "paused" if paused else "active"
        await self.store.update_source(who.tenant_id, source_id, {"status": status})
        return await self._shown(who, s.model_copy(update={"status": status}))

    async def detach(self, who: Who, kb_id: str, source_id: str) -> BaseView:
        b = await self._changeable(who, kb_id)
        await self.store.detach(who.tenant_id, kb_id, source_id)
        by_kb, _ = await self._joined(who.tenant_id)
        return self._base(
            b, by_kb.get(kb_id, []), await self._counts(who.tenant_id), named=await self._owner_names(who, [b.owner])
        )

    async def refresh(self, who: Who, kb_id: str, *, retry: bool = False) -> tuple[list[RunView], list[SkippedSource]]:
        """Queues a sync of every source the knowledge base reads that can sync now (the knowledge base's owner keeps
        what it serves current, whoever owns each source) and answers their runs, `queued`, and the sources skipped,
        each with the reason; `retry` rebuilds only the failed documents."""
        await self._changeable(who, kb_id)
        by_kb, _ = await self._joined(who.tenant_id)
        linked = by_kb.get(kb_id, [])
        runs: list[RunView] = []
        seen: set[str] = set()
        skipped: list[SkippedSource] = []
        failed: ApiError | None = None
        for s in await self.store.sources(who.tenant_id, linked):
            seen.add(s.id)
            try:
                await self._syncable(who, s)
                runs.append(await self._queued(who, s, "retry" if retry else "manual"))
            except Conflict as e:
                # Paused, waiting on a host's approval or with no tools to read by: the others still sync.
                skipped.append(SkippedSource(source_id=s.id, name=s.name, reason=e.message))
            except SourceGone:
                skipped.append(SkippedSource(source_id=s.id, name=s.name, reason=GONE_SOURCE))
            except ApiError as e:
                # One source that cannot be queued does not keep the ones after it from syncing.
                failed = failed or e
        if failed is not None:
            raise failed
        unseen = [i for i in linked if i not in seen]
        skipped += [SkippedSource(source_id=i, name=None, reason=UNSEEN_SOURCE) for i in unseen]
        return runs, skipped

    # ── Item review and lookups ──────────────────────────────────────────

    async def _changeable_item(self, who: Who, item_id: str, step: str = "edit") -> tuple[ItemRow, SourceRow]:
        found = await self.store.items(who.tenant_id, item_id=item_id)
        if not found:
            raise NotFound("No item with that id.")
        i = found[0]
        s = await self._source_row(who, i.source_id)
        if not who.reads(s.team_id):
            raise NotFound("No item with that id.")
        self._may_change(who, s.team_id, i.title, step)
        return i, s

    async def delete_item(self, who: Who, item_id: str) -> None:
        """Takes one document, and its attachments, out of every base its source feeds, under the source's lease so
        no sync reads it back meanwhile. A file the source holds leaves the source (every version of that name); a
        page or record a tool source lists is tombstoned, so the next sync skips it until the tombstone is lifted."""
        i, s = await self._changeable_item(who, item_id, "delete")
        lease = await self.take_lease(who.tenant_id, i.source_id)
        if lease is None:
            raise Conflict(f"{s.name} is syncing or rebuilding now; wait for that run to end.", code="sync_running")
        try:
            s = await self._source_row(who, i.source_id)
            held = await self.store.items(who.tenant_id, source_ids=[str(s.id)])
            gone = [i, *(c for c in held if c.parent_id == i.id)]
            dropped: set[str] = set()
            if s.type == "tool":
                mark: JsonValue = {"at": datetime.now(UTC).isoformat(), "reason": f"Deleted by {who.email}."}
                path = i.path

                def removed(now: Json) -> Json:
                    held = narrow.an_object(now.get("tombstones") or {}, "tombstones")
                    return {**now, "tombstones": {**held, path: mark}}

                await self.store.change_config(who.tenant_id, str(s.id), removed)
            else:
                if url := json_object(dict(s.config or {}).get("addresses") or {}).get(i.path):
                    # A later document of this name is not this one.
                    await self.store.change_addresses(who.tenant_id, str(s.id), done={i.path: str(url)})
                names = s.file_names or {}
                mine = {f for f in s.file_ids if names.get(f) == i.path} | {i.file_id}
                dropped = await self.store.drop_files(who.tenant_id, str(s.id), mine, owner=lease.owner) or set()
            await self.store.remove_items(who.tenant_id, [g.id for g in gone])
            await self._let_go_unused(
                who, s, [*dropped, *(f for g in gone for f in (g.file_id, g.answering_file_id, g.rendition_id))]
            )
        finally:
            await lease.release()

    async def verify_item(self, who: Who, item_id: str, *, verified: bool, until: date | None = None) -> ItemView:
        i, s = await self._changeable_item(who, item_id)
        values: ItemChanges = {
            "verified": verified,
            "verified_by": who.email if verified else None,
            "verified_at": datetime.now(UTC) if verified else None,
        }
        if verified:
            days = (await self.sync_rules(who.tenant_id, str(s.id)))["staleAfterDays"]
            values["review_by"] = until or datetime.now(UTC).date() + timedelta(days=int(days))
            values |= {"outdated_at": None, "outdated_by": None, "outdated_note": None}
        return await self._changed_item(who, i, s, values)

    async def set_review_by(self, who: Who, item_id: str, review_due: date | None) -> ItemView:
        i, s = await self._changeable_item(who, item_id)
        return await self._changed_item(who, i, s, {"review_by": review_due})

    async def set_outdated(self, who: Who, item_id: str, *, note: str | None) -> ItemView:
        """Marks the document outdated with `note`, or clears the mark when `note` is None."""
        i, s = await self._changeable_item(who, item_id)
        marked = note is not None
        values: ItemChanges = {
            "outdated_at": datetime.now(UTC) if marked else None,
            "outdated_by": who.email if marked else None,
            "outdated_note": note,
        }
        # One change, as a retirement is: an outdated document is never the copy kept, so what was left out for it
        # answers again.
        async with isolation.request_transaction():
            if marked:
                await self.hold_with_copies(who, [i])
            await self.store.update_item(who.tenant_id, str(i.id), values)
            noted, to_rebuild = await self.free_copies(who, i) if marked else (False, list[str]())
            if noted:
                values = {**values, "warning": None}
        for source_id in dict.fromkeys(to_rebuild):
            await self.start_rebuild(who, await self._source_row(who, source_id), reread=False)
        return await self._changed_item(who, i, s, values)

    async def _changed_item(self, who: Who, i: ItemRow, s: SourceRow, values: ItemChanges) -> ItemView:
        await self.store.update_item(who.tenant_id, str(i.id), values)
        flags = await self._open_flags(who, [i])
        named = await self._item_people(who, [i], flags, {i.source_id: s})
        return self._item(i.model_copy(update=values), s, await self._copies(who, [i]), named, flags)

    async def flag_item(self, who: Who, item_id: str, *, kind: str, note: str) -> FlagView:
        """A member's "this is wrong", from anyone who may read the team's knowledge; the document stays in answers
        and its owner is told."""
        found = await self.store.items(who.tenant_id, item_id=item_id)
        if not found:
            raise NotFound("No item with that id.")
        i = found[0]
        s = await self._source_row(who, i.source_id)
        if who.caller is not None:
            can(who.caller, "knowledge", "view", team=s.team_id or who.team_id, what=str(i.title))
        row = FlagRow(
            id=new_id("flag"),
            item_id=item_id,
            kind=kind,
            note=note.strip(),
            raised_by=who.email,
            raised_at=datetime.now(UTC),
            status="open",
        )
        payload: dict[str, JsonValue] = {
            "flagId": row.id,
            "itemId": item_id,
            "sourceId": i.source_id,
            "title": i.title,
            "owner": i.owner,
            "kind": kind,
            "note": row.note,
            "raisedBy": who.email,
        }
        await self.store.add_flag(who.tenant_id, row, name=FLAGGED_EVENT, payload=payload)
        return _flag(row, await self._owner_names(who, [row.raised_by]))

    async def settle_flag(self, who: Who, flag_id: str, *, status: str) -> FlagView:
        found = await self.store.flags(who.tenant_id, flag_id=flag_id)
        if not found:
            raise NotFound("No flag with that id.")
        await self._changeable_item(who, found[0].item_id)
        await self.store.settle_flag(who.tenant_id, flag_id, status=status, by=who.email)
        named = await self._owner_names(who, [found[0].raised_by])
        return _flag(found[0].model_copy(update={"status": status}), named)

    async def tell_review_due(self, who: Who, i: ItemRow) -> bool:
        """Tells the owner once that the document's review date has passed."""
        payload: dict[str, JsonValue] = {
            "itemId": i.id,
            "sourceId": i.source_id,
            "title": i.title,
            "owner": i.owner,
            "reviewDue": i.review_by.isoformat() if i.review_by else None,
        }
        return await self.store.tell_review_due(who.tenant_id, i, name=REVIEW_DUE_EVENT, payload=payload)

    async def _open_flags(self, who: Who, items: list[ItemRow]) -> dict[str, list[FlagRow]]:
        held: dict[str, list[FlagRow]] = {}
        if ids := [str(i.id) for i in items if i.has_flags]:
            for f in await self.store.flags(who.tenant_id, item_ids=ids):
                held.setdefault(f.item_id, []).append(f)
        return held

    async def _item_people(
        self,
        who: Who,
        items: list[ItemRow],
        flags: Mapping[str, list[FlagRow]],
        sources: Mapping[str, SourceRow],
        *,
        also: tuple[str, ...] | list[str] = (),
    ) -> dict[str, str]:
        """The names a page of items shows: their owners, who typed them and who flagged them, asked in one call."""
        raisers = [f.raised_by for held in flags.values() for f in held]
        typists = [w for i in items if (w := _typist(i, sources[i.source_id]))]
        return await self._owner_names(who, [*(i.owner for i in items), *typists, *raisers, *also])

    async def set_item_owner(self, who: Who, item_id: str, owner: str) -> ItemView:
        if not owner.strip():
            raise ValidationFailed("A document always has an owner.")
        i, s = await self._changeable_item(who, item_id)
        await self.store.update_item(who.tenant_id, item_id, {"owner": owner.strip()})
        copies, flags = await self._copies(who, [i]), await self._open_flags(who, [i])
        named = await self._item_people(who, [i.model_copy(update={"owner": owner.strip()})], flags, {i.source_id: s})
        return self._item(i.model_copy(update={"owner": owner.strip()}), s, copies, named, flags)

    async def lookups(self, who: Who) -> dict[str, list[str]]:
        bases = await self.store.bases(who.tenant_id)
        sources = await self.store.sources(who.tenant_id)
        owners = (
            {b.owner for b in bases}
            | {s.owner for s in sources}
            | {i.owner for i in await self.store.items(who.tenant_id)}
        )
        tags = {t for s in sources for t in s.tags}
        collections = {c for b in bases for c in b.collections} | {s.collection for s in sources}
        return {
            "owners": sorted(o for o in owners if o),
            "tags": sorted(tags),
            "collections": sorted(c for c in collections if c),
        }

    # ── Changes ──────────────────────────────────────────────────────────

    async def _changes_out(self, who: Who, found: list[ChangeRow]) -> list[ChangeView]:
        """Changes as the Changes queue shows them; the sources and bases they name are read once for all of them."""
        if not found:
            return []
        sources = {s.id: s for s in await self.store.sources(who.tenant_id)}
        bases = {b.id: b for b in await self.store.bases(who.tenant_id)}
        _, by_source = await self._joined(who.tenant_id)
        return [self._change_out(who, ch, sources, bases, by_source) for ch in found]

    def _change_out(
        self,
        who: Who,
        ch: ChangeRow,
        sources: dict[str, SourceRow],
        bases: dict[str, BaseRow],
        by_source: dict[str, list[str]],
    ) -> ChangeView:
        s = sources.get(ch.source_id)
        kbs: list[KbRef] = [{"id": k, "name": bases[k].name} for k in by_source.get(ch.source_id, []) if k in bases]
        if ch.origin == "faq":
            # Deciding a draft is changing the source, so it takes the right the decide route checks.
            allowed = s is not None and self._rights(who, s.team_id, s.name, None)["canEdit"]
            draft = _draft_out(ch, s, kbs)
            return {**draft, **self.review_state(s), "canDecide": allowed and ch.status in DECIDABLE}
        held = "held" in detail_of(ch)
        waiting = held and ch.status in DECIDABLE
        return {
            "id": ch.id,
            "summary": f"{ch.title} changed from v{ch.from_version} to v{ch.to_version}",
            "origin": SHOWN_ORIGIN["sync"],
            "proposedBy": ch.changed_by,
            "rationale": (
                "A sync found a newer version; it is searched once approved."
                if held
                else "A newer file replaced the document when its source was synced."
            ),
            "documentId": ch.item_id,
            "documentTitle": ch.title,
            "sourceId": ch.source_id,
            "sourceName": s.name if s else "",
            "section": ch.section,
            "kbs": kbs,
            "fromVersion": f"v{ch.from_version}",
            "toVersion": f"v{ch.to_version}",
            "before": ch.before,
            "after": ch.after,
            "trust": "changed",
            **self.review_state(s),
            "citedBy": [],
            "owner": s.owner if s else "",
            # A sync applies its change when it runs, unless a base it feeds holds changes for review.
            "canDecide": waiting and s is not None and self._rights(who, s.team_id, s.name, None)["canEdit"],
            "status": ch.status if held else "approved",
            "createdAt": _iso(ch.changed_at),
            **cast(
                Decided,
                {
                    "decidedAt": _iso(ch.decided_at or ch.changed_at),
                    "decidedBy": ch.decided_by or ch.changed_by,
                    "decisionReason": ch.decision_reason,
                }
                if not waiting
                else {},
            ),
        }

    async def list_changes(
        self,
        who: Who,
        *,
        view: str,
        kb_id: str | None,
        page: int,
        page_size: int,
        search: str | None,
        origin: list[str] | None = None,
    ) -> ChangeListView:
        """A sync's change is applied when it runs; an FAQ draft waits for the knowledge owner (open) until decided.
        The From facet counts the view before it is filtered by origin, so every origin shows its count."""
        size = max(1, min(page_size, MAX_PAGE_SIZE))
        origins = None if not origin else [CHANGE_ORIGINS.get(o, o) for o in origin]
        found = await self.store.change_page(
            who.tenant_id,
            view=view,
            owner=who.email,
            kb_id=kb_id,
            search=search,
            origins=origins,
            page=page,
            page_size=size,
        )
        facets = {"origin": {SHOWN_ORIGIN.get(o, o): n for o, n in found.origins.items()}}
        return {
            "data": await self._changes_out(who, found.rows),
            "pagination": pagination(found.total, page, size),
            "facets": facets,
            "viewCounts": {**found.views, "conflicts": 0},
        }

    async def get_change(self, who: Who, change_id: str) -> ChangeView:
        found = await self.store.changes(who.tenant_id, ids=[change_id])
        if not found:
            raise NotFound("No change with that id.")
        [out] = await self._changes_out(who, found)
        return out

    # ── Items and documents ──────────────────────────────────────────────

    async def _copies(
        self, who: Who, items: list[ItemRow], *, source_id: str | None = None, kb_id: str | None = None
    ) -> dict[str, Shown]:
        """What each of `items` says about copies of its text, agreeing with what search returns, read in one statement.
        `source_id` says they are all of that source's. `kb_id` judges them as that base's search does; without it an
        item is left out only when every base that reads it leaves it out. An item with no text to compare (one that
        does not answer, or no digest) keeps what is stored on it, and a copy the caller's team cannot see is not
        named."""
        judged = {i.id for i in items if i.answers and i.content_digest}
        found: list[TextCopy] = []
        if judged:
            ids = None if source_id else sorted(judged)
            found = await self.store.text_copies(who.tenant_id, item_ids=ids, source_id=source_id)
        left_out, leaves_out = _standing(await self._in_scope(who, found, kb_id))
        marked = sorted({i.duplicate_of for i in items if i.duplicate_of and i.id not in judged})
        named = {c.id: c for c in await self.store.copy_names(who.tenant_id, marked)} if marked else {}
        shown: dict[str, Shown] = {}
        for i in items:
            if i.id not in judged:
                c = named.get(i.duplicate_of or "")
                copy: CopyView | None = {"title": c.title, "sourceName": c.source_name} if c else None
                shown[i.id] = Shown(i.duplicate_of, i.warning, copy)
            elif winner := left_out.get(i.id):
                warning = f"{LEFT_OUT_NOTE} {winner.title} has the same text."
                shown[i.id] = Shown(winner.id, warning, {"title": winner.title, "sourceName": winner.source_name})
            else:
                stored = i.warning
                if stored and stored.startswith((LEFT_OUT_NOTE, LEAVES_OUT_NOTE)):
                    stored = None
                names = ", ".join(sorted(leaves_out.get(i.id, [])))
                note = f"{LEAVES_OUT_NOTE}{names}, which search now leaves out." if names else None
                shown[i.id] = Shown(None, stored or note, None)
        return shown

    async def _in_scope(self, who: Who, found: list[TextCopy], kb_id: str | None) -> list[TextCopy]:
        """`found` as each base's search reads it: only the documents within the base's own scope, and only `kb_id`'s
        when one is named."""
        found = [c for c in found if kb_id is None or c.kb_id == kb_id]
        stored = {c.kb_id: c.retrieval for c in found}
        scopes = {base: base_scope(retrieval) for base, retrieval in stored.items()}
        pieces: dict[str, list[dict[str, JsonValue]]] = {}
        if judged := sorted({c.id for c in found if scopes[c.kb_id].conditions}):
            pieces = await self.store.piece_metadata(who.tenant_id, judged)
        outdated = {c.kb_id: cleanup.leaves_out_outdated(c.base_settings) for c in found}
        for base, leaves_out in outdated.items():
            scopes[base] = dataclasses.replace(scopes[base], use_outdated=not leaves_out)
        return [
            c
            for c in found
            if scopes[c.kb_id].reads(
                c.source_id, c.collection, c.tags, pieces.get(c.id, []), outdated=c.outdated_at is not None
            )
        ]

    def _item(
        self,
        i: ItemRow,
        s: SourceRow,
        copies: dict[str, Shown] | None = None,
        named: Mapping[str, str] | None = None,
        flags: Mapping[str, list[FlagRow]] | None = None,
    ) -> ItemView:
        """`copies` is `_copies` of the page's items. `named` is `_owner_names` of the page's owners; an owner it does
        not hold is shown as stored."""
        shown = (copies or {}).get(i.id) or Shown(i.duplicate_of, i.warning, None)
        review = self.review_state(s)
        opened = (flags or {}).get(str(i.id), [])
        overdue = i.review_by is not None and i.review_by < datetime.now(UTC).date()
        reason = "Review overdue" if overdue else "Sync overdue" if review["freshness"] == "stale" else ""
        if overdue:
            review = ReviewState(freshness="stale", reviewBy=review["reviewBy"])
        state = (
            "retired"
            if i.retired_at
            else "outdated"
            if i.outdated_at
            else "check_requested"
            if opened
            else "verification_expired"
            if overdue and i.verified
            else "stale"
            if reason
            else "verified"
            if i.verified
            else "unverified"
        )
        return {
            "id": i.id,
            "sourceId": i.source_id,
            "externalId": i.file_id,
            "title": i.title,
            "mimeType": i.mime,
            "path": i.path,
            **(ItemParts(url=i.url) if i.url else ItemParts()),
            "modifiedAt": _iso(i.processed_at or i.created_at),
            **(ItemParts(processedAt=_iso(i.processed_at)) if i.processed_at else ItemParts()),
            "sizeBytes": i.size,
            # The console's word for a document being read is processing.
            "status": SHOWN_STATUS.get(i.status, i.status),
            **(ItemParts(errorClass=i.error_class, error=i.error) if i.error_class else ItemParts()),
            **(ItemParts(warning=shown.warning) if shown.warning else ItemParts()),
            **(ItemParts(duplicateOf=shown.duplicate_of) if shown.duplicate_of else ItemParts()),
            **(ItemParts(duplicateCopy=shown.copy) if shown.copy else ItemParts()),
            **(ItemParts(folder=i.folder) if i.folder else ItemParts()),
            "chunkCount": i.chunk_count,
            "tags": s.tags,
            "metadata": {},
            "acl": [],
            "owner": i.owner,
            "ownerName": (named or {}).get(i.owner, i.owner),
            **(ItemParts(typedBy=w, typedByName=(named or {}).get(w, w)) if (w := _typist(i, s)) else ItemParts()),
            "version": f"v{i.version}",
            # A duplicate left out of search (a skipped copy too) has live pieces that answer nothing, as a retired
            # document has.
            **(
                ItemParts(answeringVersion=f"v{i.version}")
                if i.status in NEWEST_NOT_INDEXED
                and i.answers
                and not shown.duplicate_of
                and i.answering_file_id != i.file_id
                else ItemParts()
            ),
            "effectiveDate": (i.processed_at or i.created_at).date().isoformat(),
            **review,
            "reviewDue": i.review_by.isoformat() if i.review_by else "",
            "state": state,
            "staleReason": reason,
            "openFlags": [_flag(f, named) for f in opened],
            "sensitivity": s.sensitivity,
            "collection": s.collection,
            "verified": i.verified,
            **(ItemParts(verifiedAt=i.verified_at.isoformat()) if i.verified_at else ItemParts()),
            **cleanup.retired_parts(i),
            "queries30d": 0,
            **(ItemParts(pageCount=i.page_count) if i.page_count else ItemParts()),
            "fileId": i.answering_file_id,
            "digest": i.digest,
            "family": i.id,
            "versionStatus": "current",
        }

    async def source_items(self, who: Who, source_id: str, q: ListParams) -> ListPage:
        """A source's documents read in one transaction; then, with none open, the owners' names, asked once for the
        page."""
        async with isolation.request_transaction():
            s = await self._source_row(who, source_id)
            page, items = await self.store.item_page(who.tenant_id, source_id, q)
            copies = await self._copies(who, items)
            flags = await self._open_flags(who, items)
        named = await self._item_people(who, items, flags, {s.id: s})
        page["data"] = [{**self._item(i, s, copies, named, flags)} for i in items]
        return page

    async def add_page(self, who: Who, kb_id: str, title: str, text: str) -> Json:
        """A page written in the console: a titled text, stored as a Markdown file in the base's own pages source
        (made and attached the first time), synced at once, and returned as its document. A page under a title the
        base already has is that page's next version. While a rebuild or sync holds that source the page is stored
        and the answer is `put_item`'s `queued` one, not a document."""
        title, text = title.strip(), text.strip()
        if not title:
            raise ValidationFailed("Give the page a title.")
        if not text:
            raise ValidationFailed("Write the page's text.")
        b = await self._changeable(who, kb_id)
        by_kb, _ = await self._joined(who.tenant_id)
        # Found by the id the base records, so a rename never makes a second one and a source added from Sources under
        # the same name is never written into.
        own = b.pages_source_id
        source = None
        if own and own in by_kb.get(kb_id, []):
            source = (await self.store.sources(who.tenant_id, [own]) or [None])[0]
        if source is None:
            made = await self.create_source(
                who,
                {"type": "text", "name": f"{b.name} pages", "collection": "Pages", "owner": b.owner, "kbIds": [kb_id]},
            )
            source_id = str(made["id"])
            await self.store.update_base(who.tenant_id, kb_id, {"pages_source_id": source_id})
        else:
            source_id = source.id
            if source.type == "file":
                # A base's pages source made before typed text existed holds its pages as files; it becomes the typed
                # text source it always was, keeping its files and versions, so the next page is written into it.
                await self.store.update_source(who.tenant_id, source_id, {"type": "text"})
        page: ItemInput = {"name": page_name(title), "title": title, "text": text}
        put = await self.put_item(who, source_id, page)
        return cast(Json, put) if put["outcome"] == "queued" else json_object(put["item"])

    async def page_lookup(self, who: Who, kb_id: str, title: str) -> Json:
        """What a page written into the base under `title` would meet (`add_page`): the page it would replace, in
        the base's own pages source, and the base's other documents that carry the title."""
        b = await self.store.base(who.tenant_id, kb_id)
        if b is None or not who.reads(b.team_id):
            raise NotFound("No knowledge base with that id.")
        by_kb, _ = await self._joined(who.tenant_id)
        sources = by_kb.get(kb_id, [])
        own = b.pages_source_id if b.pages_source_id in sources else None
        return await self._title_lookup(who, title, sources, written_to=own)

    async def item_lookup(self, who: Who, source_id: str, title: str) -> Json:
        """What an item written into the source under `title` would meet, named as a page is."""
        s = await self._source_row(who, source_id)
        if not who.reads(s.team_id):
            raise NotFound("No source with that id.")
        return await self._title_lookup(who, title, [source_id], written_to=source_id)

    async def _title_lookup(self, who: Who, title: str, source_ids: list[str], *, written_to: str | None) -> Json:
        title = title.strip()
        if not title or not source_ids:
            return {"replaces": None, "sameTitle": []}
        name = page_name(title)
        async with isolation.request_transaction():
            items = await self.store.titled(
                who.tenant_id, source_ids, title=title, written_to=written_to, name=name, limit=SAME_TITLE_MAX + 1
            )
            by_id = {s.id: s for s in await self.store.sources(who.tenant_id, sorted({i.source_id for i in items}))}
            copies = await self._copies(who, items)
            flags = await self._open_flags(who, items)
        named = await self._item_people(who, items, flags, by_id)
        replaces: ItemView | None = None
        same: list[JsonValue] = []
        for i in items:
            view = self._item(i, by_id[i.source_id], copies, named, flags)
            if replaces is None and i.source_id == written_to and i.path == name:
                replaces = view
            else:
                same.append(as_json(view))
        return {"replaces": as_json(replaces) if replaces else None, "sameTitle": same[:SAME_TITLE_MAX]}

    async def put_item(self, who: Who, source_id: str, i: ItemInput) -> WrittenItemView:
        """One item written into a typed text or push source, by its `name`: stored as a file through files-service
        like an upload, then indexed by the source's sync. The same name with the same content is `unchanged` and
        starts no run, so a caller may send it again safely; the same name with new content is its next version.
        `text` is Markdown (a `title` becomes its heading) or another text type by `mime`; `content` is base64 bytes
        of a file such as a PDF, with its `mime`. While a rebuild or sync holds the source, the content is stored and
        the answer is `queued`, with the sync run that indexes it after."""
        s = await self._changeable_source(who, source_id)
        if s.type not in WRITTEN_TYPES:
            raise ValidationFailed(
                f"{s.name} takes its items from {KIND_LABEL.get(kind_of(s), s.type)}; items are written only "
                "into a typed text or push source.",
                code="source_not_written",
            )
        name, title = str(i.get("name") or "").strip(), str(i.get("title") or "").strip()
        if not name:
            raise ValidationFailed("Give the item a name, such as escrow-analysis.md.")
        data, mime = written_bytes(i, title)
        if not name.endswith(tuple(WRITTEN_TEXT_MIMES.values())) and mime in WRITTEN_TEXT_MIMES:
            # The reader takes a written item's type from its name, as it does an upload's.
            name = f"{name}{WRITTEN_TEXT_MIMES[mime]}"
        items = {x.path: x for x in await self.store.items(who.tenant_id, source_ids=[source_id])}
        before = items.get(name)
        stored_file = await self.upload(who, source_id, data, name=name, mime=mime)
        if stored_file["name"] != name:
            # The source holds this content as another item already; this name keeps the file it had.
            holder = stored_file["name"]
            why = f"the same content is already indexed in this source as {holder}."
            if (holding := items.get(holder)) is not None and holding.retired_at is not None:
                # Taken in under a new name, the text would answer again though a person retired it.
                why = f"this source holds the same content as {holder}, which is retired. Restore {holder} to use it."
            raise ValidationFailed(f"{name} is stored but was not indexed: {why}", code="item_not_indexed")
        # Kept before the read, so a write that waits, fails or is cancelled still gives its document the address.
        if url := str(i.get("url") or "").strip():
            await self.store.change_addresses(who.tenant_id, source_id, keep={name: url})
        elif before is not None:
            await self._drop_replaced_address(who, s, before, stored_file["fileId"])
        same = before is not None and before.digest == stored_file["digest"] and before.status == "indexed"
        # Markdown is headed by its title; any other type cannot carry one, so the source keeps it for its document.
        sent = title if i.get("text") is None or mime != "text/markdown" else ""
        if same and before is not None and sent and sent != before.title:
            same = False
        if not same and sent != (title_sent(s, name) or ""):
            await self.store.change_config(who.tenant_id, source_id, lambda now: with_title(now, name, sent))
        log: list[str] = []
        # The indexed content sent again after a refused newer version, or one that waits for a decision, is the
        # newest again: the sync takes the note off, closes the change and lets go of the other file.
        changing = before is not None and before.id in await self.store.items_with_change(who.tenant_id, source_id)
        if not same or changing or (before is not None and SCAN_NOTE in (before.warning or "")):
            # The same run as a sync, reading only this item: the source's other items are as they were.
            row = await self._source_row(who, source_id)
            try:
                run = await self._held_sync(who, row, full=False, retry=False, trigger=_written_by(row), only=name)
            except Conflict as e:
                if e.code != "sync_running":
                    raise
                return await self._write_queued(who, row, name, before)
            log = [str(x) for x in cast(list[object], run.get("log") or [])]
        found = (await self.store.sources(who.tenant_id, [source_id]))[0]
        item = next((x for x in await self.store.items(who.tenant_id, source_ids=[source_id]) if x.path == name), None)
        why = next((x for x in log if x.startswith(f"{name}:")), "")
        if item is None or "not scanned" in why:
            # Stored, but the run did not read it: files-service holds a new file unreadable until its scan says clean
            # (production scans every file), so a new version is not searchable yet either and the earlier one, still
            # held in Files, answers; or a rule left it out. A version its scan refused is an item marked failed.
            if "not scanned" in why:
                raise Conflict(
                    f"{name} is stored but not scanned clean yet, so it is not searchable; it is read on the next sync "
                    "after the scan, or send it again then.",
                    code="file_not_ready",
                )
            # A rule of the source: what was sent, so the caller's to change.
            raise ValidationFailed(
                f"{name} is stored but was not indexed: {why or 'the run made no item for it'}.",
                code="item_not_indexed",
            )
        if url:
            # A run saves it itself; content sent again starts none.
            await self.save_addresses(who, source_id)
            # As stored: the address of text held for review waits with it.
            [item] = await self.store.items(who.tenant_id, item_id=item.id)
        outcome = "unchanged" if same else "created" if before is None else "updated"
        copies, flags = await self._copies(who, [item]), await self._open_flags(who, [item])
        named = await self._item_people(who, [item], flags, {found.id: found})
        return {"outcome": outcome, "item": self._item(item, found, copies, named, flags)}

    async def add_documents(
        self,
        who: Who,
        kb_id: str,
        file_ids: list[str],
        names: dict[str, str] | None = None,
        *,
        replace: bool = True,
    ) -> AddedDocumentsView:
        """Files from Files added to the base: into its own documents source, made and attached the first
        time, then synced at once, which also activates the source. Returns the source id, the files and the run."""
        b = await self._changeable(who, kb_id)
        by_kb, _ = await self._joined(who.tenant_id)
        own = b.documents_source_id
        source = None
        if own and own in by_kb.get(kb_id, []):
            source = (await self.store.sources(who.tenant_id, [str(own)]) or [None])[0]
        made = source is None
        if source is not None:
            source_id = source.id
        else:
            created = await self.create_source(
                who,
                {
                    "type": "file",
                    "name": f"{b.name} documents",
                    "collection": "Documents",
                    "owner": b.owner,
                    "kbIds": [kb_id],
                },
            )
            source_id = str(created["id"])
        try:
            added = await self.add_files(who, source_id, file_ids, names, replace=replace)
        except Exception:
            # Files records a reference against the source, so it is made before the check; a first add that fails for
            # any reason must not leave the base an empty documents source.
            if made:
                await self.store.remove_source(who.tenant_id, source_id)
            raise
        if made:
            await self.store.update_base(who.tenant_id, kb_id, {"documents_source_id": source_id})
        run = await self.sync(who, source_id)
        return {"sourceId": source_id, "files": added, "run": run}

    async def documents(self, who: Who, kb_id: str, q: ListParams) -> ListPage:
        """The base's documents, chosen, counted and paged in SQL; a source's freshness and tags, which the filters and
        facets read, are worked out here from the base's sources. Read in one transaction; then, with none open, the
        owners' names, asked once for the page."""
        # Who has left the workspace is another service's answer, needed before the query only to filter by it;
        # otherwise it is counted from the owners the query returns, and the list is read in one transaction.
        narrowed_by_owner = bool({"owner", "unowned"} & set(q.filters))
        gone = await cleanup.former_owners(self, who, kb_id) if narrowed_by_owner else set[str]()
        async with isolation.request_transaction():
            if await self.store.base(who.tenant_id, kb_id) is None:
                raise NotFound("No knowledge base with that id.")
            by_kb, _ = await self._joined(who.tenant_id)
            sources = {s.id: s for s in await self.store.sources(who.tenant_id, by_kb.get(kb_id, []))}
            freshness = {sid: self.freshness_of(s) for sid, s in sources.items()}
            tags = {sid: s.tags for sid, s in sources.items()}
            page, items = await document_page(
                self.store,
                who.tenant_id,
                kb_id,
                q,
                freshness=freshness,
                tags=tags,
                me=who.email,
                today=datetime.now(UTC).date(),
                gone=gone,
            )
            copies = await self._copies(who, items, kb_id=kb_id)
            flags = await self._open_flags(who, items)
        owned = page["facets"].get("owner", {})
        named = await self._item_people(who, items, flags, sources, also=() if narrowed_by_owner else list(owned))
        if not narrowed_by_owner:
            left = sum(n for owner, n in owned.items() if named.get(owner) == FORMER_MEMBER)
            counts = {"true": left, "false": sum(owned.values()) - left}
            page["facets"]["unowned"] = {key: n for key, n in counts.items() if n}
        page["data"] = [
            {
                **self._item(i, sources[i.source_id], copies, named, flags),
                "sourceName": sources[i.source_id].name,
                "feed": feed_of(sources[i.source_id].type),
                "docType": doc_type(i.mime, sources[i.source_id].type, bool(i.url)),
            }
            for i in items
        ]
        page["facets"] = {key: page["facets"].get(key, {}) for key in DOCUMENT_FACETS}
        return page

    async def _reading_summary(self, who: Who, s: SourceRow, i: ItemRow) -> ItemReading | None:
        """How the item's file was read and what cleaning removed, page by page, from its stored reading; None for an
        item with no file or while documents-service has no finished reading for it. Viewing an item asks for no
        reading: asking for a failed one reads the file again."""
        if self.readings is None or not i.answering_file_id:
            return None
        settings = self.settings_of(s)
        ocr = settings.parsing.ocr
        try:
            answer = await self._reading_shown(who, s, i.answering_file_id)
        except (DocumentsRefused, ServiceUnreachable):
            return None
        if answer.get("status") != "done":
            return None
        pages = [json_object(p) for p in json_list(answer.get("pages"))]
        blocks_of = [[json_object(b) for b in json_list(p.get("blocks"))] for p in pages]
        # The lines repeated across the source and the split's boilerplate lines are cleaning too.
        cleans = "clean" in split_settings(settings).strategies
        clean = cleaner(settings.cleaning, pages, repeats=repeats_of(s), boilerplate=cleans)

        out: list[ReadingPage] = []
        for page, blocks in zip(pages, blocks_of, strict=True):
            kinds: dict[str, int] = {}
            cleaned = [(str(b.get("kind")), clean(b)) for b in blocks]
            for kind, c in cleaned:
                if not c.dropped:
                    kinds[kind] = kinds.get(kind, 0) + 1
            quality = json_object(page.get("ocr"))
            removed = sum(len(text) for _, c in cleaned for _, text in c.removed)
            number, read_by = narrow.field(page, "number", int), narrow.field(page, "source", str)
            # `ocrConfidence` only when the page has an OCR quality: the reply is dumped with `exclude_unset`.
            out.append(
                ReadingPage(number=number, read_by=read_by, blocks=kinds, removed_chars=removed)
                if not quality
                else ReadingPage(
                    number=number,
                    read_by=read_by,
                    blocks=kinds,
                    removed_chars=removed,
                    ocr_confidence=narrow.field(quality, "mean", float),
                )
            )
        return ItemReading(reader_version=narrow.field(answer, "readerVersion", str), ocr=ocr, pages=out)

    async def item_text(self, who: Who, item_id: str, *, page: int | None = None, removed: bool = False) -> Json:
        """What was read from the item's file, section by section with each block's place on its page: the text half
        of the document view, with what cleaning removed in its place when `removed`. The item is read in one
        transaction, then documents-service's reading with none open."""
        async with isolation.request_transaction():
            found = await self.store.items(who.tenant_id, item_id=item_id)
            if not found:
                raise NotFound("No item with that id.")
            i = found[0]
            s = await self._source_row(who, i.source_id)
        settings = self.settings_of(s)
        answer: Json | None = None
        if i.answering_file_id and self.readings is not None:
            try:
                answer = await self._reading_shown(who, s, i.answering_file_id)
            except (DocumentsRefused, ServiceUnreachable):
                answer = None
        return item_text(
            item_id,
            i.answering_file_id or None,
            i.mime or None,
            answer,
            settings.cleaning,
            page=page,
            repeats=repeats_of(s),
            boilerplate="clean" in split_settings(settings).strategies,
            removed=removed,
        )

    async def item_card(self, who: Who, item_id: str) -> Json:
        """The item's card, or why it has none. Another team's item is not found, as for the item itself."""
        async with isolation.request_transaction():
            found = await self.store.items(who.tenant_id, item_id=item_id)
            if not found:
                raise NotFound("No item with that id.")
            i = found[0]
            s = await self._source_row(who, i.source_id)
            card = await self.store.card(who.tenant_id, item_id)
        empty: Json = {
            "itemId": item_id,
            "status": "none",
            "type": "",
            "author": "",
            "date": "",
            "summary": "",
            "claims": [],
        }
        if i.status == "failed" and not i.chunk_count:
            return {**empty, "reason": "This document could not be read, so it has no card.", "reasonCode": "unread"}
        settings = split_settings(self.settings_of(s))
        if "card" not in settings.strategies:
            return {**empty, "reason": f"{A_CARD} It is off for this source.", "reasonCode": "off"}
        if not card_on(settings):
            return {
                **empty,
                "reason": f"{A_CARD} It is chosen for this source, and the source's AI steps are not approved yet.",
                "reasonCode": "not_approved",
            }
        if card is None:
            return {
                **empty,
                "reason": "No card has been written for this document yet.",
                "reasonCode": "not_written",
            }
        written_for = card.content_digest
        if (written_for != i.content_digest) if written_for is not None else (card.version != i.version):
            # The model failed, the ceiling was spent or the version was held: the stored card describes other text.
            return {
                **empty,
                "reason": "No card has been written for this version of the document yet.",
                "reasonCode": "outdated",
            }
        shown = await self._shown_text(who, i, s)
        return {
            "itemId": item_id,
            "status": "done",
            "reason": None,
            "reasonCode": None,
            "type": card.type,
            "author": card.author,
            "date": card.doc_date,
            "summary": card.summary,
            "claims": card.claims if shown is None else shown_claims(card.claims, shown),
        }

    async def _shown_text(self, who: Who, i: ItemRow, s: SourceRow) -> list[tuple[int | None, str]] | None:
        """Every paragraph the document view shows for the item, with its page, from documents-service's reading; None
        when there is no reading to check against."""
        if not i.answering_file_id or self.readings is None:
            return None
        settings = self.settings_of(s)
        try:
            answer = await self._reading_shown(who, s, i.answering_file_id)
        except (DocumentsRefused, ServiceUnreachable):
            return None
        if answer.get("status") != "done":
            return None
        shown: list[tuple[int | None, str]] = []
        view = item_text(i.id, i.answering_file_id, i.mime or None, answer, settings.cleaning, every_page=True)
        for section in json_list(view.get("sections")):
            for block in json_list(json_object(section).get("blocks")):
                b = json_object(block)
                shown.append((narrow.field(b, "page", int, 0) or None, str(b.get("text") or "")))
        return shown

    async def item_chunks(self, who: Who, item_id: str, params: ListParams) -> ListPage:
        """A page of the item's pieces, searched by text in SQL, each with what search matches it as: the pieces tab of
        a document, which a long document cannot load whole."""
        async with isolation.request_transaction():
            if not await self.store.items(who.tenant_id, item_id=item_id):
                raise NotFound("No item with that id.")
            page, chunks = await self.store.chunk_page(who.tenant_id, item_id, params)
            units = await self.store.units(who.tenant_id, item_id, [c.id for c in chunks])
        searched: dict[str, list[SearchedAs]] = {}
        for u in units:
            searched.setdefault(u.chunk_id, []).append({"kind": u.kind, "text": u.text})
        return {**page, "data": [dict(_chunk_detail(c, searched)) for c in chunks]}

    async def item(self, who: Who, item_id: str) -> ItemDetailView:
        """The item, its source, pieces, versions and copy read in one transaction; then, with none open,
        documents-service's reading of its file."""
        async with isolation.request_transaction():
            found = await self.store.items(who.tenant_id, item_id=item_id)
            if not found:
                raise NotFound("No item with that id.")
            i = found[0]
            s = await self._source_row(who, i.source_id)
            chunks = await self.store.chunks(who.tenant_id, item_id)
            units = await self.store.units(who.tenant_id, item_id)
            versions = await self.store.versions(who.tenant_id, item_id)
            copies = await self._copies(who, [i])
        searched: dict[str, list[SearchedAs]] = {}
        for u in units:
            searched.setdefault(u.chunk_id, []).append({"kind": u.kind, "text": u.text})
        reading = await self._reading_summary(who, s, i)
        flags = await self._open_flags(who, [i])
        named = await self._item_people(who, [i], flags, {i.source_id: s})
        settings = self.settings_of(s)
        return {
            **self._item(i, s, copies, named, flags),
            **await cleanup.view_parts(self, who, i),
            "reading": reading.model_dump(by_alias=True, exclude_unset=True) if reading else None,
            "settingsUsed": {
                "preset": settings.ingest.preset,
                "strategies": settings.ingest.strategies,
                "indexedWith": i.indexed_with,
                "current": not self.built_under_other_settings(s, i),
            },
            "sourceName": s.name,
            "sourceType": s.type,
            "detail": {
                "content": "\n\n".join(c.text for c in chunks),
                "chunks": [_chunk_detail(c, searched) for c in chunks],
                "revisions": [],
                "versions": [
                    {
                        "itemId": item_id,
                        "title": i.title,
                        "version": f"v{v.version}",
                        "effectiveDate": v.created_at.date().isoformat(),
                        "status": v.status,
                        "digest": v.digest,
                        "sourceName": s.name,
                        # Who the source system lets see this version; stored, not yet enforced.
                        **cast(Allowed, {"allowed": v.allowed} if v.allowed else {}),
                    }
                    for v in versions
                ],
            },
        }


def _typist(i: ItemRow, s: SourceRow) -> str | None:
    """Who typed the page's newest file; None for anything that is not typed text, or typed before this was kept."""
    return (s.file_writers or {}).get(i.file_id) if s.type == "text" else None


# How much of a change the Changes queue holds on each side: a list of changes carries the text of every row.
CHANGE_CHARS = 20_000


def _parts_shown(parts: list[tuple[str, str]], *, named: bool) -> str:
    """The parts of one side of a change as one text, each under its section when there are several. Past CHANGE_CHARS
    the rest is counted, so nobody takes the text for all of it."""
    shown: list[str] = []
    size = 0
    for n, (section, text) in enumerate(parts):
        if shown and size + len(text) > CHANGE_CHARS:
            left = len(parts) - n
            parts_left = "1 more changed part is" if left == 1 else f"{left} more changed parts are"
            shown.append(f"… {parts_left} not shown here. Read the document at its source before you approve.")
            break
        shown.append(f"{section}\n{text}" if named and section else text)
        size += len(text)
    return "\n\n".join(shown)


def _change(  # noqa: PLR0917 - one call site, every argument a different part of the change
    who: Who,
    s: SourceRow,
    item: ItemWrite,
    from_version: int,
    before: list[ChunkRow],
    after: list[PieceWrite],
    at: datetime,
) -> ChangeWrite:
    """The change a re-sync made: every part whose text differs, before and after, under the first one's section."""
    old = [(c.section, c.text) for c in before]
    new = [(c["section"], c["text"]) for c in after]
    kept = {*old} & {*new}
    gone, come = [p for p in old if p not in kept], [p for p in new if p not in kept]
    sections = [*dict.fromkeys(section for section, _ in [*come, *gone])]
    return {
        "tenant_id": who.tenant_id,
        "id": new_id("chg"),
        "item_id": item["id"],
        "source_id": s.id,
        "title": item["title"],
        "section": sections[0] if sections else "",
        "from_version": from_version,
        "to_version": item["version"],
        "before": _parts_shown(gone, named=len(sections) > 1),
        "after": _parts_shown(come, named=len(sections) > 1),
        "changed_by": who.email,
        "changed_at": at,
    }


# How the audit log names each kind of record a settings change is about.
AUDITED = {"knowledge_base": "knowledge base", "knowledge_source": "source"}


def audit_entry(  # noqa: PLR0917 - each argument a different part of the entry
    who: Who,
    action: str,
    target_kind: str,
    target_id: str,
    name: str,
    before: Mapping[str, JsonValue],
    values: BaseChanges | SourceChanges,
    *,
    actor: str | None = None,
) -> AuditEntry | None:
    """The audit entry for a settings change: who made it, which fields changed, and each field before and after
    (for a nested setting, its changed keys). None when nothing changed. `actor` names a change no person made (the
    schedule's, with no caller behind it); the seed, with neither, is not audited."""
    by = actor or (who.caller.sub if who.caller is not None else None)
    if by is None:
        return None
    changes: Json = {}
    for key, after in values.items():
        old = before.get(key)
        if old == after:
            continue
        was, now = json_object(old), json_object(after)
        if isinstance(old, dict) and isinstance(after, dict):
            keys = sorted(k for k in {*was, *now} if was.get(k) != now.get(k))
            changes[key] = {k: {"from": was.get(k), "to": now.get(k)} for k in keys}
        else:
            changes[key] = {"from": old, "to": cast(JsonValue, after)}
    if not changes:
        return None
    return {
        "actor": by,
        "action": action,
        "target_kind": target_kind,
        "target_id": target_id,
        "summary": f"Changed the settings of {AUDITED[target_kind]} {name}: {', '.join(sorted(changes))}",
        "detail": {"name": name, "changes": changes},
    }


def new_source(row: SourceRow, tenant: str) -> NewSource:
    """The columns of a new source's row: all of the source's but the ones only a sync or a lease sets."""
    return NewSource(
        tenant_id=tenant,
        id=row.id,
        team_id=row.team_id,
        type=row.type,
        name=row.name,
        collection=row.collection,
        owner=row.owner,
        sensitivity=row.sensitivity,
        access=row.access,
        status=row.status,
        tags=row.tags,
        file_ids=row.file_ids,
        file_names=row.file_names,
        created_by=row.created_by,
        created_at=row.created_at,
        last_sync_at=row.last_sync_at,
        last_run_status=row.last_run_status,
        config=row.config,
        settings=row.settings,
    )


def pieces(  # noqa: PLR0917 - each argument a different part of the piece rows
    tenant: str, item_id: str, version: int, title: str, result: SplitResult, metadata: dict[str, str]
) -> list[PieceWrite]:
    """A split as the rows kb_chunks and kb_units hold: each piece once, with the units it is searched as (its own
    text with its context header, its children, its questions), so a match on any unit cites the piece."""
    rows: list[PieceWrite] = []
    ids = [new_id("chk") for _ in result.chunks]
    units: dict[int, list[UnitWrite]] = {}
    for unit in result.index_units():
        chunk = result.chunks[unit.chunk_index]
        heading = " ".join(p for p in (title, " > ".join(chunk.section_path)) if p)
        mine = units.setdefault(unit.chunk_index, [])
        mine.append(
            UnitWrite(
                tenant_id=tenant,
                id=new_id("unt"),
                chunk_id=ids[unit.chunk_index],
                item_id=item_id,
                kind=unit.kind,
                position=len(mine),
                heading=heading[:800],
                text=unit.indexed_text,
            )
        )
    for n, c in enumerate(result.chunks):
        rows.append(
            PieceWrite(
                tenant_id=tenant,
                id=ids[n],
                item_id=item_id,
                version=version,
                position=n,
                title=title,
                section=" > ".join(c.section_path),
                page=c.page,
                page_end=c.page_end,
                tokens=c.tokens,
                text=c.text,
                metadata={**metadata, **c.metadata} or None,
                units=units.get(c.index, []),
            )
        )
    return rows


def _log_unusable(file_id: str, e: ValidationError) -> None:
    """A stored reading this build cannot use, such as during an upgrade."""
    logger.warning("kb_reading_unusable", file=file_id, error=str(e.errors(include_input=False)[:3]))


def compare_splits(
    raw: Json,
    now: tuple[SourceSettings, list[str]],
    then: tuple[SourceSettings, list[str]],
    *,
    item: ItemRow,
    fields: dict[str, str] | None,
    page: int | None = None,
    model: AiClient | None = None,
) -> SplitPreviewView:
    """A stored reading cleaned and split as indexing does it, under each of two settings (with the lines repeated
    across the site), and what cleaning removes under the second. A step that asks a model is left out of both, but
    with `model` AI cleaning runs: under the first where it is approved, as indexing does, and under the second where
    it is on, so it can be judged before it is approved."""
    answer = ReadingAnswer.model_validate(raw)
    pages = [json_object(p) for p in json_list(raw.get("pages"))]
    said: dict[tuple[str, str, int], str] = {}

    def chunks(settings: SourceSettings, repeats: list[str], *, cleans: bool) -> tuple[list[PieceWrite], SplitResult]:
        doc, _ = cleaned_reading(answer, settings.cleaning, repeats, fields=fields)
        approval = IngestApproval(status="approved", approved_steps=["ai_clean"]) if cleans else IngestApproval()
        asks = SharedReplies(model, said) if model is not None else None
        result = split(doc, split_settings(settings).model_copy(update={"approval": approval}), model=asks)
        return pieces("", "", 0, item.title, result, {}), result

    def taken(settings: SourceSettings, repeats: list[str]) -> list[RemovedText]:
        cleans = "clean" in split_settings(settings).strategies
        clean = cleaner(settings.cleaning, pages, repeats=repeats, boilerplate=cleans)
        return [
            {"page": narrow.field(p, "number", int, 0), "text": text, "rule": rule}
            for p in pages
            for b in json_list(p.get("blocks"))
            for rule, text in clean(json_object(b)).removed
        ]

    def compared(rows: list[PieceWrite]) -> list[tuple[object, ...]]:
        units = [[(u["kind"], u["heading"], u["text"]) for u in r["units"]] for r in rows]
        return [(r["section"], r["page"], r["page_end"], r["text"], u) for r, u in zip(rows, units, strict=True)]

    settings, repeats = then
    strategies = split_settings(settings).strategies
    saved = split_settings(now[0])
    was_clean = "ai_clean" in saved.strategies and ai_step_allowed(saved, "ai_clean", preview=False)
    before, first = chunks(*now, cleans=model is not None and was_clean)
    after, second = chunks(*then, cleans=model is not None and "ai_clean" in strategies)
    removed = taken(*then)
    # By line: neighbouring lines are one part, so a part may hold one that is removed already and one that is not.
    gone = {line for r in taken(*now) for line in r["text"].split("\n")}

    def added(text: str) -> bool:
        return any(line not in gone for line in text.split("\n"))

    text = item_text(
        item.id,
        item.answering_file_id or None,
        item.mime or None,
        raw,
        settings.cleaning,
        page=page,
        repeats=repeats,
        boilerplate="clean" in strategies,
        removed=True,
    )
    for section in json_list(text["sections"]):
        for block in (json_object(b) for b in json_list(json_object(section).get("blocks"))):
            if block.get("removed"):
                block["added"] = added(str(block.get("text") or ""))
    out_now = {(p.page, p.text, p.nth) for p in first.left_out}
    samples = [(p, (p.page, p.text, p.nth) not in out_now) for p in second.left_out]
    removed_samples: list[RemovedText] = [
        {"page": p.page or 1, "text": p.text, "rule": SAMPLE_DATA} for p, _ in samples
    ]
    _mark_samples(text, samples)
    notes = [n for n in second.notes if "AI cleaning" in n]
    if samples:
        parts = "1 part" if len(samples) == 1 else f"{len(samples)} parts"
        notes.insert(0, f"AI cleaning leaves out {parts} in this document.")
    elif model is not None and "ai_clean" in strategies and not notes:
        # A step that stopped has its own note, and found nothing only because it did not finish.
        notes.append("AI cleaning found nothing to leave out in this document.")
    return {
        "now": _previewed(before),
        "then": _previewed(after, _changes(before, after[:PREVIEW_SHOWN])),
        "same": compared(before) == compared(after),
        "removed": {
            "count": len(removed) + len(samples),
            "added": sum(added(r["text"]) for r in removed) + sum(new for _, new in samples),
            "blocks": [*removed_samples, *removed][:PREVIEW_SHOWN],
        },
        "text": text,
        "notApplied": [step for step in strategies if step in SPLIT_AI_STEPS and (model is None or step != "ai_clean")],
        "notes": notes,
    }


SAMPLE_DATA: RemovalRule = "sample_data"


def _mark_samples(text: Json, samples: list[tuple[SampleBlock, bool]]) -> None:
    """Marks in a document's text the blocks AI cleaning left out, each in its place, and whether only the settings
    tried leave it out."""
    paged = bool(text.get("paged"))
    out = {(p.page if paged else None, p.text, p.nth): new for p, new in samples}
    seen: Counter[tuple[int | None, str]] = Counter()
    for section in json_list(text["sections"]):
        for block in (json_object(b) for b in json_list(json_object(section).get("blocks"))):
            if block.get("removed") or block.get("kind") != "paragraph":
                continue
            page = narrow.field(block, "page", int, 0) if paged else None
            key = (page, str(block.get("text") or ""))
            if (new := out.get((*key, seen[key]))) is not None:
                block.update({"removed": True, "rule": SAMPLE_DATA, "added": new})
            seen[key] += 1


def _changes(before: list[PieceWrite], after: list[PieceWrite]) -> list[ChunkChange | None]:
    """How each of `after` differs from `before`. A chunk whose text is not among them is measured against the one it
    shares most words with (half of its own at least), and each of `before` answers for one chunk only, so a chunk
    cut in two is one shorter chunk and one new one."""
    kept = {r["text"] for r in before} & {r["text"] for r in after}
    left = {n: (set(r["text"].split()), r["tokens"]) for n, r in enumerate(before) if r["text"] not in kept}
    out: list[ChunkChange | None] = []
    for r in after:
        if r["text"] in kept:
            out.append(None)
            continue
        words = set(r["text"].split())
        shared, nearest = max(((len(words & theirs), -n) for n, (theirs, _) in left.items()), default=(0, 0))
        if not shared or 2 * shared < len(words):
            out.append("new")
            continue
        _, tokens = left.pop(-nearest)
        out.append("shorter" if r["tokens"] < tokens else "changed")
    return out


def _previewed(rows: list[PieceWrite], changes: Sequence[ChunkChange | None] = ()) -> PreviewedChunks:
    return {
        "count": len(rows),
        "averageTokens": round(sum(r["tokens"] for r in rows) / len(rows)) if rows else 0,
        "chunks": [
            {
                "position": r["position"],
                "title": r["title"],
                "section": r["section"],
                "page": r["page"],
                "pageEnd": r["page_end"],
                "text": r["text"],
                "tokens": r["tokens"],
                "change": changes[n] if changes else None,
            }
            for n, r in enumerate(rows[:PREVIEW_SHOWN])
        ],
    }


def run_row(run: RunWrite) -> RunRow:
    """A run this request wrote, as the store reads it back: who started it and its tenant are not shown."""
    return RunRow.model_validate({k: v for k, v in run.items() if k in RunRow.model_fields})


def _run(r: RunRow) -> RunView:
    return {
        "id": r.id,
        "sourceId": r.source_id,
        "trigger": r.trigger,
        "startedAt": _iso(r.started_at),
        "durationSec": r.duration_sec,
        "status": r.status,
        "counts": stages.without(r.counts),
        "phases": stages.phases(r.counts),
        "errors": r.errors,
        "log": r.log,
        **(RunParts(documents=r.documents) if r.documents else RunParts()),
        **(RunParts(finishedAt=_iso(r.finished_at)) if r.finished_at else RunParts()),
        **(RunParts(cancelledBy=r.cancelled_by) if r.cancelled_by else RunParts()),
        "attempt": r.attempt or 0,
        "attempts": TRIES,
        **(RunParts(nextTryAt=_iso(r.next_try_at)) if r.next_try_at else RunParts()),
        **(RunParts(waiting=r.waiting) if r.waiting else RunParts()),
        **_retry_reason(r),
    }


def _retry_reason(r: RunRow) -> RunParts:
    """Why the run's last try failed, while it waits for the next: the line that try logged, without its number."""
    if r.status != "queued" or r.next_try_at is None or not r.log:
        return RunParts()
    return RunParts(retryReason=str(r.log[-1]).removeprefix(f"Try {r.attempt} of {TRIES}: "))


def source_state(s: SourceRow) -> str:
    """The one word for whether a source syncs, on its own row and in the health of each base that reads it."""
    if json_object(s.config).get("paused") == "needs_reconnect":
        return "needs_reconnect"
    if s.failing_since:
        return "failing"
    return "healthy" if s.last_good_sync_at or s.last_sync_at else "never"


def health_of(s: SourceRow) -> SourceHealth:
    """A source's health in one place: never synced, healthy, failing (since when, for how many days) or waiting for
    its connection to be signed in again, and degraded while any of its documents failed to index (the rule the base
    list applies to a base)."""
    cfg = dict(s.config or {})
    since: datetime | None = s.failing_since
    good: datetime | None = s.last_good_sync_at
    return SourceHealth.model_validate(
        {
            "state": source_state(s),
            **({"lastGoodSyncAt": _iso(good)} if good else {}),
            **({"failingSince": _iso(since)} if since else {}),
            "daysFailing": (datetime.now(UTC) - since).days if since else 0,
            "failedRuns": int(s.failures_in_row or 0),
            "tombstoned": len(json_object(cfg.get("tombstones"))),
            "degraded": (s.item_counts or {}).get("failed", 0) > 0,
        }
    )


class Uploaded(TypedDict):
    """A file kb-service stored and added to a source, as `upload` answers it."""

    fileId: str
    name: str
    mime: str
    size: int
    digest: str
    deduplicated: bool


class KindDefaults(TypedDict):
    """What a new source of a kind starts with, as the source kinds list shows it."""

    defaults: Json


def kind_defaults(
    kind: str, ocr: str, *, table_rows: bool, plugin_schedule: dict[str, JsonValue] | None = None
) -> KindDefaults:
    """A new source's settings for its kind and its schedule, as create applies them."""
    schedule = WEB_SCHEDULE if kind == "web" else plugin_schedule or {"kind": "manual"}
    return {"defaults": {**wire(offered(kind, ocr=ocr, table_rows=table_rows)), "schedule": schedule}}


def scope_summary(s: SourceRow) -> str:
    """What a source takes in, in a few words: a site's start address, or the app's title for the source, or its
    files."""
    if s.type in WRITTEN_TYPES:
        n, one = len(s.file_ids), "page" if s.type == "text" else "pushed item"
        return f"{n} {one}" if n == 1 else f"{n} {one}s"
    if s.type != "tool":
        n = len(s.file_ids)
        return f"{n} uploaded file" if n == 1 else f"{n} uploaded files"
    cfg = dict(s.config or {})
    values = json_object(cfg.get("values"))
    start = cast(list[Any], values.get("start") or [])
    if start:
        first = str(start[0]).split("://", 1)[-1].rstrip("/")
        return first if len(start) == 1 else f"{first} and {len(start) - 1} more"
    return kind_label(s)


# A source's kind in words, when its plugin's own title for it is not kept (a source made before titles were).
KIND_LABEL = {"file": "Files", "text": "Typed text", "push": "Pushed by API", "web": "Website", "tool": "App source"}


def kind_label(s: SourceRow) -> str:
    """What the source is, as the Add source dialog named it: Files, or the plugin's title for the source."""
    title = dict(s.config or {}).get("title")
    return str(title) if s.type == "tool" and title else KIND_LABEL.get(kind_of(s), str(s.type))


def ai_steps_waiting(settings: IngestSettings) -> list[str]:
    """The AI steps chosen and not yet approved by the knowledge owner; syncs run without them until then."""
    return [
        step for step in settings.strategies if step in AI_STEPS and not ai_step_allowed(settings, step, preview=False)
    ]


def written_bytes(i: ItemInput, title: str) -> tuple[bytes, str]:
    """The bytes and mime of an item written through the API: its `text` (Markdown by default, headed by its title) or
    its base64 `content`, one of the two."""
    text, content = i.get("text"), i.get("content")
    if (text is None) == (content is None):
        raise ValidationFailed("Send the item's text or its base64 content, one of the two.")
    if content is not None:
        mime = str(i.get("mime") or "")
        if not mime:
            raise ValidationFailed("Name the content's type in mime, such as application/pdf.")
        try:
            data = base64.b64decode(str(content), validate=True)
        except (ValueError, binascii.Error) as e:
            raise ValidationFailed("The content is not base64.") from e
        if not data:
            raise ValidationFailed("The content is empty.")
        return data, mime
    mime = str(i.get("mime") or "text/markdown")
    if mime not in WRITTEN_TEXT_MIMES:
        raise ValidationFailed(f"Text is one of {', '.join(WRITTEN_TEXT_MIMES)}; send other files as content.")
    body = str(text).strip()
    if not body:
        raise ValidationFailed("Write the item's text.")
    # The document takes its title from the first heading, so another heading there would replace the one given.
    if title and mime == "text/markdown" and body.split("\n", 1)[0].strip() != f"# {title}":
        body = f"# {title}\n\n{body}"
    return f"{body}\n".encode(), mime


def _written_by(s: SourceRow) -> str:
    """The trigger of the run that indexes a written item: a caller pushed it, or a person typed it."""
    return PUSHED if s.type == "push" else "manual"


def title_sent(s: SourceRow, name: str) -> str | None:
    """The title a written item's caller sent for `name`, for a type whose text cannot carry it."""
    title = json_object(dict(s.config or {}).get("titles") or {}).get(name)
    return str(title) if title else None


def with_title(config: dict[str, JsonValue], name: str, title: str) -> dict[str, JsonValue]:
    """The source's config with `title` kept for `name`, or none kept when it is empty."""
    titles = {k: v for k, v in json_object(config.get("titles") or {}).items() if k != name}
    if title:
        titles[name] = title
    return {**{k: v for k, v in config.items() if k != "titles"}, **({"titles": titles} if titles else {})}


def item_title(s: SourceRow, name: str, doc: ParsedDocument, given: str | None) -> str:
    """What an item is cited by: the title its system or the builder gave, else the document's own title, else an
    uploaded file's name (with its extension, as the item is titled while it is read or when it fails). A file's
    placeholder metadata title ("(anonymous)", "Microsoft Word - x.docx") and a workbook's first sheet name are not
    its title, so those files are cited by their name; the title is never empty."""
    if given:
        return given
    if s.type == "file":
        return own_title(doc) or PurePosixPath(name).name or name
    return doc.title or name


# A title a tool writes when the author gave none: "(anonymous)", "Untitled", "Microsoft Word - fees.docx".
PLACEHOLDER_TITLE = re.compile(
    r"^\(?\s*(anonymous|untitled|no title)\s*\)?$|^microsoft (word|excel|powerpoint) - ", re.IGNORECASE
)
SHEET_MIMES = frozenset({
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "application/vnd.ms-excel", "text/csv",
})  # fmt: skip


def placeholder_title(title: str | None) -> bool:
    """Whether a title names nothing a person knows the document by: empty or a tool's placeholder."""
    t = (title or "").strip()
    return not t or bool(PLACEHOLDER_TITLE.search(t))


def own_title(doc: ParsedDocument) -> str | None:
    """The title the document gives itself, if any: its metadata title or first heading, and for a workbook only its
    metadata title, since its first heading is its first sheet's name. The file name the reader falls back to is not."""
    title = doc.source.title if doc.source.mime_type in SHEET_MIMES else doc.title
    if placeholder_title(title) or (title or "").strip() == doc.source.filename:
        return None
    return (title or "").strip()


def kind_of(s: SourceRow) -> str:
    """The kind a source's defaults are chosen by: a plugin source whose items are one website's pages is `web`."""
    if s.type == "tool" and dict(s.config or {}).get("site"):
        return "web"
    return str(s.type)


def newest_files(s: SourceRow) -> dict[str, str]:
    """The id of the newest file the source holds under each name."""
    names: dict[str, str] = s.file_names or {}
    return {names[f]: f for f in s.file_ids if f in names}


def cleaned_reading(
    answer: ReadingAnswer, cleaning: Cleaning, repeats: list[str], *, fields: dict[str, str] | None = None
) -> tuple[ParsedDocument, list[str]]:
    """A finished reading as the text that is split, after the source's cleaning, with each paragraph's digest from
    before the lines repeated across the site are dropped, so those can be counted. Indexing, the cost estimate and a
    preview all clean here."""
    doc = parsed_of(answer, fields=fields, furniture=cleaning.furniture, main_content=cleaning.main_content)
    lines = lines_of(doc)
    if cleaning.site_repeats:
        doc = without(doc, set(repeats))
    # The split's clean step, which drops the boilerplate lines, follows the furniture switch (`split_settings`).
    return without_left_out(doc, LeaveOut(cleaning.leave_out), boilerplate=cleaning.furniture), lines


def repeats_of(s: SourceRow) -> list[str]:
    """The lines last found repeated across the source's pages."""
    found = cast(list[Any], dict(s.config or {}).get("repeats") or [])
    return [str(d) for d in found]


def _empty(doc: ParsedDocument) -> tuple[str, str]:
    """Why a read document gave nothing to index. A document whose text cleaning removed says so, with how much and
    where to turn it off: told only that it has no text, a person looks for a fault in the file."""
    if doc.pages_without_text:
        return _no_text(len(doc.pages_without_text))
    # What the source's cleaning dropped is counted on the document; the boilerplate lines go in the split.
    left, lines = clean_document(doc)
    removed = doc.removed_chars + lines
    if removed and not left.plain_text().strip():
        return ("parse", CLEANED_EMPTY.format(count=removed, characters="character" if removed == 1 else "characters"))
    return ("parse", "The document has no text to index.")


def _text_digest(doc: ParsedDocument, settings: IngestSettings, file_digest: str) -> str:
    """What two documents, or two versions of one, are compared by: their cleaned text, or with no text (a drawing) the
    file's own digest, so that two drawings are never taken for copies of each other."""
    return document_digest(doc, settings) if doc.plain_text().strip() else file_digest


def _drawing(doc: ParsedDocument) -> bool:
    """A document with no passages whose every unread page was looked at (the picture was read for words) and holds
    none: a floor plan or a photograph, which no upload could improve, so it is indexed with a warning. A page nobody
    looked at (text recognition off, an image too large to read) is not one: its words may be there."""
    pages = doc.pages_without_text
    return bool(pages) and set(pages) <= set(doc.pages_without_words)


def _pages(pages: list[int]) -> str:
    listed = ", ".join(str(p) for p in pages[:10]) + (f" and {len(pages) - 10} more" if len(pages) > 10 else "")
    return f"Page{'s' if len(pages) > 1 else ''} {listed}"


def _unread(doc: ParsedDocument, *, drawing: bool = False) -> str | None:
    """What an indexed document left unread (pages with no text that could be read), and which pages were read by
    OCR, so a person checks those against the file. `drawing` is a document with no text on any page: it has no
    passages, so it says no text was found in its pictures."""
    said: list[str] = []
    pages = doc.pages_without_text
    if pages:
        many = len(pages) > 1
        who = "them" if many else "it"
        if drawing:
            said.append(f"No text was found in the {'pictures' if many else 'picture'} of {_pages(pages).lower()}, so "
                        f"agents cannot cite {who}.")  # fmt: skip
        else:
            said.append(f"{_pages(pages)} {'have' if many else 'has'} no text that could be read, so agents cannot "
                        f"cite {who}.")  # fmt: skip
    if doc.ocr_pages:
        said.append(f"{_pages(doc.ocr_pages)} {'were' if len(doc.ocr_pages) > 1 else 'was'} read from the page picture;"
                    " check a citation from it against the file.")  # fmt: skip
    said += [w for w in doc.warnings if "was not read" not in w]
    return " ".join(said) or None


class UnknownFile(ApiError):
    status = 404
    code = "file_not_found"


# How a page was read, the one a person should check first at the front.
_READERS = ("model", "mixed", "ocr", "text")


def _reader_of(read_by: dict[tuple[str, int], str], p: Passage) -> str | None:
    """How the passage's page was read; for a passage over several pages, the reader most in need of a check. A file
    without pages is read as page 1; a passage with no page in a file of several pages says nothing, since which
    page's reader it had is not known."""
    if p.page is None and (p.item_id, 2) in read_by:
        return None
    first = p.page or 1
    how = [read_by.get((p.item_id, n)) for n in range(first, max(first, p.page_end or first) + 1)]
    return next((r for r in _READERS if r in how), how[0])


def _location(section: str, page: int | None, page_end: int | None) -> str:
    shown = page_parts(page, page_end)
    pages = f"pp. {page}-{shown['pageEnd']}" if "pageEnd" in shown else f"p. {page}" if page else ""
    return ", ".join(p for p in (pages, section) if p)


# Items an AI estimate splits, and the output tokens a questions call writes (a few short questions, up to its cap).
# A preview shows this many chunks of each side, and as many removed parts; the counts are of all of them.
PREVIEW_SHOWN = 50
A_CARD = "A document card is a short summary that a model writes from the document."
NO_READING_KEPT = "This document has no reading to try settings on. Sync its source first."
ESTIMATE_SAMPLE = 20
AI_CLEAN_CALLS = ", and for AI cleaning two or three per part of a document that has something to check"
OUTPUT_LOW, OUTPUT_HIGH = 60, 120


class CountingModel:
    """A model client for an estimate: counts each call and its prompt's tokens, and answers with nothing."""

    def __init__(self) -> None:
        self.calls = 0
        self.input_tokens = 0

    def complete(self, prompt: str, *, alias: str, max_tokens: int) -> str:
        self.calls += 1
        self.input_tokens += approx_tokens(prompt)
        return '{"questions": []}'


# FAQ units follow a piece's own units, so their positions never meet.
FAQ_POSITION = 1_000
# A draft a person may still decide: waiting, or approved before its section changed.


# A change's origin as stored, and as the API names it.
SHOWN_ORIGIN = {"sync": "source_sync", "faq": "generated_faq"}
CHANGE_ORIGINS = {shown: stored for stored, shown in SHOWN_ORIGIN.items()}


def _draft_out(ch: ChangeRow, s: SourceRow | None, kbs: list[KbRef]) -> ChangeCore:
    """An FAQ draft as the Changes queue shows it: the pair, the passage it quotes beside it, and its review state."""
    detail = detail_of(ch)
    return {
        "id": ch.id,
        "summary": str(detail.get("question") or ""),
        "origin": SHOWN_ORIGIN["faq"],
        "proposedBy": "FAQ drafts",
        "rationale": f"Drafted from {ch.title}, {ch.section or 'its text'}.",
        "documentId": ch.item_id,
        "documentTitle": ch.title,
        "sourceId": ch.source_id,
        "sourceName": s.name if s else "",
        "section": ch.section,
        "kbs": kbs,
        "fromVersion": f"v{ch.from_version}",
        "toVersion": f"v{ch.to_version}",
        "before": str(detail.get("quote") or ""),
        "after": ch.after,
        "trust": "source_changed" if ch.status == "source_changed" else "draft",
        "citedBy": [],
        "owner": s.owner if s else "",
        "canDecide": ch.status in DECIDABLE,
        "status": ch.status,
        "createdAt": _iso(ch.changed_at),
        "decidedAt": _iso(ch.decided_at) if ch.decided_at else None,
        "decidedBy": ch.decided_by,
        "decisionReason": ch.decision_reason,
        "faq": {
            "question": str(detail.get("question") or ""),
            "answer": str(detail.get("answer") or ""),
            "quote": str(detail.get("quote") or ""),
            "sectionPath": [*path] if isinstance(path := detail.get("sectionPath"), list) else [],
            "addsWords": adds_words(str(detail.get("answer") or ""), str(detail.get("quote") or "")),
        },
    }


_COMMON = frozenset((
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from", "has", "have", "how", "i",
    "if", "in", "is", "it", "its", "my", "of", "on", "or", "our", "so", "that", "the", "their", "there", "this",
    "to", "was", "we", "what", "when", "where", "which", "who", "will", "with", "you", "your", "yes", "no", "not",
    "any", "all", "may",
))  # fmt: skip


def _judged_text(p: Passage) -> str:
    """A piece as the reranker reads it: under its document and heading, since a piece such as "Led by Dana" says
    nothing about what it belongs to."""
    where = f"{p.title} — {p.section}" if p.section and p.section != p.title else p.title
    return f"{where}\n{p.text}"


def adds_words(answer: str, passage: str) -> list[str]:
    """Words of an answer its passage never uses (common words aside): a sign the answer says more than its source."""
    words = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", answer.lower())
    held = set(re.findall(r"[a-z0-9]+(?:'[a-z]+)?", passage.lower()))
    return list(dict.fromkeys(w for w in words if w not in held and w not in _COMMON and len(w) > 2))


def detail_of(change: ChangeRow) -> dict[str, JsonValue]:
    """A draft's detail (question, answer, quote, section); empty for a sync's change."""
    return change.detail or {}


def ai_steps_on(settings: IngestSettings) -> bool:
    """Whether the split will ask a model: a split AI step chosen and approved."""
    return any(
        step in SPLIT_AI_STEPS and ai_step_allowed(settings, step, preview=False) for step in settings.strategies
    )


def card_on(settings: IngestSettings) -> bool:
    """Whether a document card is written: the card step chosen and approved."""
    return "card" in settings.strategies and ai_step_allowed(settings, "card", preview=False)


def _stored_tuple(value: JsonValue) -> tuple[str, ...]:
    """A stored scope list as `tuple(value or ())` reads it: the elements as stored (a string as its letters, a
    number raising), so a scope never reads wider or narrower than it did."""
    return tuple(cast("Iterable[str]", value or ()))


def scope_of(r: Retrieval) -> Scope:
    """A base's scope from its retrieval settings: the pieces its search may return."""
    held = r.get("filters") or {}
    # dict() of a list of pairs, a string or a number reads, or raises, as it did before saves were checked.
    filters = dict(held) if isinstance(held, dict) else dict(cast("Iterable[tuple[str, JsonValue]]", held))
    # The filter decides what a search may return: a malformed one fails the search rather than widening it.
    listed = filters.get("conditions")
    conditions = [
        narrow.an_object(c, "filter condition") for c in (narrow.a_list(listed, "conditions") if listed else [])
    ]
    return Scope(
        collections=_stored_tuple(r.get("scopeCollections")),
        source_ids=_stored_tuple(r.get("scopeSourceIds")),
        tags_include=_stored_tuple(r.get("tagsInclude")),
        tags_exclude=_stored_tuple(r.get("tagsExclude")),
        include_untagged=bool(r.get("includeUntagged", True)),
        match=str(filters.get("match") or "all"),
        conditions=tuple((str(c["key"]), str(c["op"]), str(c.get("value") or "")) for c in conditions),
    )


def base_scope(retrieval: Mapping[str, JsonValue]) -> Scope:
    """The scope a search gives a base with these stored retrieval settings."""
    return scope_of(RETRIEVAL({**narrow.an_object(DEFAULT_RETRIEVAL, "retrieval"), **retrieval}))


def search_settings(bases: list[BaseRow], *, limit: int | None = None) -> Search:
    """One search over several bases: each base's own lanes, floors, weight and piece limits (`rules`), ranked in one
    list of at most `limit` pieces, else the largest base's limit. Scopes do not merge either."""
    if not bases:
        return Search(limit=limit or int(DEFAULT_RETRIEVAL["chunkLimit"]))
    settings = [RETRIEVAL({**narrow.an_object(DEFAULT_RETRIEVAL, "retrieval"), **b.retrieval}) for b in bases]
    lanes: tuple[Lane, ...] = tuple(dict.fromkeys(lane for r in settings for lane in lanes_for(str(r["searchMode"]))))
    most = max(int(r["chunkLimit"]) for r in settings)
    rules = {
        b.id: BaseRule(
            lanes_for(str(r["searchMode"])),
            float(r["threshold"]),
            float(r["meaningThreshold"]),
            float(r["hybridWeight"]),
            int(r["chunkLimit"]),
            int(r["chunksPerDocument"]),
            float(r["answerThreshold"]),
            float(r["answerMeaningThreshold"]),
            float(r["rerankThreshold"]),
        )
        for b, r in zip(bases, settings, strict=True)
    }
    return Search(
        lanes=lanes,
        threshold=min(float(r["threshold"]) for r in settings),
        meaning_threshold=min(float(r["meaningThreshold"]) for r in settings),
        weight=sum(float(r["hybridWeight"]) for r in settings) / len(settings),
        limit=limit or most,
        rules=rules,
        scopes={
            b.id: dataclasses.replace(scope_of(r), use_outdated=not cleanup.leaves_out_outdated(b.settings))
            for b, r in zip(bases, settings, strict=True)
        },
    )


def tried(b: BaseRow, trial: Trial) -> BaseRow:
    """`b` as one test query reads it: the trial's settings over the saved ones. The row is not stored."""
    sent: dict[str, JsonValue] = {
        "searchMode": trial.search_mode,
        "rerank": trial.rerank,
        "chunkLimit": trial.limit,
        "chunksPerDocument": trial.chunks_per_document,
        "threshold": trial.threshold,
        "meaningThreshold": trial.meaning_threshold,
    }
    retrieval = {**b.retrieval, **{k: v for k, v in sent.items() if v is not None}}
    settings = b.settings
    if trial.answer is not None:
        shape = "answer_with_citations" if trial.answer else "chunks"
        settings = {**(b.settings or {}), "answer": {**settings_of(b)["answer"], "shape": shape}}
    return b.model_copy(update={"retrieval": retrieval, "settings": settings})


def narrowed(how: Search, asked: Narrowed) -> Search:
    """`how` with what the request asks on top: its collection, sources, documents, tags and conditions, its limit
    where it is lower than `how`'s and its floors where they are higher, so a request never widens a search."""
    filters = asked.filters
    rules = {
        kb_id: dataclasses.replace(
            r,
            threshold=max(r.threshold, asked.threshold or 0.0),
            meaning_threshold=max(r.meaning_threshold, asked.meaning_threshold or 0.0),
        )
        for kb_id, r in how.rules.items()
    }
    return dataclasses.replace(
        how,
        rules=rules,
        limit=min(how.limit, asked.limit or how.limit),
        collection=asked.collection,
        source_ids=tuple(asked.source_ids),
        item_ids=tuple(asked.item_ids),
        tags=tuple(asked.tags),
        match=filters.match if filters else "all",
        conditions=tuple((c.key, c.op, c.value) for c in filters.conditions) if filters else (),
        verified_only=asked.verified_only,
        threshold=max(how.threshold, asked.threshold or 0.0),
        meaning_threshold=max(how.meaning_threshold, asked.meaning_threshold or 0.0),
        asked_floors={"keyword": asked.threshold or 0.0, "meaning": asked.meaning_threshold or 0.0},
    )


def left_view(entry: LeftOut) -> LeftOutView:
    p = entry.passage
    shown: LeftOutView = {
        "itemId": p.item_id,
        "title": p.title,
        "section": p.section,
        **cast(_Pages, page_parts(p.page, p.page_end)),
        "location": _location(p.section, p.page, p.page_end),
        "score": p.score,
        "lanes": p.lanes,
        "reason": entry.reason,
    }
    return shown if entry.floor is None else {**shown, "floor": entry.floor}


def found_out(found: Found, *, answer: StepUsage | None = None) -> SearchOut:
    """The search reply without `answers`, which only the search route adds; dumped with `exclude_unset`, so a key
    the search did not fill (a rewrite or rerank that was not asked for) is left out as before. `answer` is what
    writing an answer from it cost."""
    return SearchOut.model_validate(
        {
            "passages": [passage_out(p) for p in found.passages],
            "noAnswer": found.no_answer,
            "lanes": found.lanes_out(),
            "cost": {
                "embeddingTokens": found.embedding_tokens,
                **({"rewrite": found.rewrite_cost} if found.rewrite_cost is not None else {}),
                **({"rerank": found.rerank_cost} if found.rerank_cost is not None else {}),
                **({"answer": answer} if answer is not None else {}),
            },
            **({"rewrite": found.rewrite} if found.rewrite is not None else {}),
            **({"rerank": found.rerank} if found.rerank is not None else {}),
            **({"averageRelevance": average} if (average := average_relevance(found.passages)) is not None else {}),
        }
    )


def average_relevance(passages: Sequence[Passage]) -> float | None:
    """The mean match strength of `passages`, from 0 to 1, or None when none carries a score to read as a share: a
    rerank score of 10 as a share, else the better of the lane scores. The fused score only orders passages."""
    shares = [
        min(max(p.reranked / 10, 0.0), 1.0) if p.reranked is not None else min(max(p.lanes.values()), 1.0)
        for p in passages
        if p.reranked is not None or p.lanes
    ]
    return round(sum(shares) / len(shares), 4) if shares else None


def checked_retrieval(r: Json) -> Json:
    """A base's retrieval settings as saved: the steps around the search refused when they are not ones it runs."""
    if r.get("rewrite") not in REWRITE_MODES:
        raise ValidationFailed(
            f"Rewrite is one of {', '.join(REWRITE_MODES)}; expanding a question into several is not built.",
            code="invalid_retrieval",
        )
    if not isinstance(r.get("rerank"), bool):
        raise ValidationFailed("Rerank is on or off.", code="invalid_retrieval")
    if len(str(r.get("rewriteInstructions") or "")) > 1000:
        raise ValidationFailed("Keep the rewrite instruction under 1,000 characters.", code="invalid_retrieval")
    return r


class ReviewState(TypedDict):
    freshness: str
    reviewBy: str


class CopyView(TypedDict):
    title: str
    sourceName: str


class FlagView(TypedDict):
    """A flag as the API sends it (`ItemFlag` in schemas.py)."""

    id: str
    itemId: str
    kind: str
    note: str
    raisedBy: str
    raisedByName: str
    raisedAt: str
    status: str


def _flag(f: FlagRow, named: Mapping[str, str] | None = None) -> FlagView:
    return {
        "id": f.id,
        "itemId": f.item_id,
        "kind": f.kind,
        "note": f.note,
        "raisedBy": f.raised_by,
        "raisedByName": (named or {}).get(f.raised_by, f.raised_by),
        "raisedAt": f.raised_at.isoformat(),
        "status": f.status,
    }


class ItemParts(TypedDict, total=False):
    """The keys an item's reply carries only when they hold something."""

    url: str
    processedAt: str | None
    errorClass: str
    error: str | None
    warning: str
    duplicateOf: str
    duplicateCopy: CopyView
    answeringVersion: str
    folder: str
    pageCount: int
    verifiedAt: str
    retiredAt: str
    retiredByName: str
    retiredBy: str
    outdatedStillUsed: bool
    typedBy: str
    typedByName: str


class ItemView(ItemParts):
    """An item as the API sends it, keys in the order sent (a TypedDict, so the reply is the dict built): `Item` in
    schemas.py documents the same fields in another order, and reordering it would change openapi.json."""

    id: str
    sourceId: str
    externalId: str
    title: str
    mimeType: str
    path: str
    modifiedAt: str | None
    sizeBytes: int
    status: str
    chunkCount: int
    tags: list[str]
    metadata: Json
    acl: list[str]
    owner: str
    ownerName: str
    version: str
    effectiveDate: str
    freshness: str
    reviewBy: str
    reviewDue: str
    state: str
    staleReason: str
    openFlags: list[FlagView]
    sensitivity: str
    collection: str
    verified: bool
    queries30d: int
    fileId: str
    digest: str
    family: str
    versionStatus: str


class UsedBy(TypedDict):
    agentNames: list[str]
    agentsElsewhere: int
    agentsKnown: bool


class ItemCounts(TypedDict):
    itemsIndexed: int
    itemsFailed: int
    itemsPending: int


class SourceCounts(TypedDict, total=False):
    """What a base's reply reads of one source: its documents indexed and failed, its chunks, when it last synced, how
    fresh it is and whether it syncs (`source_state`, or paused). A source with no row reads as {}: no documents,
    never synced."""

    indexed: int
    failed: int
    documents: int
    chunks: int
    synced: datetime | None
    freshness: str
    state: str


class Rights(TypedDict):
    canPublish: bool
    canEdit: bool
    canDelete: bool


class EmbeddingView(TypedDict):
    model: str
    width: int
    embedded: int
    units: int
    refusal: str | None


class FileConfig(TypedDict):
    fileIds: list[str]


class SourceParts(TypedDict, total=False):
    """The keys a source's reply carries only when they hold something."""

    nextSyncAt: str | None
    lastSyncAt: str | None
    lastRunStatus: str


class SourceView(SourceParts, ItemCounts):
    """A source as the API sends it, keys in the order sent; `Source` in schemas.py documents the same fields in
    another order. Its settings sections are passed on as `wire` writes them."""

    id: str
    type: str
    name: str
    kind: str
    kindLabel: str
    feed: str
    scopeSummary: str
    # A plugin source's settings as stored (any JSON a plugin accepts), or a file source's files.
    config: Json | FileConfig
    parsing: JsonValue
    cleaning: JsonValue
    ingest: JsonValue
    rules: JsonValue
    metadataMapping: JsonValue
    aiCeiling: JsonValue
    trust: JsonValue
    aiStepsWaiting: list[str]
    waitingHosts: list[JsonValue]
    tags: list[str]
    titleFrom: str
    permissions: Json
    access: str
    schedule: Json
    health: Json
    deletedAtSource: str
    staleAfterDays: Number
    notifyOnFailure: bool
    sensitivity: str
    collection: str
    owner: str
    status: str
    usedByKbIds: list[str]
    createdAt: str | None


class SourceLink(TypedDict):
    sourceId: str
    itemsContributed: int
    rules: list[JsonValue]


class BaseAccess(TypedDict):
    members: Json
    anyApiKey: bool
    mcp: Mcp
    publicLink: Json
    documentPermissions: str


class BaseParts(TypedDict, total=False):
    lastRefreshedAt: str | None
    lastSyncAt: str | None


class BaseView(BaseParts):
    """A knowledge base as the API sends it, keys in the order sent; `KnowledgeBase` in schemas.py documents the same
    fields in another order. The settings sections are the ones `sections_of` builds, in its order."""

    id: str
    name: str
    slug: str
    templateId: str | None
    protection: str | None
    description: str
    color: str
    owner: str
    ownerName: str
    sources: list[SourceLink]
    collections: list[str]
    precedence: list[dict[str, str]]
    metadataProfile: Json
    retrieval: Json
    answer: Answer
    sync: Sync
    sourceDefaults: SourceSplit
    access: BaseAccess
    automation: str
    stats: Json
    health: str
    healthReasons: list[str]
    jobs: list[Json]
    createdAt: str | None


class BaseRowView(BaseView, UsedBy):
    """A base as the list sends it: with its sources' names and the agents citing it."""

    sourceNames: list[str]


class AttachedSource(SourceLink):
    source: SourceView
    running: bool


class DetailParts(TypedDict, total=False):
    embedding: EmbeddingView


class BaseDetailView(BaseRowView, Rights, DetailParts):
    attached: list[AttachedSource]
    syncedSources: int
    metadataKeys: list[str]
    suggestedQuestions: list[str]
    heldCount: int


class RunParts(TypedDict, total=False):
    documents: dict[str, JsonValue]
    finishedAt: str | None
    cancelledBy: str
    nextTryAt: str | None
    waiting: str
    retryReason: str


class RunView(RunParts):
    """A sync run as the API sends it, keys in the order sent. Errors and log entries are passed on as the run row
    holds them: a stored error may carry a null errorClass or message, or keys `RunError` does not name."""

    id: str
    sourceId: str
    trigger: str
    startedAt: str | None
    durationSec: float
    status: str
    counts: dict[str, int]
    phases: list[JsonValue]
    errors: list[JsonValue]
    log: list[JsonValue]
    # The try running or waited for (0 before the first), and of how many.
    attempt: int
    attempts: int


class Provisioned(TypedDict, total=False):
    """The fields of a create only the provisioning service sets."""

    templateId: str | None
    protection: str | None


class BaseInput(Provisioned, total=False):
    """A new knowledge base as `KnowledgeBaseIn` dumps it by alias, or as the seed sends it."""

    id: str | None
    name: str
    owner: str | None
    description: str
    color: str
    sourceIds: list[str]
    preset: str
    collections: list[str]
    retrieval: Json | None
    answer: Json | None
    sync: Json | None
    access: Json | None
    sourceDefaults: Json | None


class SourceInput(TypedDict, total=False):
    """A new source as `SourceIn` dumps it by alias, or as the seed and the pages and documents sources send it."""

    type: str
    name: str
    collection: str
    owner: str | None
    sensitivity: str
    access: str | None
    status: str | None
    tags: list[str]
    fileIds: list[str]
    names: dict[str, str] | None
    kbIds: list[str]
    sync: bool
    config: Json | None
    schedule: Json | None
    parsing: Json | None
    cleaning: Json | None
    ingest: Json | None
    rules: list[Json] | None
    metadataMapping: list[Json] | None
    aiCeiling: float | None
    trust: Json | None


class SourcePatchInput(TypedDict, total=False):
    """A source's patch as `SourcePatch` dumps it by alias with no nulls."""

    name: str
    values: Json
    collection: str
    owner: str
    sensitivity: str
    tags: list[str]
    schedule: Json
    parsing: Json
    cleaning: Json
    ingest: Json
    rules: list[Json]
    metadataMapping: list[Json]
    aiCeiling: float
    trust: Json


class ItemInput(TypedDict, total=False):
    """An item written through the API, as `WrittenItemIn` dumps it with no nulls."""

    name: str
    title: str
    text: str
    content: str
    mime: str
    url: str


class PluginSourceView(TypedDict):
    """A source made from a plugin's knowledge source, as `plugin_sources` sends it."""

    id: str
    name: str
    source: str
    kbIds: list[str]


class ReaderView(TypedDict):
    id: str
    name: str
    slug: str
    color: str
    health: str


class Governance(TypedDict):
    excluded: int
    held: int
    duplicates: int
    superseded: int


class LastRun(TypedDict, total=False):
    lastRunDurationSec: float


class SourceDetailView(SourceView, Rights, LastRun):
    """A source's detail page, keys in the order sent; `SourceDetail` in schemas.py documents the same fields."""

    syncRules: dict[SharedRule, RuleInForceView]
    readers: list[ReaderView]
    recentRuns: list[RunView]
    running: RunView | None
    rebuild: RunView | None
    errorGroups: list[Json]
    itemCount: int
    reindexNeeded: bool
    requiredMetadata: list[str]
    governance: Governance


class SourceRebuilt(SourceView):
    """A source after a settings change, with the rebuild the change started (None when it needs none)."""

    rebuild: RunView | None


# An app kind's app as the team has it (SourceKind.state in schemas.py).
type SourceAppState = Literal["off", "needs_sign_in_setup", "not_connected", "ready"]


class AppKindParts(TypedDict, total=False):
    """The keys a kind read from a team's app carries; a built-in kind has none of them."""

    plugin: str
    source: str
    site: bool
    files: bool
    connectionId: str | None
    needsConnection: bool
    connected: bool
    canCreate: bool
    state: SourceAppState
    mayManage: bool
    cannotCreateCode: str
    cannotCreateBecause: str
    previews: bool
    pickers: bool
    inputs: dict[str, Json]


class SourceKindView(KindDefaults, AppKindParts):
    """One kind Add source lists, keys in the order sent; `SourceKind` in schemas.py documents the same fields."""

    type: str
    group: str
    title: str
    kind: str


class KbRef(TypedDict):
    id: str
    name: str


class FaqView(TypedDict):
    question: str
    answer: str
    quote: str
    sectionPath: list[JsonValue]
    addsWords: list[str]


class Decided(TypedDict, total=False):
    """The keys a change carries once decided (an FAQ draft carries them always, null until then), and a draft's
    pair."""

    decidedAt: str | None
    decidedBy: str | None
    decisionReason: str | None
    faq: FaqView


class ChangeCore(Decided):
    """A change as `_draft_out` builds it, before its source's review state is added."""

    id: str
    summary: str
    origin: str
    proposedBy: str
    rationale: str
    documentId: str
    documentTitle: str
    sourceId: str
    sourceName: str
    section: str
    kbs: list[KbRef]
    fromVersion: str
    toVersion: str
    before: str
    after: str
    trust: str
    citedBy: list[Json]
    owner: str
    canDecide: bool
    status: str
    createdAt: str | None


class ChangeView(ChangeCore, ReviewState):
    """A change as the Changes queue sends it; `KnowledgeChange` in schemas.py documents the same fields in another
    order."""


class ChangeListView(TypedDict):
    data: list[ChangeView]
    pagination: PageJSON
    facets: dict[str, dict[str, int]]
    viewCounts: dict[str, int]


class _Pages(TypedDict, total=False):
    page: int
    pageEnd: int


class LeftOutView(_Pages):
    itemId: str
    title: str
    section: str
    location: str
    score: float
    lanes: dict[str, float]
    reason: str
    floor: NotRequired[float]


class CitationParts(TypedDict, total=False):
    page: int
    pageEnd: int
    pieceNumber: int
    readBy: str
    verified: bool
    reviewOverdue: bool


def trust_parts(p: Passage) -> CitationParts:
    """What a citation says of its document: verified and within its review date, or past that date."""
    held: CitationParts = {}
    if p.boosted:
        held["verified"] = True
    if p.review_overdue:
        held["reviewOverdue"] = True
    return held


def page_parts(page: int | None, page_end: int | None) -> CitationParts:
    """The page a piece starts on, with the last one it reaches when that is a later page. The end is left out when it
    is the same page or was never kept, so a chunk of one page reads as it did."""
    if not page:
        return {}
    return {"page": page, "pageEnd": page_end} if page_end and page_end > page else {"page": page}


def piece_parts(position: int | None) -> CitationParts:
    """A piece's number as the pieces tab shows it and a citation names it: its split position counted from 1. The one
    place the number is derived; a passage with no position has none."""
    return {"pieceNumber": position + 1} if position is not None else {}


class CitationView(CitationParts):
    n: int
    cited: bool
    documentId: str
    title: str
    section: str
    version: str
    snippet: str


class ChunkView(TypedDict):
    chunkId: str
    documentId: str
    documentTitle: str
    sourceName: str
    score: float
    lanes: dict[str, float]
    location: str
    text: str
    rejected: bool
    cited: bool
    version: str
    readBy: NotRequired[str]


class FoundParts(TypedDict, total=False):
    """`SearchOut` dumped with `exclude_unset` and without its `noAnswer`: the passages, lanes and cost, and a rewrite
    or rerank when asked."""

    passages: list[Json]
    lanes: Json
    cost: Json
    rewrite: Json | None
    rerank: Json | None
    averageRelevance: float
    noAnswer: bool
    # Why no answer was written for a base that asks for one (query_steps' reasons): the passages come back instead.
    answerSkipped: str


class QueryView(FoundParts):
    """The Playground's answer, keys in the order sent; `PlaygroundAnswer` in schemas.py documents the same fields."""

    id: str
    question: str
    matchers: list[str]
    answer: str
    citations: list[CitationView]
    chunks: list[ChunkView]
    leftOut: list[LeftOutView]
    retrievalMs: int
    synthesisMs: int
    shape: str


class TokenRange(TypedDict):
    low: int
    high: int


class AiEstimateView(TypedDict):
    steps: list[str]
    model: str
    sampledItems: int
    totalItems: int
    calls: int
    inputTokens: int
    outputTokens: TokenRange
    basis: str


class PreviewedChunk(TypedDict):
    position: int
    title: str
    section: str
    page: int | None
    pageEnd: int | None
    text: str
    tokens: int
    change: ChunkChange | None


class PreviewedChunks(TypedDict):
    count: int
    averageTokens: int
    chunks: list[PreviewedChunk]


class RemovedText(TypedDict):
    page: int
    text: str
    rule: RemovalRule


class RemovedTexts(TypedDict):
    count: int
    added: int
    blocks: list[RemovedText]


class SplitPreviewView(TypedDict):
    now: PreviewedChunks
    then: PreviewedChunks
    same: bool
    removed: RemovedTexts
    text: Json
    notApplied: list[IngestStrategy]
    notes: list[str]


class WrittenItemView(TypedDict):
    outcome: str
    item: ItemView | None
    run: NotRequired[RunView]


class AddedFileView(TypedDict):
    fileId: str
    name: str
    replaced: bool
    beside: NotRequired[str]
    alreadyHeld: NotRequired[bool]
    retired: NotRequired[bool]


class CreatedSourceView(SourceView):
    files: list[AddedFileView]


def _added(file_id: str, name: str, newest: dict[str | None, str]) -> AddedFileView:
    """One added file, `replaced` when another file holds its name in `newest`, which then holds this one. A file
    named by its folder path is `beside` a document held under its base name alone, which stays."""
    replaced = newest.get(name, file_id) != file_id
    newest[name] = file_id
    added: AddedFileView = {"fileId": file_id, "name": name, "replaced": replaced}
    folder, _, base = name.rpartition("/")
    if folder and newest.get(base, file_id) != file_id:
        added["beside"] = base
    return added


def _refuse_replacing(files: list[AddedFileView]) -> None:
    """Refuses an add that would replace documents, naming them."""
    if names := list(dict.fromkeys(f["name"] for f in files if f["replaced"])):
        more = f" and {len(names) - 5} more" if len(names) > 5 else ""
        raise Conflict(
            f"This would replace {', '.join(names[:5])}{more}: another file has the same name. Nothing was added; "
            "send it again with replace to go ahead, or under another name to keep both.",
            code="would_replace",
            details={"names": names},
        )


def _names_of(names: dict[str, str] | None, file_ids: list[str]) -> dict[str, str]:
    """The names given with an add, refused when one is for a file that is not being added or cannot be stored."""
    names = names or {}
    if others := sorted(set(names) - set(file_ids)):
        raise ValidationFailed(f"names has ids that are not in this add: {', '.join(others[:5])}.")
    if any("\x00" in n for n in names.values()):
        raise ValidationFailed("A file name cannot hold a NUL character.")
    return names


class AddedDocumentsView(TypedDict):
    sourceId: str
    files: list[AddedFileView]
    run: RunView


class SettingsUsed(TypedDict):
    preset: str
    strategies: list[IngestStrategy]
    indexedWith: JsonValue
    current: bool


class SearchedAs(TypedDict):
    kind: str
    text: str


class ChunkDetail(CitationParts):
    index: int
    tokens: int
    location: str
    kind: str
    text: str
    units: list[SearchedAs]
    metadata: Mapping[str, JsonValue]


def _chunk_detail(c: ChunkRow, searched: Mapping[str, list[SearchedAs]]) -> ChunkDetail:
    """A piece as a document's detail and its pieces page show it."""
    return {
        "index": c.position,
        "tokens": c.tokens,
        "location": _location(c.section, c.page, c.page_end),
        **page_parts(c.page, c.page_end),
        **piece_parts(c.position),
        "kind": "content",
        "text": c.text,
        # What search matches for this piece: its own text, its children and its questions.
        "units": searched.get(c.id, []),
        "metadata": c.metadata or {},
    }


class Allowed(TypedDict, total=False):
    allowed: list[JsonValue]


class VersionDetail(Allowed):
    itemId: str
    title: str
    version: str
    effectiveDate: str
    status: str
    digest: str
    sourceName: str


class ItemDetail(TypedDict):
    content: str
    chunks: list[ChunkDetail]
    revisions: list[Json]
    versions: list[VersionDetail]


class ItemDetailView(ItemView):
    """An item's page, keys in the order sent; `ItemWithDetail` in schemas.py documents the same fields."""

    reading: Json | None
    settingsUsed: SettingsUsed
    sourceName: str
    sourceType: str
    detail: ItemDetail


class SplitFaq(TypedDict):
    """The FAQ pairs a split drafted, and the digest of each of its sections; both empty when no FAQ step ran."""

    pairs: list[FaqPair]
    sections: list[str]


class HeldVersion(TypedDict):
    """A version a sync built and held for review: the rows approving it writes."""

    item: ItemWrite
    version: VersionWrite
    chunks: list[PieceWrite]
    # Absent from a version held before its pairs were kept with it.
    faq: NotRequired[SplitFaq]


HELD_VERSION = TypeAdapter(HeldVersion)


def _faq_of(result: SplitResult) -> SplitFaq:
    return SplitFaq(pairs=result.pairs, sections=result.section_digests)


# The status a decision leaves a change in.
DECIDED_AS = {"approve": "approved", "reject": "rejected"}


def _decided_before(status: str, decision: str) -> bool:
    """False for a change closed as `decision` asks, which leaves nothing to write; any other closed one is refused."""
    if status == DECIDED_AS.get(decision):
        return False
    if status == "superseded":
        raise Conflict(
            "The document changed or was deleted since, so nothing was decided. Look at it again.",
            code="document_changed",
        )
    raise Conflict(f"That draft is {status}; there is nothing to decide.", code="draft_decided")


def _not_all_decided(decision: str, decided: list[str], refused: dict[str, ApiError]) -> ApiError:
    """The error for changes not all decided, naming in `details` the ones that are and why the others are not. One
    change asked about alone is refused with its own error."""
    first = next(iter(refused.values()))
    details = {
        "decided": decided,
        "refused": [{"id": i, "code": e.code, "message": e.message} for i, e in refused.items()],
    }
    if not decided and len(refused) == 1:
        first.details = {**(first.details or {}), **details}
        return first
    done = DECIDED_AS.get(decision, decision)
    return Conflict(
        f"{len(decided)} {done}, {len(refused)} not. {first.message}", code="some_not_decided", details=details
    )


def _json_safe(value: object) -> JsonValue:
    """A held version as JSON: datetimes kept as {"$at": iso} so they come back as datetimes."""
    if isinstance(value, datetime):
        return {"$at": value.isoformat()}
    if isinstance(value, FaqPair):
        return value.model_dump()
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in cast(dict[object, object], value).items()}
    if isinstance(value, list | tuple):
        return [_json_safe(v) for v in cast(list[object], value)]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    raise TypeError(f"a held version holds no {type(value).__name__}")


def _from_json_safe(value: JsonValue) -> object:
    if isinstance(value, dict):
        if set(value) == {"$at"}:
            return datetime.fromisoformat(str(value["$at"]))
        return {k: _from_json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_json_safe(v) for v in value]
    return value


def _keys(model: type[BaseModel]) -> set[str]:
    return {f.alias or name for name, f in model.model_fields.items()}


def tool_name(slug: str) -> str:
    """The MCP tool a base is offered as until someone names it: search_<slug>, cut to the 64 characters allowed."""
    return f"search_{slug}"[:64].rstrip("_") or "search_knowledge"


def settings_of(b: BaseRow, *, table_rows: bool = True) -> Sections:
    """Every settings section of a base as it applies (`sections_of`)."""
    return sections_of(b.slug, b.retrieval, b.settings, table_rows=table_rows)


def rows_turned_off(saved: Json | None, sent: JsonValue, *, table_rows: bool) -> bool:
    """Whether a base keeps Table rows off after a save that sends `sent` (its source defaults, or None) over the
    `saved` settings: a save naming exactly the old steps while rows are the default is a person turning them off, one
    naming other steps turns them on, and one naming no steps keeps what the base had. While the kill switch is off
    the old steps are what every base reads, so a save of them then is no one's choice."""
    held = bool((saved or {}).get(TABLE_ROWS_OFF))
    steps = sent.get("strategies") if isinstance(sent, dict) else None
    if steps is None:
        return held
    old = steps == LEGACY_DOCUMENTS_SPLIT
    return old if table_rows else held and old


def rows_turned_on(saved: Json | None, sent: JsonValue, *, table_rows: bool) -> bool:
    """The mirror of `rows_turned_off`, for an install whose default is off: whether a base keeps Table rows on after
    a save that sends `sent` over the `saved` settings. A save naming exactly the steps with rows while the default is
    off is a person turning them on, one naming other steps turns that off, and one naming no steps keeps what the base
    had. While rows are the default those steps are what every base reads, so a save of them then is no one's choice."""
    held = bool((saved or {}).get(TABLE_ROWS_ON))
    steps = sent.get("strategies") if isinstance(sent, dict) else None
    if steps is None:
        return held
    chosen = steps == FILE_SPLIT
    return held and chosen if table_rows else chosen


def sections_of(slug: str, retrieval: Json, saved: Json | None, *, table_rows: bool = True) -> Sections:
    """Every settings section of a base as it applies: the defaults under what the base stored, with keys it no longer
    keeps left out. A base saved before the answer section existed keeps the answer shape and no-answer message it held
    in its retrieval settings. `table_rows` is the kill switch (settings.kb_table_rows_default): while it is off the
    default source steps are the old ones, and a base holding either default list reads them, unless a person turned
    Table rows on for it (`tableRowsOn`, set by `rows_turned_on`)."""
    held = dict(retrieval)
    out: Json = {
        "retrieval": {
            k: v
            for k, v in {**narrow.an_object(DEFAULT_RETRIEVAL, "retrieval"), **held}.items()
            if k in _keys(RetrievalSettings)
        }
    }
    earlier: Json = {}
    if held.get("answerShape") == "chunks":
        earlier["shape"] = "chunks"
    if held.get("noAnswerMessage"):
        earlier["noAnswerMessage"] = str(held["noAnswerMessage"])
    for name, default in narrow.an_object(DEFAULT_SETTINGS, "settings").items():
        given = {**(earlier if name == "answer" else {}), **narrow.an_object((saved or {}).get(name) or {}, name)}
        floor: Json = dict(narrow.an_object(default, name))
        if name == "sourceDefaults":
            steps = given.get("strategies")
            if not table_rows:
                # The old steps are the default here. A base made while rows were the default saved the steps with
                # rows as its default, so they are read as unset too, unless a person's turning them on is on record.
                floor["strategies"] = [*LEGACY_DOCUMENTS_SPLIT]
                chose_rows = steps == FILE_SPLIT and bool((saved or {}).get(TABLE_ROWS_ON))
                if steps in (LEGACY_DOCUMENTS_SPLIT, FILE_SPLIT) and not chose_rows:
                    del given["strategies"]
            elif steps == LEGACY_DOCUMENTS_SPLIT and not (saved or {}).get(TABLE_ROWS_OFF):
                # Every base saved its default steps with the rest of its settings, so one holding the steps from
                # before table rows, with no person's turning them off on record, never chose them: it reads the
                # current default, and its new sources are not kept off rows.
                del given["strategies"]
        out[name] = {k: v for k, v in {**floor, **given}.items() if k in _keys(SECTIONS[name])}
    access = narrow.an_object(out["access"], "access")
    out["access"] = {"mcp": {"toolName": tool_name(slug), **dict(narrow.an_object(access.get("mcp") or {}, "mcp"))}}
    return SECTIONS_READ(out)


def settled(current: Sections, given: Mapping[str, JsonValue]) -> Sections:
    """The sections after a change: each section sent merges over the stored one (the keys sent change, the rest stay)
    and is checked whole. A key a section does not keep, or a value out of range, is 400 `invalid_settings`."""
    now = narrow.an_object(current, "settings")
    out = dict(now)
    for name, model in SECTIONS.items():
        sent = given.get(name)
        if sent is None:
            continue
        patch = json_object(sent)
        if not isinstance(sent, dict):
            raise ValidationFailed(f"{name} is an object of settings.", code="invalid_settings")
        merged: Json = {**narrow.an_object(now[name], name), **patch}
        if name == "access" and isinstance(patch.get("mcp"), dict):
            merged["mcp"] = {**narrow.an_object(current["access"]["mcp"], "mcp"), **json_object(patch["mcp"])}
        if name == "retrieval":
            checked_retrieval(merged)
        try:
            out[name] = model.model_validate(merged).model_dump(by_alias=True, mode="json")
        except ValidationError as e:
            raise ValidationFailed(_refusal(name, e), code="invalid_settings") from e
        if name == "sourceDefaults":
            try:
                validate_settings(IngestSettings.model_validate(out[name]))
            except InvalidIngestError as e:
                raise ValidationFailed(str(e), code="invalid_settings") from e
    return SECTIONS_READ(out)


def _refusal(section: str, e: ValidationError) -> str:
    first = e.errors()[0]
    where = ".".join(str(p) for p in first["loc"])
    if first["type"] == "extra_forbidden":
        return f"A knowledge base's {section} settings have no {where}."
    return f"{section}.{where}: {first['msg']}"


def passage_out(p: Passage) -> PassageOut:
    return PassageOut.model_validate(
        {
            "kbId": p.kb_id,
            "itemId": p.item_id,
            "version": f"v{p.version}",
            "title": p.title,
            "section": p.section,
            **page_parts(p.page, p.page_end),
            "location": _location(p.section, p.page, p.page_end),
            **({"chunkIndex": p.position} if p.position is not None else {}),
            **piece_parts(p.position),
            "snippet": p.snippet,
            "text": p.text,
            "score": p.score,
            **({"fileId": p.file_id} if p.file_id else {}),
            **({"url": p.url} if p.url else {}),
            "matched": p.matched,
            "lanes": p.lanes,
            "verified": p.verified,
            **({"reviewOverdue": True} if p.review_overdue else {}),
            **({"trust": p.trust} if p.trust != "normal" else {}),
            **({"reranked": p.reranked} if p.reranked is not None else {}),
        }
    )
