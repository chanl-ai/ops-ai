"""kb-service's request and response models, matching apps/console/src/lib/types/knowledge.ts. Nested settings the
console owns the shape of (retrieval, access, ingest) are documented as objects; their defaults live in service.py."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal, cast

from pydantic import Field, StringConstraints, model_validator

from ops_contracts.chat import StepUsage
from ops_service_kit.errors import ValidationFailed
from ops_service_kit.http import Envelope, In, Json, JsonValue, ListResult, Out
from ops_service_kit.names import Name

from .item_text import ChunkChange, RemovalRule
from .query_steps import RERANK_MAX
from .retrieval import POOL_PER_ITEM

# `Json` types a body's section, patch or stage settings: keys checked as a whole by the service (settings sections,
# source stages), so any JSON object.


class _Section(Out):
    """One section of a base's stored settings, validated on a save and answered as it is stored. A field it does not
    keep is refused (`invalid_settings`), so a caller never saves a value nothing reads; the defaults and presets are
    service.py's."""


class FilterCondition(_Section):
    id: str = ""
    key: str = Field(min_length=1, max_length=120)
    op: Literal["is", "is_not", "one_of", "before", "after", "exists"]
    value: str = Field(default="", max_length=500)


class FilterGroup(_Section):
    match: Literal["all", "any"] = "all"
    conditions: list[FilterCondition] = Field(default_factory=list[FilterCondition], max_length=20)


CHUNKS_PER_DOCUMENT = (
    f"At most this many of the passages returned come from one document, from 1 to {POOL_PER_ITEM}: a rerank scores at "
    f"most {POOL_PER_ITEM} passages of a document, so no search has more of one to return."
)


class RetrievalSettings(_Section):
    """How a search of the base runs (retrieval.py) and which of its pieces it may return."""

    search_mode: Literal["keyword", "meaning", "hybrid"]
    hybrid_weight: float = Field(ge=0, le=1)
    rerank: bool
    chunk_limit: int = Field(ge=1, le=50)
    chunks_per_document: int = Field(ge=1, le=POOL_PER_ITEM, description=CHUNKS_PER_DOCUMENT)
    threshold: float = Field(ge=0, le=1)
    meaning_threshold: float = Field(ge=0, le=1)
    # The higher floor of each lane: when no passage reaches either, a search without a rerank says `noAnswer`.
    answer_threshold: float = Field(ge=0, le=1)
    answer_meaning_threshold: float = Field(ge=0, le=1)
    # The lowest score of a rerank, of 10, a passage is returned with.
    rerank_threshold: float = Field(ge=0, le=RERANK_MAX)
    rewrite: str
    rewrite_instructions: str
    query_model: str
    # Empty: every collection and every source the base reads.
    scope_collections: list[str]
    scope_source_ids: list[str]
    tags_include: list[str]
    tags_exclude: list[str]
    include_untagged: bool
    filters: FilterGroup


class AnswerSettings(_Section):
    """What the base gives back to an agent's turn: an answer with citations or the pieces alone, whether an answer
    citing none of its pieces is withheld, whether a question naming a subject no cited piece mentions is declined
    (the check reads English nouns, so a base in another language turns it off), and what is said when nothing is
    found. The model, temperature, length and instructions are the agent's."""

    shape: Literal["answer_with_citations", "chunks"]
    withhold_uncited: bool
    decline_other_subjects: bool = True
    no_answer_message: str = Field(min_length=1, max_length=500)


class SyncSettings(_Section):
    """How the syncs of the base's sources treat what they find: a changed version applied at once or held in Changes
    for review, an item removed at its source taken out of search or kept and flagged, when an item is stale, and
    whether the owner is told when a sync keeps failing."""

    changes: Literal["apply", "review"]
    removed_at_source: Literal["remove", "keep"]
    stale_after_days: int = Field(ge=1, le=3650)
    notify_on_failure: bool
    # Off: documents marked outdated are searched and cited like any other.
    leave_out_outdated: bool
    # Stored for the unanswered-questions list; nothing records questions yet.
    keep_unanswered_questions: bool


class McpAccess(_Section):
    enabled: bool
    tool_name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")


class AccessSettings(_Section):
    """Who may search a base is its whole team; what is stored is whether it is offered as an MCP tool, and its name."""

    mcp: McpAccess


class SourceDefaults(_Section):
    """How a new source of the base splits its documents; each source keeps its own copy, changed on the source. AI
    steps are refused here: they need an estimate and an approval per source."""

    strategies: list[Literal["structure", "fixed", "context_headers", "parent_child", "table_rows", "clean"]]
    size: int
    overlap: int
    child_size: int
    join_sections: bool = Field(
        default=True, description="Join neighbouring short sections while they fit in the chunk size together."
    )


class PrecedenceRule(Out):
    """A rule choosing between two returned pieces on one topic; the index applies one: a newer version wins."""

    id: str
    label: str
    kind: str
    winner: str
    loser: str


class MetadataProfile(Out):
    required: list[str]


class AccessMembers(Out):
    mode: str
    principals: list[str]


class PublicLink(Out):
    enabled: bool
    slug: str
    answer_style: str
    rate_limit: int
    show_source_links: bool


class KbAccess(Out):
    """What the console shows of who may search a base: the stored MCP offer beside the fixed facts of the team."""

    members: AccessMembers
    any_api_key: bool
    mcp: McpAccess
    public_link: PublicLink
    document_permissions: str


class KbStats(Out):
    documents: int
    chunks: int
    failures: int
    stale: int
    queries7d: int = Field(alias="queries7d")
    queries_change7d: int = Field(alias="queriesChange7d")
    no_answer_rate: int
    median_latency_ms: int


class IndexJob(Out):
    id: str
    started_at: str
    duration_sec: float
    processed: int
    failed: int
    status: str
    trigger: str


class IndexingProgress(Out):
    done: int
    total: int
    task_id: str


class ScheduleManual(Out):
    kind: Literal["manual"]


class ScheduleHourly(Out):
    kind: Literal["hourly"]
    every: int


class ScheduleDaily(Out):
    kind: Literal["daily"]
    time: str
    tz: str


class ScheduleWeekly(Out):
    kind: Literal["weekly"]
    time: str
    tz: str
    day: str


SourceSchedule = Annotated[
    ScheduleManual | ScheduleHourly | ScheduleDaily | ScheduleWeekly, Field(discriminator="kind")
]


class SourceParsing(Out):
    ocr: Literal["off", "auto", "always"]
    tables: bool
    vision: bool
    read_again: bool = False


