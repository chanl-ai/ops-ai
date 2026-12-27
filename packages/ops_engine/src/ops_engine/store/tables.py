"""The engine's tables, on their own MetaData. Migrations live in the host's chain (agents-service), which gives them
forced row-level security on `tenant_id` like its other tenant tables. Portable column types (JSON, not JSONB)."""

from __future__ import annotations

import sqlalchemy as sa

from ops_store.listing import LISTED
from ops_store.schema import TEAM_OWNED, TENANT_SCOPED

metadata = sa.MetaData()

RUN_PREFIX = "wfrun_"
STAGES = ("draft", "live", "paused", "superseded")
# Bumped when a change to the compiler or wrapper would make a paused run resume differently.
ENGINE_BUILD = "1"

engine_definitions = sa.Table(
    "engine_definitions",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("workflow_id", sa.String(64), primary_key=True),
    sa.Column("version", sa.Integer, primary_key=True),
    sa.Column("digest", sa.String(64), nullable=False),
    sa.Column("name", sa.String(200), nullable=False, info=LISTED),
    # The definition as JSON, schemaVersion 2; YAML given on create is parsed before it is stored.
    sa.Column("definition", sa.JSON, nullable=False),
    sa.Column("created_at", sa.String(32), nullable=False, info=LISTED),
    sa.Column("created_by", sa.String(200), nullable=False),
    # The team that owns the workflow; null for one the seed or a service published, which every team sees.
    sa.Column("team_id", sa.String(64)),
    # draft, live, paused or superseded (STAGES). At most one version of a workflow is live or paused; only that one
    # starts runs outside test mode. "In review" is not stored: it is a draft with an open publish request.
    sa.Column("stage", sa.String(16), nullable=False, server_default="draft"),
    # Set on every version when the workflow is archived: it starts no run of any mode and leaves the lists,
    # its versions and runs kept; restoring clears it.
    sa.Column("archived_at", sa.String(32)),
    sa.Column("archived_by", sa.String(200)),
    # What the Workflows list reads of the definition (`node_types.list_columns`), written with the version since it
    # needs the node type registry, so the list searches, filters and pages in SQL (agents 0115).
    sa.Column("description", sa.Text, nullable=False),
    sa.Column("trigger", sa.Text, nullable=False),
    sa.Column("startable", sa.Boolean, nullable=False),
    sa.Column("takes_files", sa.Boolean, nullable=False),
    # The mailbox its Email received trigger names (`definitions.watched_mailbox`), so the Channels list joins a
    # mailbox to the live workflows that read it in SQL (agents 0118).
    sa.Column("mailbox", sa.String(320)),
    # Publishing a definition stored before finds its version here. Not unique: a restored version published again is
    # a new version with an older one's definition (agents 0122).
    sa.Index("ix_engine_definitions_digest", "tenant_id", "workflow_id", "digest"),
    # The v2 workflows list, one team's page by name or update time (agents 0112).
    sa.Index("ix_engine_definitions_team_name", "tenant_id", "team_id", "name"),
    sa.Index("ix_engine_definitions_team_created", "tenant_id", "team_id", "created_at"),
    sa.Index("ix_engine_definitions_mailbox", "tenant_id", "mailbox"),
    info=TENANT_SCOPED,
)

# Live versions only, for a service event's listeners and the mailbox listener, which read nothing else from a table
# that keeps every version of every workflow. The same rows on PostgreSQL and SQL Server.
LIVE = engine_definitions.c.stage == "live"
sa.Index(
    "ix_engine_definitions_live",
    engine_definitions.c.tenant_id,
    engine_definitions.c.workflow_id,
    postgresql_where=LIVE,
    mssql_where=LIVE,
)

# The one working copy of a workflow: what its editor saves after each change, in whatever state it is, checks and all.
# It is never run and never a version; publishing makes the next version from it and removes it (agents 0121).
engine_working_copies = sa.Table(
    "engine_working_copies",
    metadata,
    sa.Column("tenant_id", sa.String(64), primary_key=True),
    sa.Column("workflow_id", sa.String(64), primary_key=True),
    # The workflow's owning team, as on engine_definitions; null for a workflow no team owns.
    sa.Column("team_id", sa.String(64)),
    sa.Column("definition", sa.JSON, nullable=False),
    # The hash of `definition` as stored. With `base_version` it names this copy: a save names the copy it was made
    # on, and one made on any other is refused, so two people's saves never overwrite each other.
    sa.Column("digest", sa.String(64), nullable=False),
    # The newest version when the copy was first saved.
    sa.Column("base_version", sa.Integer, nullable=False),
    # The checks of the last save: a working copy may fail them, and publishing refuses while one is an error.
    sa.Column("checks", sa.JSON, nullable=False),
    sa.Column("updated_at", sa.String(32), nullable=False),
    sa.Column("updated_by", sa.String(200), nullable=False),
    info=TENANT_SCOPED,
)