class SourceCleaning(Out):
    furniture: bool
    main_content: bool
    site_repeats: bool
    duplicates: Literal["flag", "skip"]
    # Texts left out wherever the source's documents hold the same words.
    leave_out: list[str]


class IngestColumn(Out):
    name: str
    role: Literal["searchable", "metadata", "ignored"]
    key: bool


class IngestApproval(Out):
    status: Literal["not_needed", "pending", "approved"]
    approved_steps: list[str]
    requested_by: str | None
    decided_by: str | None
    decided_at: str | None


class SourceIngest(Out):
    preset: str
    strategies: list[str]
    size: int
    overlap: int
    child_size: int
    join_sections: bool = Field(
        default=False, description="Whether neighbouring short sections are joined while they fit in the chunk size."
    )
    questions_per_section: int
    columns: list[IngestColumn]
    model: str
    approval: IngestApproval


class SourceRule(Out):
    id: str
    kind: Literal["include", "exclude"]
    field: Literal["path", "title", "mime", "modified_after", "size_under"]
    value: str


class SourceMetadataMapping(Out):
    key: str
    from_: str = Field(alias="from")


class SourceTrustRule(Out):
    field: Literal["path", "title"]
    value: str
    level: Literal["high", "normal", "low"]


class SourceTrust(Out):
    """How far the source's documents are trusted. A search puts the more trusted of the pieces that answer first."""

    level: Literal["high", "normal", "low"]
    # Documents with another level, by path or title; the first that matches decides.
    rules: list[SourceTrustRule]


class SourceStages(Out):
    """The stages' settings of a source, or of a kind's defaults: what a sync applies."""

    parsing: SourceParsing
    cleaning: SourceCleaning
    ingest: SourceIngest
    rules: list[SourceRule]
    metadata_mapping: list[SourceMetadataMapping]
    ai_ceiling: float
    trust: SourceTrust


class KnowledgeBaseIn(In):
    # A caller-chosen id, for knowledge bases that agents were granted before they moved here; kb-service makes one.
    id: str | None = Field(default=None, pattern=r"^kb_[a-z0-9_]{1,60}$")
    name: Name
    # Set by the provisioning service only.
    template_id: str | None = Field(default=None, min_length=1, max_length=120)
    protection: Literal["system", "managed"] | None = None
    owner: str | None = None
    description: str = ""
    color: str = "blue"
    source_ids: list[str] = Field(default=[])
    # Fills every settings section as a starting point; `raw` is shown as "Search only". The base does not remember it.
    preset: Literal["balanced", "precise", "raw"] = "balanced"
    collections: list[str] = Field(default=[])
    # Values over the preset's, section by section, checked as a patch is.
    retrieval: Json | None = None
    answer: Json | None = None
    sync: Json | None = None
    access: Json | None = None
    source_defaults: Json | None = None


class KnowledgeBasePatch(In):
    # Set by the provisioning service only.
    template_id: str | None = Field(default=None, min_length=1, max_length=120)
    protection: Literal["system", "managed"] | None = None
    name: Name | None = None
    owner: str | None = None
    description: str | None = None
    color: str | None = None
    collections: list[str] | None = None
    # Sent by the console's settings form; not kept yet, so accepted and ignored.
    precedence: list[Json] | None = None
    metadata_profile: Json | None = None
    # Each section merges over what is stored: the keys sent change, the rest stay.
    retrieval: Json | None = None
    answer: Json | None = None
    sync: Json | None = None
    access: Json | None = None
    source_defaults: Json | None = None


class AttachIn(In):
    source_ids: list[str]


# The name to keep a file's document under, by file id, such as its path inside an added folder. Files keeps base
# names only.
FileNames = dict[str, Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]] | None


class SourceIn(In):
    type: str
    name: Name
    collection: str = ""
    owner: str | None = None
    sensitivity: str = "internal"
    # Who reads the source's documents. `team` (everyone on the team that uses the base) is the only value and what
    # leaving it out means; any other is refused 400 by the service, which a `Literal` here would answer 422.
    access: str | None = None
    status: str | None = None
    tags: list[str] = Field(default=[])
    file_ids: list[str] = Field(default=[])
    names: FileNames = None
    kb_ids: list[str] = Field(default=[])
    sync: bool = False
    # A "tool" source's plugin and source names: {"plugin": "opsai.salesforce", "source": "articles"}. Any
    # values: the console's Add source sends its whole draft config for every type, and only a tool source reads it.
    config: dict[str, JsonValue] | None = None
    # Each stage's settings (source_settings.py), over the kind's defaults; validated as a whole.
    schedule: Json | None = None
    parsing: Json | None = None
    cleaning: Json | None = None
    ingest: Json | None = None
    rules: list[Json] | None = None
    metadata_mapping: list[Json] | None = None
    # The most one sync may spend on model calls for its AI steps ($5 by default).
    ai_ceiling: float | None = Field(default=None, ge=0.1, le=500.0)
    # {"level": high, normal or low, "rules": [{"field": path or title, "value", "level"}]}; read at each question.
    trust: Json | None = None


class KbSourceLink(Out):
    source_id: str
    items_contributed: int
    rules: list[SourceRule]


class KnowledgeBase(Out):
    id: str
    name: str
    slug: str
    # From the provisioning service: the template it was made from, and `system` or `managed`; null otherwise.
    template_id: str | None = None
    protection: Literal["system", "managed"] | None = None
    description: str
    color: str
    owner: str
    # The owner's display name, read from platform-service; "Former member" when the workspace no longer knows them.
    owner_name: str
    sources: list[KbSourceLink]
    collections: list[str]
    precedence: list[PrecedenceRule]
    metadata_profile: MetadataProfile
    retrieval: RetrievalSettings
    answer: AnswerSettings
    sync: SyncSettings
    source_defaults: SourceDefaults
    access: KbAccess
    # suggest when the sync settings hold changes for review, act when they apply them.
    automation: str
    stats: KbStats
    health: str
    health_reasons: list[str]
    # When an index last changed what the base holds.
    last_refreshed_at: str | None = None
    # When its sources were last read: the newest of their syncs.
    last_sync_at: str | None = None
    indexing: IndexingProgress | None = None
    jobs: list[IndexJob]
    created_at: str


class KnowledgeBaseRow(KnowledgeBase):
    source_names: list[str]
    # Agents of the caller's team citing the base; agents of other teams are counted; `agentsKnown` is false when
    # agents-service could not say.
    agent_names: list[str]
    agents_elsewhere: int = 0
    agents_known: bool = True


class RunPhase(Out):
    """One stage of a run and the time it took over all the run's documents: reading, cleaning, splitting and
    embedding, in that order, each only when the run did it. A run from before stages were timed has none."""

    name: str
    duration_ms: int
    status: Literal["done", "running", "skipped", "failed"]


class RunError(Out):
    """One failure a run recorded: the step (list, get, store or parse), its class and message, and the item when one
    was reached (a listing failure names none; an app's item may have no title)."""

    item_id: str | None = None
    item_title: str | None = None
    phase: str
    error_class: str
    message: str


class RunDocument(Out):
    item_id: str
    title: str
    change: Literal["added", "updated", "removed"]


class RunDocuments(Out):
    """The documents a sync changed: how many, and the first 200 of them."""

    total: int
    rows: list[RunDocument]


class SyncRun(Out):
    id: str
    source_id: str
    trigger: str
    started_at: str
    duration_sec: float
    status: str
    counts: dict[str, int]
    phases: list[RunPhase]
    errors: list[RunError]
    log: list[str]
    # Left out on a rebuild and on a run from before it was kept.
    documents: RunDocuments | None = None
    # A run in the background (a rebuild after a settings change): when it ended, and who asked it to stop.
    finished_at: str | None = None
    cancelled_by: str | None = None
    # A run waiting for or on a try: which, of how many, and when a failed one is tried again.
    attempt: int | None = None
    attempts: int | None = None
    next_try_at: str | None = None
    # What a queued run waits for, and why its last try failed, while another is due.
    waiting: Literal["worker", "run"] | None = None
    retry_reason: str | None = None


class SkippedSource(Out):
    """A source of the base that a refresh did not sync, and why. A source the caller may not see has no `name`."""

    source_id: str
    name: str | None
    reason: str


class RefreshRuns(Envelope[list[SyncRun]]):
    """A refresh's reply: the run of each source it synced and, beside them, the sources it skipped."""

    skipped: list[SkippedSource]


class FileSourceConfig(Out):
    file_ids: list[str]


class ToolSourceConfig(Out):
    """What an app's source keeps of its settings for the screen: the plugin and source it reads, its tools and
    connection, and the values it was set up with."""

    plugin: str | None
    source: str | None
    title: str | None
    list_tool: str | None
    get_tool: str | None
    connection_id: str | None
    # needs_reconnect while its connection waits to be signed in again.
    paused: bool | str | None
    site: bool | None
    # The source's own settings, shaped by what its plugin declares for them (start addresses, sites, spaces), so any
    # JSON value a plugin accepts.
    values: dict[str, JsonValue] | None


class WaitingHost(Out):
    host: str
    run_key: str | None


class SourcePermissions(Out):
    mode: str


class SourceHealth(Out):
    state: Literal["needs_reconnect", "failing", "healthy", "never"]
    last_good_sync_at: str | None = None
    failing_since: str | None = None
    days_failing: int
    failed_runs: int
    tombstoned: int
    # Any of the source's documents failed to index, beside `state`, which stays as it was so older clients still read
    # it: a source can be healthy and degraded at once.
    degraded: bool


class ErrorGroup(Out):
    message: str
    count: int


class Governance(Out):
    excluded: int
    held: int
    duplicates: int
    superseded: int


class Source(Out):
    id: str
    type: str
    # file, web (a plugin source of one site's pages) or tool.
    kind: str
    # The kind in words: Files, or the plugin's title for the source (what Add source offered it as).
    kind_label: str
    # Whether a person adds its documents by hand (files, typed pages) or something outside keeps feeding them
    # (store.document_list.feed_of).
    feed: Literal["uploaded", "synced"]
    name: str
    scope_summary: str
    config: ToolSourceConfig | FileSourceConfig
    parsing: SourceParsing
    cleaning: SourceCleaning
    ingest: SourceIngest
    # The most one sync may spend on model calls for its AI steps.
    ai_ceiling: float = 5.0
    trust: SourceTrust
    # The AI steps chosen and not yet approved by the knowledge owner; syncs run without them until then.
    ai_steps_waiting: list[str]
    # Each host of the source's own site an admin has yet to approve (`host`, and `runKey`, the Security task it waits
    # on when the account's policy asks Security); syncs answer 409 host_waiting until none is left.
    waiting_hosts: list[WaitingHost]
    rules: list[SourceRule]
    metadata_mapping: list[SourceMetadataMapping]
    tags: list[str]
    title_from: str
    permissions: SourcePermissions
    # Who reads the source's documents: `team`, everyone on the team that uses the base.
    access: str
    schedule: SourceSchedule
    deleted_at_source: str
    stale_after_days: int
    notify_on_failure: bool
    sensitivity: str
    collection: str
    owner: str
    status: str
    items_indexed: int
    items_failed: int
    items_pending: int
    last_sync_at: str | None = None
    last_run_status: str | None = None
    used_by_kb_ids: list[str]
    created_at: str
    # The rebuild a settings save started in the background, on the save's reply and on the source until it ends.
    rebuild: SyncRun | None = None
    # When the schedule next syncs it, and its health in one place (state, last good sync, days failing, tombstones).
    next_sync_at: str | None = None
    health: SourceHealth


class NamedRef(Out):
    id: str
    name: str


class PluginSource(Out):
    # A source the team made from a plugin's knowledge source, for the app's resource list.
    id: str
    name: str
    source: str
    kb_ids: list[str]


class KbSourceView(KbSourceLink):
    source: Source
    # A sync or rebuild holds the source now.
    running: bool = False


class EmbeddingCoverage(Out):
    model: str
    width: int
    embedded: int
    units: int
    # Why the model refused the team's last embedding call (alias_not_found, budget_exceeded, ...); None once one has
    # answered. While it is set, search runs on keywords alone.
    refusal: str | None = None


class KnowledgeBaseDetail(KnowledgeBaseRow):
    attached: list[KbSourceView]
    # How many of `attached` keep feeding it (`Source.feed` is synced): the Sources tab's count.
    synced_sources: int
    # How many of the base's units have a vector of the environment's model; absent with no embedding model.
    embedding: EmbeddingCoverage | None = None
    metadata_keys: list[str]
    suggested_questions: list[str]
    held_count: int
    # What the caller may do with it, from the write routes' own check.
    can_edit: bool | None = None
    can_delete: bool | None = None
    can_publish: bool | None = None