# One row per run. The id is also the run's thread id (lease, checkpoints, events) and carries RUN_PREFIX, so the v1
# sweeper can tell an engine thread from its own and leave it to the engine's worker.
engine_runs = sa.Table(
    "engine_runs",
    metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    # No single-column index on tenant or workflow: every index below leads with tenant_id, and a lone tenant or
    # workflow index let the planner read a tenant's runs and sort them instead of the team's index in order.
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("team_id", sa.String(64), nullable=False),
    # The runs list filters and counts by it (ix_engine_runs_workflow_created).
    sa.Column("workflow_id", sa.String(64), nullable=False, info=LISTED),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("digest", sa.String(64), nullable=False),
    # The caller's key for what started the run; a repeated key returns the first run.
    sa.Column("run_key", sa.String(200), nullable=False),
    sa.Column("mode", sa.String(8), nullable=False),
    # queued, running, waiting, stuck (nothing behind it), succeeded, failed, cancelled
    sa.Column("status", sa.String(16), nullable=False, info=LISTED),
    sa.Column("input", sa.JSON),
    sa.Column("outcome", sa.String(64)),
    sa.Column("output", sa.JSON),
    sa.Column("error", sa.Text),
    # The error as ops_contracts.errors.RunError records it ({kind, code, message, userMessage, retryable, ...}), set
    # with `error`; None on a run that has not failed and on runs that failed before agents migration 0124.
    sa.Column("failure", sa.JSON),
    # While waiting: {node, iteration, interruptId, payload}; the Reviews facade reads it.
    sa.Column("waiting", sa.JSON),
    sa.Column("created_by", sa.String(200), nullable=False),
    # What carried a person's request when it was not the person: `event:<service>/<event>`. created_by stays
    # the person's email, so every rule on who started a run reads them.
    sa.Column("started_via", sa.String(200)),
    # Unused: no route writes it and nothing reads it, since every review step waits for a click. Kept until a
    # migration drops it (agents migration 0095 added it).
    sa.Column("started_by_approver", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("created_at", sa.String(32), nullable=False, info=LISTED),
    sa.Column("updated_at", sa.String(32), nullable=False),
    sa.Column("finished_at", sa.String(32)),
    # The chat a run was started from (its main conversation's thread id, also when a helper agent made the call),
    # written with the run so no ending of the reply can lose it; null for every other run. And the skill step that
    # made the call or met the open run last, as the id of its attempt at the step, when one did: compared whole.
    sa.Column("chat_id", sa.String(64)),
    sa.Column("chat_step", sa.String(200)),
    sa.UniqueConstraint("tenant_id", "workflow_id", "run_key", name="uq_engine_runs_key"),
    # The runs list: one team's runs newest first, optionally by status, with a count per status (migration 0066).
    sa.Index("ix_engine_runs_team_created", "tenant_id", "team_id", "created_at"),
    sa.Index("ix_engine_runs_team_status_created", "tenant_id", "team_id", "status", "created_at"),
    # The runs list filtered by one workflow.
    sa.Index("ix_engine_runs_workflow_created", "tenant_id", "workflow_id", "created_at"),
    # The waiting or unfinished runs a run started, looked up on each child's status change to settle the parent.
    sa.Index("ix_engine_runs_parent_status", "tenant_id", "created_by", "status"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)
# A chat's runs, read before each of its replies (RunStore.of_chat). Only runs a chat started are in it.
FROM_A_CHAT = engine_runs.c.chat_id.is_not(None)
sa.Index(
    "ix_engine_runs_chat",
    engine_runs.c.tenant_id,
    engine_runs.c.chat_id,
    postgresql_where=FROM_A_CHAT,
    mssql_where=FROM_A_CHAT,
)

# The step journal: one row per node attempt (journal.py).
engine_steps = sa.Table(
    "engine_steps",
    metadata,
    sa.Column("run_id", sa.String(64), primary_key=True),
    sa.Column("node_id", sa.String(80), primary_key=True),
    sa.Column("iteration", sa.Integer, primary_key=True),
    sa.Column("attempt", sa.Integer, primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
    sa.Column("status", sa.String(16), nullable=False),
    sa.Column("effects", sa.String(8), nullable=False),
    # The tool gateway's idempotency key for this attempt: run:node:iteration:attempt.
    sa.Column("key", sa.String(240), nullable=False),
    sa.Column("input", sa.JSON),
    sa.Column("port", sa.String(80)),
    sa.Column("output", sa.JSON),
    sa.Column("error", sa.Text),
    sa.Column("started_at", sa.String(32), nullable=False),
    sa.Column("finished_at", sa.String(32)),
    # The node's type id (ops.action.tool, ...), so a list of steps by kind needs no definition read; None before 0058.
    sa.Column("node_type", sa.String(80)),
    info=TENANT_SCOPED,
)

# The work queue: start, resume (a review decision), retry. Claimed with FOR UPDATE SKIP LOCKED, then the run's thread
# lease; a claim lapses at `lease_expires_at` unless its worker renews it, so a dead worker's row is claimed again.
engine_work = sa.Table(
    "engine_work",
    metadata,
    sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
    sa.Column("tenant_id", sa.String(64), nullable=False, index=True),
    sa.Column("run_id", sa.String(64), nullable=False, index=True),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("payload", sa.JSON),
    # One row per thing that happened: a second decision of the same review finds the first.
    sa.Column("dedupe_key", sa.String(240), nullable=False),
    # queued, claimed, done, failed, stuck (set aside by the reconciler until Retry)
    sa.Column("status", sa.String(16), nullable=False),
    # The engine build that may claim the row (workflow-runner.md section 7).
    sa.Column("build", sa.String(32), nullable=False),
    # Epoch seconds by the database's clock.
    sa.Column("available_at", sa.Float(), nullable=False),
    sa.Column("claimed_by", sa.String(120)),
    sa.Column("lease_expires_at", sa.Float()),
    sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
    # Claims that lapsed because their worker died, not claims given back: more than five marks the run Stuck.
    sa.Column("lapses", sa.Integer, nullable=False, server_default="0"),
    sa.Column("error", sa.Text),
    sa.Column("created_at", sa.String(32), nullable=False),
    # The fair claim (work.py, agents migration 0125). Nullable, so adding them rewrote no row: the migration filled
    # in the team and priority 0 on every open row, and every row queued since carries both. Higher priority first.
    sa.Column("team_id", sa.String(64)),
    sa.Column("priority", sa.Integer),
    # What the team's cap counts; the team when null. A workflow may name its own (one customer, one mailbox).
    sa.Column("concurrency_key", sa.String(240)),
    # A connector account or model key with a rate limit of its own; nothing reads it until those limits are added.
    sa.Column("rate_key", sa.String(240)),
    sa.UniqueConstraint("tenant_id", "dedupe_key", name="uq_engine_work_dedupe"),
    sa.Index("ix_engine_work_due", "status", "build", "available_at"),
    # The claim's other branch: claimed work whose lease lapsed.
    sa.Index("ix_engine_work_lease", "status", "build", "lease_expires_at"),
    info=TENANT_SCOPED,
)
# The claim's order (work.py): highest priority, then oldest, read in index order so a claim stops at the first row
# it may take instead of sorting every due row.
sa.Index(
    "ix_engine_work_claim", engine_work.c.status, engine_work.c.build, engine_work.c.priority.desc(), engine_work.c.id
)

# One row per step parked on work another service finishes: what a service event or a signed callback looks a
# waiting step up by. Written with the run's waiting state, deleted by every resume. `event` and `wait_key` are empty
# for a step only a callback resumes.
engine_waits = sa.Table(
    "engine_waits",
    metadata,
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("team_id", sa.String(64), nullable=False),
    sa.Column("run_id", sa.String(64), nullable=False),
    sa.Column("node_id", sa.String(120), nullable=False),
    sa.Column("iteration", sa.Integer, nullable=False),
    sa.Column("interrupt_id", sa.String(64), nullable=False),
    sa.Column("event", sa.String(120), nullable=False, server_default=""),
    sa.Column("wait_key", sa.String(240), nullable=False, server_default=""),
    # Epoch seconds by the database's clock; none when the step waits without a limit.
    sa.Column("due_at", sa.Float()),
    sa.Column("created_at", sa.String(32), nullable=False),
    sa.PrimaryKeyConstraint("tenant_id", "run_id", "node_id", "iteration", name="pk_engine_waits"),
    # The event lookup: (team from the reporting service's token, event name, correlation key).
    sa.Index("ix_engine_waits_event", "tenant_id", "team_id", "event", "wait_key"),
    info={**TENANT_SCOPED, **TEAM_OWNED},
)