class Reader(Out):
    id: str
    name: str
    slug: str
    color: str
    health: str


class RuleInForce(Out):
    """A sync rule as syncs of the source apply it. Bases that share a source share one rule per document, the
    strictest: `bases` are the ones that set it, of those the caller may read; `setInAnotherBase` when it is set only
    in a base the caller may not read."""

    value: bool | int | str
    bases: list[NamedRef]
    set_in_another_base: bool


class SyncRulesInForce(Out):
    changes: RuleInForce
    removed_at_source: RuleInForce
    stale_after_days: RuleInForce
    notify_on_failure: RuleInForce


class SourceRow(Source):
    used_by: list[NamedRef]
    running: bool
    sync_rules: SyncRulesInForce


class SourceDetail(Source):
    sync_rules: SyncRulesInForce
    readers: list[Reader]
    last_run_duration_sec: float | None = None
    running: SyncRun | None = None
    recent_runs: list[SyncRun]
    error_groups: list[ErrorGroup]
    item_count: int
    reindex_needed: bool
    required_metadata: list[str]
    governance: Governance
    # What the caller may do with it, from the write routes' own check.
    can_edit: bool | None = None
    can_delete: bool | None = None
    can_publish: bool | None = None


class DuplicateCopy(Out):
    """The item a duplicate repeats, named as the caller knows it."""

    title: str
    source_name: str


class ItemFlag(Out):
    id: str
    item_id: str
    kind: str
    note: str
    raised_by: str
    # The person's name; what was stored while the directory cannot answer.
    raised_by_name: str
    raised_at: str
    status: str


class Item(Out):
    id: str
    source_id: str
    external_id: str
    title: str
    mime_type: str
    path: str
    modified_at: str
    processed_at: str | None = None
    size_bytes: int
    status: str
    error_class: str | None = None
    error: str | None = None
    warning: str | None = None
    # The newer item with the same cleaned text, which search returns instead of this one.
    duplicate_of: str | None = None
    # That item's title and source; absent when the caller's team cannot see it.
    duplicate_copy: DuplicateCopy | None = None
    # Where a fetched item sits at its source: a library folder, a space's page tree.
    folder: str | None = None
    # Its address at its source, which a citation links to: a fetched page's, or the url a pushed item was sent with.
    url: str | None = None
    chunk_count: int
    tags: list[str]
    metadata: dict[str, str]
    acl: list[str]
    owner: str
    # The owner's display name, read from platform-service: "Former member" when the workspace no longer knows them,
    # text typed as an owner (a team's name) as written, and the stored value while the directory cannot answer.
    owner_name: str
    # Who typed a typed page's newest file, and their name as `owner_name` is worked out. Absent for anything else,
    # and for a page typed before this was kept.
    typed_by: str | None = None
    typed_by_name: str | None = None
    version: str
    # The earlier version search still answers from while the newest file is being read or has failed, else absent.
    answering_version: str | None = None
    effective_date: str
    review_by: str
    # fresh, stale (its source missed its schedule) or no_schedule (the source only syncs when asked).
    freshness: str
    sensitivity: str
    collection: str
    verified: bool
    queries30d: int = Field(alias="queries30d")
    page_count: int | None = None
    file_id: str | None = None
    digest: str
    family: str
    version_status: str
    # When a person verified it, kept after the review date passes.
    verified_at: str | None = None
    retired_at: str | None = None
    retired_by_name: str | None = None
    retired_by: str | None = None
    # On one outdated document's page: a base reading it turned "Leave out outdated documents" off.
    outdated_still_used: bool | None = None
    # The day its review is due, blank with none. `review_by` stays the source's next sync.
    review_due: str
    # One of retired, outdated, check_requested, verification_expired, stale, verified, unverified.
    state: str
    # Why `freshness` is stale: "Sync overdue" or "Review overdue"; blank otherwise.
    stale_reason: str
    open_flags: list[ItemFlag]


class DocumentRow(Item):
    source_name: str
    # Its source's `feed`: an uploaded document changes only when it is added again.
    feed: Literal["uploaded", "synced"]
    # What the document is, for the Documents table's Type column and filter (store.document_list.doc_type).
    doc_type: Literal["pdf", "word", "spreadsheet", "slides", "web", "text", "typed", "app", "other"]


class RetireIn(In):
    reason: str = Field(default="", max_length=500)


class BulkIn(In):
    """One action on many documents. `until` goes with verify, `owner` with owner, `reviewDue` with review."""

    ids: list[str] = Field(min_length=1)
    action: Literal["verify", "owner", "review", "retire", "restore"]
    until: date | None = None
    owner: str | None = None
    review_due: date | None = None


class BulkResult(Out):
    id: str
    title: str | None = None
    ok: bool
    code: str | None = None
    message: str | None = None


class BulkOut(Out):
    results: list[BulkResult]
    done: int
    skipped: int


class DocumentList(ListResult[DocumentRow]):
    # The most documents one bulk action takes, as this install set it.
    bulk_max: int


class ItemUnit(Out):
    """What search matches for a piece: its own text (`self`), a child, or a question written for it."""

    kind: str
    text: str


class ItemChunk(Out):
    index: int
    # The number the pieces tab shows and a citation names: the index counted from 1.
    piece_number: int
    tokens: int
    location: str
    page: int | None = None
    # The last page the text reaches, only when it is a later one than `page`.
    page_end: int | None = None
    kind: str
    text: str
    units: list[ItemUnit]
    # The source's own fields for the document, as its metadata mapping kept them.
    metadata: dict[str, JsonValue]


class ItemRevision(Out):
    """An edit to the document; nothing records edits yet, so the list is empty."""

    n: int
    author: str
    date: str
    size_delta: int
    note: str | None = None


class ItemVersion(Out):
    item_id: str
    title: str
    version: str
    effective_date: str
    status: str
    digest: str
    source_name: str
    # Who the source system lets see this version, as it sent it; stored, not yet enforced.
    allowed: list[JsonValue] | None = None


class ItemDetail(Out):
    content: str
    chunks: list[ItemChunk]
    revisions: list[ItemRevision]
    versions: list[ItemVersion]


class ReadingPage(Out):
    """One page of the stored reading: how it was read, its blocks by kind after cleaning, and what cleaning removed.
    Number and reader are documents-service's, passed on as it sent them."""

    number: int | None
    read_by: str | None
    blocks: dict[str, int]
    removed_chars: int
    ocr_confidence: float | None = None


class ItemReading(Out):
    reader_version: str | None
    ocr: str
    pages: list[ReadingPage]


class ItemSettingsUsed(Out):
    preset: str
    strategies: list[str]
    indexed_with: str | None
    current: bool


class TextBox(Out):
    """Where a block sits on its page, as fractions of the page from its top left (documents-service's boxes)."""

    page: int
    x: float
    y: float
    w: float
    h: float


class TextBlock(Out):
    # The reading's block id, unique within the item (`p2.b3`).
    id: str
    kind: Literal["paragraph", "table"]
    text: str
    page: int | None
    # text, ocr or model: a model's description of a picture is marked so nobody takes it for the author's words.
    read_by: str
    # One per line of a paragraph read from a page; the whole block's box for a table; none without a page.
    boxes: list[TextBox]
    # Text cleaning removed, answered only when asked for, with why.
    removed: bool | None = None
    rule: RemovalRule | None = None
    # The source's text this part was left out by, as its `cleaning.leaveOut` holds it.
    left_out: str | None = None
    # In a preview: whether only the settings tried remove it.
    added: bool | None = None
    # False for a block whose words cannot be left out as shown: a paragraph over a page break, or a very long one.
    can_leave_out: bool | None = None


class TextSection(Out):
    id: str
    heading_path: list[str]
    page: int | None
    blocks: list[TextBlock]


class TextPage(Out):
    number: int
    read_by: str
    unread_reason: str | None = None
    warnings: list[str]


class CardClaim(Out):
    """One fact a document states, with the piece (and page) that states it."""

    text: str
    piece_id: str
    page: int | None
    quote: str = ""


class ItemCard(Out):
    """What a document is, written by the model under the source's approved AI steps: its type, author and date as the
    document gives them, a summary, and the claims it makes, each tied to its piece. `status` is done, or none with the
    `reason` in plain words and its `reasonCode`: `off` or `not_approved`, which the source's settings change, `unread`
    for a document that could not be read, `not_written`, or `outdated` for a card of an earlier text."""

    item_id: str
    status: Literal["done", "none"]
    reason: str | None
    reason_code: Literal["off", "not_approved", "unread", "not_written", "outdated"] | None
    type: str
    author: str
    date: str
    summary: str
    claims: list[CardClaim]


class ItemText(Out):
    """What was read from an item's file, section by section after the source's cleaning, with each block's place on
    its page, for the document view beside the original. `status` is done, reading (documents-service has not
    finished), or none (the item has no file, or no reading can be had now); `notes` say in plain words what was not
    read or could not be shown."""

    item_id: str
    file_id: str | None
    mime_type: str | None
    status: Literal["done", "reading", "none"]
    paged: bool
    # The page whose sections are answered, for a paged file; None for a file without pages, whose sections all are.
    page: int | None
    reader_version: str | None
    # The PDF a Word file or deck was drawn into, shown in place of the file; None when the file is not drawn.
    rendition_id: str | None
    # Every page's summary; only `page`'s sections are in `sections`.
    pages: list[TextPage]
    sections: list[TextSection]
    # How many parts of the text answered cleaning removed; `removed=true` shows each in its place.
    removed_count: int
    notes: list[str]


class ItemWithDetail(Item):
    source_name: str
    source_type: str
    detail: ItemDetail
    # How the file was read and what cleaning removed, page by page, from its stored reading.
    reading: ItemReading | None = None
    # The splitting it was built under, and whether that is still the source's.
    settings_used: ItemSettingsUsed | None = None


# Fields a search once accepted and never read. A value in one is refused by name, so no caller believes it narrowed
# what it got; an empty one is dropped.
UNREAD_SEARCH_FIELDS = ("settings", "overrides", "runtime", "runAsId", "run_as_id")


class Narrowed(In):
    """What a caller may ask of one search, on top of each base's own settings and only ever stricter than them."""

    question: str
    # Only pieces of this collection, on top of the base's own scope (the Test sheet's filter).
    collection: str | None = Field(default=None, min_length=1, max_length=120)
    # Only pieces of these sources, of these documents, and of sources with any of these tags; empty narrows nothing.
    source_ids: list[str] = Field(default=[], max_length=50)
    item_ids: list[str] = Field(default=[], max_length=50)
    tags: list[str] = Field(default=[], max_length=50)
    # Only pieces whose metadata passes these, on top of the base's own filters.
    filters: FilterGroup | None = None
    # The least score a piece needs in the keyword and in the meaning lane; below the base's own it changes nothing.
    threshold: float | None = Field(default=None, ge=0, le=1)
    meaning_threshold: float | None = Field(default=None, ge=0, le=1)
    # Only documents a person verified and whose review date has not passed.
    verified_only: bool = False
    # At most this many pieces; left out, the bases' own limit (their retrieval settings' chunkLimit) decides.
    limit: int | None = Field(default=None, ge=1, le=20)

    @model_validator(mode="before")
    @classmethod
    def refuse_unread(cls, sent: object) -> object:
        if not isinstance(sent, dict):
            return sent
        body = dict(cast(Json, sent))
        for name in UNREAD_SEARCH_FIELDS:
            if body.pop(name, None) not in (None, "", {}):
                raise ValidationFailed(f"A search does not take {name}.", code="unsupported_field")
        return body


class Trial(In):
    """Settings one test query runs with in place of the base's saved ones. Nothing is saved, and only a person who may
    edit the base may send it: a trial can widen the search, which `Narrowed` never does."""

    search_mode: Literal["hybrid", "keyword", "meaning"] | None = None
    rerank: bool | None = None
    # Whether an answer is written from the chunks.
    answer: bool | None = None
    limit: int | None = Field(default=None, ge=1, le=20)
    chunks_per_document: int | None = Field(default=None, ge=1, le=POOL_PER_ITEM, description=CHUNKS_PER_DOCUMENT)
    threshold: float | None = Field(default=None, ge=0, le=1)
    meaning_threshold: float | None = Field(default=None, ge=0, le=1)


class QueryIn(Narrowed):
    trial: Trial | None = None
    also_kb_ids: list[str] | None = None
    # Rerank as an agent's search does (twice the passage limit, inside the search's whole wait), so the result can be
    # compared with what an agent gets; the reply's rerank says which limits ran.
    agent_limits: bool = False


class PageIn(In):
    title: Name
    text: str = Field(max_length=100_000)


class TitleLookup(Out):
    """What writing a page or item under a title would meet: the document it would replace, since the stored name
    is made from the title, and the other documents that already carry the title."""

    replaces: Item | None
    same_title: list[Item]


class WrittenItemIn(In):
    """One item written into a typed text or push source. `name` is its key: sent again with the same content it is
    unchanged, with new content it is the item's next version."""

    name: Name
    title: Name | None = None
    # Markdown by default; `mime` text/plain or text/html for other text.
    text: str | None = Field(default=None, max_length=1_000_000)
    # A file's bytes in base64 (a PDF, a Word document), with its `mime`.
    content: str | None = Field(default=None, max_length=30_000_000)
    mime: str | None = Field(default=None, max_length=120)
    # Where the item lives in the system that pushed it (a web page's address), which a citation of it links to.
    url: str | None = Field(default=None, max_length=2000, pattern=r"^https?://\S+$")


class WrittenItem(Out):
    # created: a new item; updated: its next version; unchanged: the same content, so no sync ran; queued: stored,
    # and `run` indexes it once the rebuild or sync holding the source ends (`item` is then the version still held,
    # or null for a new one).
    outcome: Literal["created", "updated", "unchanged", "queued"]
    item: Item | None
    run: SyncRun | None = None


class SearchIn(Narrowed):
    kb_ids: list[str]
    # How long the caller will still wait: the search's model steps end inside it, or inside kb's own wait when shorter.
    deadline_ms: int | None = Field(default=None, ge=1)


class PassageOut(Out):
    kb_id: str
    item_id: str
    version: str
    title: str
    section: str
    page: int | None = None
    # The last page the text reaches, only when it is a later one than `page`.
    page_end: int | None = None
    # Where the piece sits, as the document's pieces tab shows it: the page and section ("p. 3, Fees"), and its index in
    # reading order, which opens the document at that paragraph. The index counts from 0, as the piece's `index` in the
    # item detail does; the pieces tab counts from 1, so index 2 is piece #3.
    location: str = ""
    chunk_index: int | None = None
    # The same piece counted from 1, as the pieces tab numbers it and a citation names it.
    piece_number: int | None = None
    snippet: str
    text: str
    score: float
    # The file the cited version was built from, which a citation opens; the item's address at its source.
    file_id: str | None = None
    url: str | None = None
    # What matched: the piece's own text, a smaller child, or a question written for it.
    matched: str = "self"
    # Each lane's own score: keyword, the share of the question's terms; meaning, cosine similarity.
    lanes: dict[str, float] = Field(default_factory=dict[str, float])
    verified: bool = False
    review_overdue: bool | None = None
    # The reranker's score from 0 to 10, when a rerank ran; the order then follows it.
    reranked: float | None = None
    # The document's trust when it is not normal: of the pieces that answer, more trusted ones come first.
    trust: Literal["high", "low"] | None = None


class RewriteOut(Out):
    """The question as asked and as searched, present when a base rewrites questions."""

    asked: str
    # None when the rewrite was skipped; the question was then searched as asked.
    rewritten: str | None = None
    skipped: str | None = None
    ms: int = 0


class RerankOut(Out):
    """Present when a base reranks: whether it ran, on which alias, how many pieces it scored, or why it was skipped."""

    ran: bool
    model: str
    scored: int = 0
    # Pieces the reranker scored under their base's `rerankThreshold`: they do not answer the question and are not
    # returned.
    dropped: int = 0
    # The limits it ran under: an agent's search scores twice the passage limit inside the search's whole wait; a
    # query scores a larger pool with a wait of its own.
    limits: Literal["agent", "query"] | None = None
    skipped: str | None = None
    ms: int = 0


class SkippedLane(Out):
    lane: str
    # Meaning: no_embedding_model, no_vector_store, no_vectors, embedding_unavailable with the model's code, or
    # no_candidates when it ran and matched nothing. Keyword: no_full_text, or words_not_ready while a document's words
    # are still being filled in; a search of several bases may then name the lane under `ran` too, for the others.
    reason: str


class Lanes(Out):
    asked: list[str]
    ran: list[str]
    skipped: list[SkippedLane]


class SearchCost(Out):
    """`embeddingTokens` is what reading the question cost. A step that asked no model is left out: one that is off, or
    a rerank whose scores were all kept from an earlier ask. Only a question a base writes an answer to has `answer`.
    A step's `calls` counts every call sent, also one that failed or answered too late, and `model` is the alias that
    answered; `cost` and `seconds` are not measured here and are left out."""

    embedding_tokens: int
    rewrite: StepUsage | None = None
    rerank: StepUsage | None = None
    answer: StepUsage | None = None


class SearchOut(Out):
    passages: list[PassageOut]
    # None of the passages answers the question: the reranker scored none its base's `rerankThreshold` or more, or,
    # without a rerank, none reaches an answer floor of its base (`answerThreshold`, `answerMeaningThreshold`). They are
    # returned all the same.
    no_answer: bool
    lanes: Lanes
    cost: SearchCost
    rewrite: RewriteOut | None = None
    rerank: RerankOut | None = None
    # The mean match strength of the passages, from 0 to 1: a rerank score of 10 as a share, else the better lane score.
    average_relevance: float | None = None
    # Each searched base's answer settings by id, which the agents kernel applies to the answer it writes from them:
    # an uncited answer withheld and replaced by the base's no-answer message.
    answers: dict[str, AnswerSettings] = Field(default_factory=dict[str, AnswerSettings])


class PlaygroundCitation(Out):
    """A passage the answer was written from, numbered as the answer cites it."""

    n: int
    # The written answer cites this passage, as [n].
    cited: bool
    document_id: str
    title: str
    section: str
    page: int | None = None
    # The last page the text reaches, only when it is a later one than `page`.
    page_end: int | None = None
    # The piece's number as the document's pieces tab shows it, when the passage has a position.
    piece_number: int | None = None
    # How the page was read: text (its own text layer), ocr (text read from the page picture) or model (a model
    # described the picture); None when the reading is not at hand.
    read_by: str | None = None
    verified: bool | None = None
    review_overdue: bool | None = None
    version: str
    snippet: str


class PlaygroundChunk(Out):
    """A piece the search found, with each lane's score."""

    chunk_id: str
    document_id: str
    document_title: str
    source_name: str
    score: float
    lanes: dict[str, float]
    location: str
    text: str
    rejected: bool
    # The written answer cites this piece.
    cited: bool
    read_by: str | None = None
    version: str


class LeftOutChunk(Out):
    """A chunk that matched the question and is not among those returned, and why."""

    item_id: str
    title: str
    section: str
    page: int | None = None
    page_end: int | None = None
    location: str
    # The fused score the order follows; 0 for a chunk under a floor, which the lanes did not rank.
    score: float
    lanes: dict[str, float]
    # below_floor: under the floor of every lane that found it. document_cap: its document already gave as many chunks
    # as it may. limit: past the number of chunks a search returns. reranked_out: the reranker scored it too low.
    # same_text: a document with the same text answers in its place.
    reason: Literal["below_floor", "document_cap", "limit", "reranked_out", "same_text"]
    # The floor a below_floor chunk came nearest.
    floor: float | None = None


class PlaygroundAnswer(Out):
    id: str
    question: str
    matchers: list[str]
    answer: str
    citations: list[PlaygroundCitation]
    chunks: list[PlaygroundChunk]
    # What matched and was left out, best first, at most 10; at most 3 of them under a floor, the nearest.
    left_out: list[LeftOutChunk]
    no_answer: bool | None = None
    passages: list[PassageOut]
    lanes: Lanes
    cost: SearchCost
    rewrite: RewriteOut | None = None
    rerank: RerankOut | None = None
    average_relevance: float | None = None
    retrieval_ms: int
    synthesis_ms: int
    shape: str
    # Why no answer was written for a base whose shape asks for one (no_query_model, timeout, model_unavailable: <code>,
    # unreadable_answer); the passages are the answer then and shape is chunks.
    answer_skipped: str | None = None


class AnswersIn(In):
    # The bases to answer from, first first: a risk project's own base then its team's corpus, or the corpus alone.
    kb_ids: list[str] = Field(min_length=1, max_length=2)
    question: str = Field(min_length=1, max_length=500)


class BasesCitation(Out):
    """A passage the answer was written from, numbered as the answer cites it, with the base it came from."""

    n: int
    # The written answer cites this passage, as [n].
    cited: bool
    kb_id: str
    document_id: str
    title: str
    section: str
    page: int | None = None
    # The last page the text reaches, only when it is a later one than `page`.
    page_end: int | None = None
    piece_number: int | None = None
    verified: bool | None = None
    review_overdue: bool | None = None
    version: str
    snippet: str


class BasesAnswer(Out):
    id: str
    question: str
    answer: str
    citations: list[BasesCitation]
    # The bases read, in the order asked: a further base the caller may not read, or one deleted, is left out.
    read: list[str]
    # No answer was found in the passages: a written one was declined, or none was written and none of the passages
    # answers the question. Passages listed with it are weak matches.
    no_answer: bool | None = None
    lanes: Lanes
    shape: str
    # Why no answer was written though the first base asks for one; the citations are then the passages that matched.
    answer_skipped: str | None = None
    retrieval_ms: int
    synthesis_ms: int


class FaqDraft(Out):
    question: str
    answer: str
    quote: str
    section_path: list[str]
    # Words the answer uses that its passage does not (beyond common words): an answer that may say more than its
    # source. Empty when every word is the passage's.
    adds_words: list[str] = Field(default_factory=list[str])


class DecideIn(In):
    ids: list[str] = Field(min_length=1, max_length=200)
    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=500)


class DraftEdit(In):
    question: str = Field(min_length=1, max_length=500)
    answer: str = Field(min_length=1, max_length=4000)


class ChangeCitation(Out):
    """A workflow whose runs cited the changed passage; nothing records citations yet, so the list is empty."""

    workflow_id: str
    workflow_name: str
    citations30d: int
    tests: int


class KnowledgeChange(Out):
    id: str
    summary: str
    origin: str
    proposed_by: str
    rationale: str
    document_id: str
    document_title: str
    source_id: str
    source_name: str
    section: str
    kbs: list[NamedRef]
    from_version: str
    to_version: str
    before: str
    after: str
    trust: str
    freshness: str
    review_by: str
    cited_by: list[ChangeCitation]
    owner: str
    can_decide: bool
    status: str
    created_at: str
    decided_at: str | None = None
    decided_by: str | None = None
    # The reviewer's reason given when the change was approved or rejected; null when none was given.
    decision_reason: str | None = None
    # An FAQ draft's pair and the passage it quotes; absent for a sync's change.
    faq: FaqDraft | None = None


class ChangeViewCounts(Out):
    mine: int
    open: int
    conflicts: int
    resolved: int


class ChangeList(ListResult[KnowledgeChange]):
    view_counts: ChangeViewCounts


class SyncIn(In):
    """The console's SyncOptions. Unknown fields are refused rather than ignored, so a caller never believes an option
    it sent was honoured."""

    full: bool = False
    retry: bool = False


class SourceKindDefaults(SourceStages):
    schedule: SourceSchedule


class SourceKind(Out):
    # `file` for the built-in kind; `tool` for an app's knowledge source, named by its plugin and source.
    type: str
    group: Literal["built_in", "apps"]
    title: str
    plugin: str | None = None
    source: str | None = None
    # Its items are one website's pages.
    site: bool = False
    # Its items are files a watched folder can copy into Files (Files > Watch a folder offers only these).
    files: bool = False
    # The team's connection the kind reads through; a watched folder keeps it as part of each file's identity.
    connection_id: str | None = None
    # It needs the team's connection, and whether the team has one that works.
    needs_connection: bool = False
    connected: bool = False
    # Whether a source of this kind can be made for this team, from the check create applies, and why not when it
    # cannot (a connection that signs in each person, no connection).
    can_create: bool = True
    cannot_create_because: str | None = None
    # Why as a code (connection_missing, sign_in_not_team, app_off), so a screen can offer the fix that fits.
    cannot_create_code: str | None = None
    # An app kind's app as the team has it, and whether the caller may turn apps on and set them up.
    state: Literal["off", "needs_sign_in_setup", "not_connected", "ready"] | None = None
    may_manage: bool | None = None
    previews: bool = False
    pickers: bool = False
    # What a source of this kind is set up with (start addresses, sites, spaces).
    # Declared by the app's plugin, one entry per input: its type, label and limits, whatever the plugin states.
    inputs: dict[str, JsonValue] = Field(default_factory=dict[str, JsonValue])
    # file, web or tool: the kind its defaults are chosen by.
    kind: str
    # The settings and schedule a new source of this kind starts with, as create applies them.
    defaults: SourceKindDefaults


class AiApprovalIn(In):
    decision: Literal["approve", "revoke"]


class TokenRange(Out):
    low: int
    high: int


class AiEstimate(Out):
    steps: list[str]
    model: str
    sampled_items: int
    total_items: int
    calls: int
    input_tokens: int
    output_tokens: TokenRange
    # What the numbers rest on and what they leave out, in words.
    basis: str


class PreviewSplitIn(In):
    """A document of the source, with the cleaning and split settings to try on it: the same objects a source's
    update takes, merged over the saved ones."""

    item_id: str
    cleaning: Json | None = None
    ingest: Json | None = None
    # The page of a paged file whose text is answered; the first when left out.
    page: int | None = Field(default=None, ge=1)
    # Asks the source's model to run AI cleaning on this document, where the settings tried have it on. It costs the
    # calls it makes, and what it leaves out is answered and never stored.
    ai_cleaning: bool = False


class PreviewedChunk(Out):
    position: int
    title: str
    section: str
    page: int | None
    page_end: int | None
    text: str
    tokens: int
    # How a chunk under the settings tried differs from the ones the document has: none of them holds its text, it is
    # a shorter part of one, or it reads otherwise. Null for the same text, and for every chunk of `now`.
    change: ChunkChange | None = None


class PreviewedChunks(Out):
    """How many chunks the document has, their average size, and the first 50 of them in reading order."""

    count: int
    average_tokens: int
    chunks: list[PreviewedChunk]


class RemovedText(Out):
    page: int
    text: str
    rule: RemovalRule


class RemovedTexts(Out):
    """How many parts of the text cleaning removes, how many of them only the settings tried remove, and the first 50"""

    count: int
    added: int
    blocks: list[RemovedText]


class SplitPreview(Out):
    """One document split under the source's saved settings (`now`) and under the ones tried (`then`)."""

    now: PreviewedChunks
    then: PreviewedChunks
    # Whether search would find the document by the same text either way, its child chunks included.
    same: bool
    # What cleaning removes under the settings tried.
    removed: RemovedTexts
    # The document's text under the settings tried, with each removed part in its place, a page at a time.
    text: ItemText
    # Steps among the settings that ask a model, which a preview leaves out of both sides.
    not_applied: list[str]
    # What AI cleaning could not do, in words: a reply it could not use, a model that did not answer.
    notes: list[str]


class Tombstone(Out):
    id: str
    at: str | None = None
    reason: str | None = None


class TombstonesIn(In):
    ids: list[str] = Field(min_length=1, max_length=200)


class ScopesIn(In):
    """What a person searches for while picking what a plugin source takes in: sites or spaces by name, or, with
    `parent`, what one picked site holds (its libraries)."""

    plugin: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=200)
    query: str = Field(default="", max_length=200)
    parent: str | None = Field(default=None, max_length=500)
    cursor: str | None = Field(default=None, max_length=4000)


class Scope(Out):
    id: str
    title: str
    # What it is in its system: site, library, space.
    kind: str
    parent: str | None = None
    # A few words the picker shows under the title, such as its address or size.
    detail: str | None = None


class ScopesPage(Out):
    scopes: list[Scope]
    next_cursor: str | None = None


class PreviewIn(In):
    # The plugin, its source and the source's own settings, as a create would send them.
    config: dict[str, JsonValue]
    # Who will read what is previewed, whose size limit judges each file: 50 MB for knowledge, 25 MB for a folder.
    reader: Literal["knowledge", "watchedFolder"] = "knowledge"


class PreviewPage(Out):
    id: str
    # Will fetch, excluded by a rule, refused by robots.txt, needs JavaScript, ...
    outcome: str
    will_fetch: bool


class SourceSuggestion(Out):
    """Other settings the app offers for the source, for the person to take or leave (a site that moved)."""

    message: str
    # The source's own settings to replace, by name.
    values: dict[str, JsonValue]


class SourcePreview(Out):
    found: int
    will_fetch: int
    pages: list[PreviewPage]
    # The listing stopped at the source's page cap.
    capped: bool
    suggestion: SourceSuggestion | None = None


class SourcePatch(In):
    name: Name | None = None
    # A source read through an app: its own settings (a site's start, include and exclude, depth, pace), merged over
    # the saved ones and checked against what the plugin declares.
    values: Json | None = None
    collection: str | None = None
    owner: str | None = None
    sensitivity: str | None = None
    tags: list[str] | None = None
    # Each stage's settings; a part sent is merged into the saved one key by key and validated as a whole.
    schedule: Json | None = None
    parsing: Json | None = None
    cleaning: Json | None = None
    ingest: Json | None = None
    rules: list[Json] | None = None
    metadata_mapping: list[Json] | None = None
    # The most one sync may spend on model calls for its AI steps ($5 by default).
    ai_ceiling: float | None = Field(default=None, ge=0.1, le=500.0)
    # {"level": high, normal or low, "rules": [{"field": path or title, "value", "level"}]}; read at each question.
    trust: Json | None = None


class FileIdsIn(In):
    file_ids: list[str] = Field(min_length=1, max_length=50)
    names: FileNames = None
    # False refuses an add that would replace a document of the same name (409 `would_replace`, its names in
    # `details.names`) and adds nothing, so a person can be asked first.
    replace: bool = True


class AddDocumentsIn(FileIdsIn):
    """The files to add to a knowledge base's documents."""


class AddedFile(Out):
    file_id: str
    name: str
    # Another file already had this name in the source: this one takes that document's place.
    replaced: bool
    # A document held under this file's base name alone, from an add without its folder. It stays and still answers.
    beside: str | None = None
    # The source held this content before the add, as the document `name`: no second document is made.
    already_held: bool | None = None
    # That document is retired, so the content answers nothing until it is restored.
    retired: bool | None = None


class CreatedSource(Source):
    # The files named at creation, as the add routes answer them.
    files: list[AddedFile] = Field(default=[])


class AddedDocuments(Out):
    source_id: str
    files: list[AddedFile]
    run: SyncRun


class VerifyIn(In):
    verified: bool
    # The day the next review is due; left out, today plus the bases' review period.
    until: date | None = None


class ReviewByIn(In):
    # Null clears the date.
    review_due: date | None


class OutdatedIn(In):
    note: str = Field(default="", max_length=2000)


class FlagIn(In):
    kind: Literal["outdated", "check"]
    note: str = Field(default="", max_length=2000)


class FlagStatusIn(In):
    status: Literal["resolved", "dismissed"]


class OwnerIn(In):
    owner: str


class Lookups(Out):
    owners: list[str]
    tags: list[str]
    collections: list[str]
