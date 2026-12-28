-- Ops AI schema for SQL Server, compiled from the store models by deploy/database/mssql.py; do not edit.
-- For review; apply bundle.sql, not these.
-- kb-service, stamped at 20261227_2300_mssql_vectors
-- not on SQL Server yet: kb_units.tsv (TSVECTOR)
CREATE TABLE kb_bases (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	slug VARCHAR(200) NOT NULL, 
	description VARCHAR(max) NOT NULL, 
	color VARCHAR(32) NOT NULL, 
	owner VARCHAR(200) NOT NULL, 
	collections NVARCHAR(max) NOT NULL, 
	retrieval NVARCHAR(max) NOT NULL, 
	settings NVARCHAR(max) NULL, 
	created_by VARCHAR(200) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	last_refreshed_at DATETIMEOFFSET NULL, 
	template_id VARCHAR(120) NULL, 
	protection VARCHAR(16) NULL, 
	documents_source_id VARCHAR(64) NULL, 
	pages_source_id VARCHAR(64) NULL, 
	revision INTEGER NOT NULL DEFAULT 0, 
	CONSTRAINT kb_bases_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT uq_kb_bases_name UNIQUE (tenant_id, team_id, name)
);
GO
CREATE INDEX ix_kb_bases_template ON kb_bases (tenant_id, template_id);
GO
CREATE TABLE kb_sources (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	type VARCHAR(32) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	collection VARCHAR(120) NOT NULL, 
	owner VARCHAR(200) NOT NULL, 
	sensitivity VARCHAR(16) NOT NULL, 
	access VARCHAR(16) NOT NULL DEFAULT 'team', 
	status VARCHAR(16) NOT NULL, 
	tags NVARCHAR(max) NOT NULL, 
	file_ids NVARCHAR(max) NOT NULL, 
	file_names NVARCHAR(max) NULL, 
	file_writers NVARCHAR(max) NULL, 
	created_by VARCHAR(200) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	last_sync_at DATETIMEOFFSET NULL, 
	last_run_status VARCHAR(16) NULL, 
	config NVARCHAR(max) NULL, 
	lease_until DATETIMEOFFSET NULL, 
	lease_owner VARCHAR(64) NULL, 
	settings NVARCHAR(max) NULL, 
	last_good_sync_at DATETIMEOFFSET NULL, 
	failing_since DATETIMEOFFSET NULL, 
	failures_in_row INTEGER NOT NULL DEFAULT '0', 
	CONSTRAINT kb_sources_pkey PRIMARY KEY (tenant_id, id)
);
GO
CREATE INDEX ix_kb_sources_status ON kb_sources (tenant_id, team_id, status);
GO
CREATE INDEX ix_kb_sources_type ON kb_sources (tenant_id, team_id, type);
GO
CREATE TABLE kb_retired_bases (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	retired_by VARCHAR(200) NOT NULL, 
	retired_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT kb_retired_bases_pkey PRIMARY KEY (tenant_id, id)
);
GO
CREATE TABLE kb_rerank_scores (
	tenant_id VARCHAR(64) NOT NULL, 
	question_digest VARCHAR(64) NOT NULL, 
	model VARCHAR(100) NOT NULL, 
	piece_digest VARCHAR(64) NOT NULL, 
	score FLOAT NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT kb_rerank_scores_pkey PRIMARY KEY (tenant_id, question_digest, model, piece_digest)
);
GO
CREATE TABLE kb_item_cards (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	content_digest VARCHAR(80) NULL, 
	type VARCHAR(80) NOT NULL, 
	author VARCHAR(200) NOT NULL, 
	doc_date VARCHAR(40) NOT NULL, 
	summary VARCHAR(max) NOT NULL, 
	claims NVARCHAR(max) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT kb_item_cards_pkey PRIMARY KEY (tenant_id, item_id)
);
GO
CREATE TABLE kb_usage_since (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	started_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT kb_usage_since_pkey PRIMARY KEY (tenant_id, team_id)
);
GO
CREATE TABLE kb_unanswered (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	kb_id VARCHAR(64) NOT NULL, 
	[key] VARCHAR(64) NOT NULL, 
	question VARCHAR(max) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	reasons NVARCHAR(max) NOT NULL, 
	cited NVARCHAR(max) NOT NULL, 
	events NVARCHAR(max) NOT NULL, 
	asked INTEGER NOT NULL, 
	first_asked_at DATETIMEOFFSET NOT NULL, 
	last_asked_at DATETIMEOFFSET NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	assignee VARCHAR(200) NULL, 
	solved_by VARCHAR(200) NULL, 
	solved_at DATETIMEOFFSET NULL, 
	fixed_item_id VARCHAR(64) NULL, 
	CONSTRAINT kb_unanswered_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT uq_kb_unanswered_key UNIQUE (tenant_id, kb_id, [key])
);
GO
CREATE INDEX ix_kb_unanswered_assignee ON kb_unanswered (tenant_id, team_id, assignee);
GO
CREATE INDEX ix_kb_unanswered_expiry ON kb_unanswered (tenant_id, last_asked_at);
GO
CREATE INDEX ix_kb_unanswered_kind ON kb_unanswered (tenant_id, team_id, kind);
GO
CREATE INDEX ix_kb_unanswered_list ON kb_unanswered (tenant_id, kb_id, status, last_asked_at);
GO
CREATE INDEX ix_kb_unanswered_status ON kb_unanswered (tenant_id, team_id, status);
GO
CREATE TABLE kb_changes (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	source_id VARCHAR(64) NOT NULL, 
	title VARCHAR(400) NOT NULL, 
	section VARCHAR(400) NOT NULL, 
	from_version INTEGER NOT NULL, 
	to_version INTEGER NOT NULL, 
	before VARCHAR(max) NOT NULL, 
	after VARCHAR(max) NOT NULL, 
	changed_by VARCHAR(200) NOT NULL, 
	changed_at DATETIMEOFFSET NOT NULL, 
	origin VARCHAR(16) NOT NULL DEFAULT 'sync', 
	status VARCHAR(16) NOT NULL DEFAULT 'applied', 
	detail NVARCHAR(max) NULL, 
	decided_by VARCHAR(200) NULL, 
	decided_at DATETIMEOFFSET NULL, 
	decision_reason VARCHAR(500) NULL, 
	CONSTRAINT kb_changes_pkey PRIMARY KEY (tenant_id, id)
);
GO
CREATE INDEX ix_kb_changes_at ON kb_changes (tenant_id, changed_at);
GO
CREATE INDEX ix_kb_changes_item_origin ON kb_changes (tenant_id, item_id, origin);
GO
CREATE TABLE kb_jobs (
	id BIGINT NOT NULL IDENTITY, 
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	kind VARCHAR(32) NOT NULL, 
	[key] VARCHAR(255) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	claimed_by VARCHAR(200) NULL, 
	lease_expires_at FLOAT NULL, 
	available_at FLOAT NOT NULL, 
	attempts INTEGER NOT NULL, 
	lapses INTEGER NOT NULL, 
	generation INTEGER NOT NULL, 
	error VARCHAR(2000) NULL, 
	created_at FLOAT NOT NULL, 
	finished_at FLOAT NULL, 
	CONSTRAINT kb_jobs_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_kb_jobs_key UNIQUE (tenant_id, kind, [key])
);
GO
CREATE INDEX ix_kb_jobs_due ON kb_jobs (status, available_at);
GO
CREATE TABLE kb_outbox (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	event_key VARCHAR(200) NOT NULL, 
	actor VARCHAR(320) NULL, 
	payload NVARCHAR(max) NOT NULL, 
	created_at FLOAT NOT NULL, 
	next_at FLOAT NULL, 
	sent_at FLOAT NULL, 
	attempts INTEGER NOT NULL, 
	last_error VARCHAR(max) NULL, 
	CONSTRAINT kb_outbox_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_kb_outbox_due ON kb_outbox (sent_at, next_at);
GO
CREATE TABLE kb_heartbeats (
	process VARCHAR(64) NOT NULL, 
	instance VARCHAR(200) NOT NULL, 
	started_at FLOAT NOT NULL, 
	last_run_at FLOAT NULL, 
	last_ok_at FLOAT NULL, 
	next_run_at FLOAT NULL, 
	done_hour INTEGER NOT NULL DEFAULT '0', 
	waiting INTEGER NULL, 
	last_error VARCHAR(2000) NULL, 
	last_error_at FLOAT NULL, 
	CONSTRAINT kb_heartbeats_pkey PRIMARY KEY (process, instance)
);
GO
CREATE TABLE kb_base_sources (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	kb_id VARCHAR(64) NOT NULL, 
	source_id VARCHAR(64) NOT NULL, 
	CONSTRAINT kb_base_sources_pkey PRIMARY KEY (tenant_id, kb_id, source_id), 
	CONSTRAINT fk_kb_link_base FOREIGN KEY(tenant_id, kb_id) REFERENCES kb_bases (tenant_id, id) ON DELETE CASCADE, 
	CONSTRAINT fk_kb_link_source FOREIGN KEY(tenant_id, source_id) REFERENCES kb_sources (tenant_id, id) ON DELETE CASCADE
);
GO
CREATE INDEX ix_kb_base_sources_source ON kb_base_sources (tenant_id, source_id);
GO
CREATE TABLE kb_items (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	source_id VARCHAR(64) NOT NULL, 
	path VARCHAR(400) NOT NULL, 
	title VARCHAR(400) NOT NULL, 
	mime VARCHAR(120) NOT NULL, 
	size INTEGER NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	digest VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	error_class VARCHAR(32) NULL, 
	error VARCHAR(max) NULL, 
	warning VARCHAR(max) NULL, 
	page_count INTEGER NULL, 
	last_used_at DATETIMEOFFSET NULL, 
	chunk_count INTEGER NOT NULL, 
	owner VARCHAR(200) NOT NULL, 
	verified BIT NOT NULL DEFAULT 0, 
	verified_by VARCHAR(200) NULL, 
	verified_at DATETIMEOFFSET NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	processed_at DATETIMEOFFSET NULL, 
	marker VARCHAR(120) NULL, 
	parent_id VARCHAR(64) NULL, 
	url VARCHAR(max) NULL, 
	read_with VARCHAR(120) NULL, 
	page_readers NVARCHAR(max) NULL, 
	indexed_with VARCHAR(32) NULL, 
	rendition_id VARCHAR(64) NULL, 
	content_digest VARCHAR(80) NULL, 
	duplicate_of VARCHAR(64) NULL, 
	folder VARCHAR(400) NULL, 
	fields NVARCHAR(max) NULL, 
	tag VARCHAR(200) NULL, 
	lines NVARCHAR(max) NULL, 
	gone_count INTEGER NOT NULL DEFAULT '0', 
	reading_run VARCHAR(64) NULL, 
	review_by DATE NULL, 
	review_due_told DATE NULL, 
	outdated_at DATETIMEOFFSET NULL, 
	outdated_by VARCHAR(200) NULL, 
	outdated_note VARCHAR(max) NULL, 
	retired_at DATETIMEOFFSET NULL, 
	retired_by VARCHAR(200) NULL, 
	retired_reason VARCHAR(max) NULL, 
	CONSTRAINT kb_items_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT fk_kb_item_source FOREIGN KEY(tenant_id, source_id) REFERENCES kb_sources (tenant_id, id) ON DELETE CASCADE, 
	CONSTRAINT uq_kb_items_path UNIQUE (tenant_id, source_id, path)
);
GO
CREATE INDEX ix_kb_items_content ON kb_items (tenant_id, content_digest);
GO
CREATE INDEX ix_kb_items_owner ON kb_items (tenant_id, team_id, owner);
GO
CREATE INDEX ix_kb_items_processed_at ON kb_items (tenant_id, team_id, processed_at);
GO
CREATE INDEX ix_kb_items_size ON kb_items (tenant_id, team_id, size);
GO
CREATE INDEX ix_kb_items_status ON kb_items (tenant_id, team_id, status);
GO
CREATE INDEX ix_kb_items_title ON kb_items (tenant_id, team_id, title);
GO
CREATE TABLE kb_runs (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	source_id VARCHAR(64) NOT NULL, 
	[trigger] VARCHAR(16) NOT NULL, 
	started_at DATETIMEOFFSET NOT NULL, 
	duration_sec FLOAT NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	counts NVARCHAR(max) NOT NULL, 
	errors NVARCHAR(max) NOT NULL, 
	log NVARCHAR(max) NOT NULL, 
	documents NVARCHAR(max) NULL, 
	started_by VARCHAR(200) NOT NULL, 
	finished_at DATETIMEOFFSET NULL, 
	cancelled_by VARCHAR(200) NULL, 
	job_kind VARCHAR(16) NULL, 
	queued_at DATETIMEOFFSET NULL, 
	job_options NVARCHAR(max) NULL, 
	attempt INTEGER NULL, 
	next_try_at DATETIMEOFFSET NULL, 
	CONSTRAINT kb_runs_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT fk_kb_run_source FOREIGN KEY(tenant_id, source_id) REFERENCES kb_sources (tenant_id, id) ON DELETE CASCADE
);
GO
CREATE INDEX ix_kb_runs_source ON kb_runs (tenant_id, source_id, started_at);
GO
CREATE INDEX ix_kb_runs_started_at ON kb_runs (tenant_id, team_id, started_at);
GO
CREATE INDEX ix_kb_runs_status ON kb_runs (tenant_id, team_id, status);
GO
CREATE UNIQUE INDEX uq_kb_runs_queued ON kb_runs (tenant_id, source_id, job_kind) WHERE status = 'queued' AND attempt IS NULL AND job_kind IS NOT NULL;
GO
CREATE TABLE kb_item_flags (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	note VARCHAR(max) NOT NULL, 
	raised_by VARCHAR(200) NOT NULL, 
	raised_at DATETIMEOFFSET NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	resolved_by VARCHAR(200) NULL, 
	resolved_at DATETIMEOFFSET NULL, 
	CONSTRAINT kb_item_flags_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT fk_kb_flag_item FOREIGN KEY(tenant_id, item_id) REFERENCES kb_items (tenant_id, id) ON DELETE CASCADE
);
GO
CREATE INDEX ix_kb_item_flags_item ON kb_item_flags (tenant_id, item_id, status);
GO
CREATE UNIQUE INDEX uq_kb_flag_open_person ON kb_item_flags (tenant_id, item_id, raised_by) WHERE status = 'open';
GO
CREATE TABLE kb_item_versions (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	digest VARCHAR(64) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	allowed NVARCHAR(max) NULL, 
	created_by VARCHAR(200) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT kb_item_versions_pkey PRIMARY KEY (tenant_id, item_id, version), 
	CONSTRAINT fk_kb_version_item FOREIGN KEY(tenant_id, item_id) REFERENCES kb_items (tenant_id, id) ON DELETE CASCADE
);
GO
CREATE TABLE kb_chunks (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	position INTEGER NOT NULL, 
	title VARCHAR(400) NOT NULL, 
	section VARCHAR(400) NOT NULL, 
	page INTEGER NULL, 
	page_end INTEGER NULL, 
	tokens INTEGER NOT NULL, 
	text VARCHAR(max) NOT NULL, 
	withdrawn_at DATETIMEOFFSET NULL, 
	metadata NVARCHAR(max) NULL, 
	CONSTRAINT kb_chunks_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT fk_kb_chunk_item FOREIGN KEY(tenant_id, item_id) REFERENCES kb_items (tenant_id, id) ON DELETE CASCADE
);
GO
CREATE INDEX ix_kb_chunks_item ON kb_chunks (tenant_id, item_id);
GO
CREATE TABLE kb_units (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	chunk_id VARCHAR(64) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	position INTEGER NOT NULL, 
	heading VARCHAR(800) NOT NULL, 
	text VARCHAR(max) NOT NULL, 
	word_language VARCHAR(32) NULL, 
	CONSTRAINT kb_units_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT fk_kb_unit_chunk FOREIGN KEY(tenant_id, chunk_id) REFERENCES kb_chunks (tenant_id, id) ON DELETE CASCADE, 
	CONSTRAINT uq_kb_units_team UNIQUE (tenant_id, team_id, id)
);
GO
CREATE INDEX ix_kb_units_chunk ON kb_units (tenant_id, chunk_id);
GO
CREATE INDEX ix_kb_units_unsplit ON kb_units (tenant_id, id) INCLUDE (team_id) WHERE word_language IS NULL;
GO
CREATE TABLE kb_unit_words (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	unit_id VARCHAR(64) NOT NULL, 
	word VARCHAR(200) NOT NULL, 
	in_heading INTEGER NOT NULL, 
	in_text INTEGER NOT NULL, 
	CONSTRAINT kb_unit_words_pkey PRIMARY KEY (tenant_id, unit_id, word), 
	CONSTRAINT fk_kb_word_unit FOREIGN KEY(tenant_id, team_id, unit_id) REFERENCES kb_units (tenant_id, team_id, id) ON DELETE CASCADE
);
GO
CREATE INDEX ix_kb_unit_words_word ON kb_unit_words (tenant_id, word, team_id, unit_id) INCLUDE (in_heading, in_text);
GO
CREATE TABLE kb_unit_vectors (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	unit_id VARCHAR(64) NOT NULL, 
	chunk_id VARCHAR(64) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	model VARCHAR(120) NOT NULL, 
	width INTEGER NOT NULL, 
	embedding VECTOR(1536) NOT NULL, 
	embedded_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT kb_unit_vectors_pkey PRIMARY KEY (tenant_id, unit_id), 
	CONSTRAINT fk_kb_vector_unit FOREIGN KEY(tenant_id, unit_id) REFERENCES kb_units (tenant_id, id) ON DELETE CASCADE
);
GO
CREATE INDEX ix_kb_unit_vectors_chunk ON kb_unit_vectors (tenant_id, chunk_id);
GO
CREATE TABLE kb_unit_claims (
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	unit_id VARCHAR(64) NOT NULL, 
	owner VARCHAR(64) NOT NULL, 
	until DATETIMEOFFSET NOT NULL, 
	CONSTRAINT kb_unit_claims_pkey PRIMARY KEY (tenant_id, unit_id), 
	CONSTRAINT fk_kb_claim_unit FOREIGN KEY(tenant_id, unit_id) REFERENCES kb_units (tenant_id, id) ON DELETE CASCADE
);
GO
IF SCHEMA_ID(N'ops_security') IS NULL EXEC (N'CREATE SCHEMA ops_security AUTHORIZATION dbo');
GO
CREATE FUNCTION ops_security.kb_tenant_read (@tenant_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS visible WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) OR USER_NAME() = N'ops_kb_system';
GO
CREATE FUNCTION ops_security.kb_tenant_write (@tenant_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS allowed WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) OR USER_NAME() = N'ops_kb_system';
GO
CREATE FUNCTION ops_security.kb_team_read (@tenant_id VARCHAR(64), @team_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS visible WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) AND (CAST(SESSION_CONTEXT(N'scope') AS NVARCHAR(16)) = N'tenant' OR @team_id = CAST(SESSION_CONTEXT(N'team_id') AS VARCHAR(64))) OR USER_NAME() = N'ops_kb_system';
GO
CREATE FUNCTION ops_security.kb_team_write (@tenant_id VARCHAR(64), @team_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS allowed WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) AND (CAST(SESSION_CONTEXT(N'scope') AS NVARCHAR(16)) = N'tenant' OR @team_id = CAST(SESSION_CONTEXT(N'team_id') AS VARCHAR(64))) OR USER_NAME() = N'ops_kb_system';
GO
CREATE SECURITY POLICY ops_security.kb_bases_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_bases,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_bases AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_bases AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_sources_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_sources,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_sources AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_sources AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_retired_bases_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_retired_bases,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_retired_bases AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_retired_bases AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_rerank_scores_tenant
    ADD FILTER PREDICATE ops_security.kb_tenant_read(tenant_id) ON dbo.kb_rerank_scores,
    ADD BLOCK PREDICATE ops_security.kb_tenant_write(tenant_id) ON dbo.kb_rerank_scores AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_tenant_write(tenant_id) ON dbo.kb_rerank_scores AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_item_cards_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_item_cards,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_item_cards AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_item_cards AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_usage_since_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_usage_since,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_usage_since AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_usage_since AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_unanswered_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_unanswered,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_unanswered AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_unanswered AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_changes_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_changes,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_changes AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_changes AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_jobs_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team) ON dbo.kb_jobs,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team) ON dbo.kb_jobs AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team) ON dbo.kb_jobs AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_outbox_tenant
    ADD FILTER PREDICATE ops_security.kb_tenant_read(tenant_id) ON dbo.kb_outbox,
    ADD BLOCK PREDICATE ops_security.kb_tenant_write(tenant_id) ON dbo.kb_outbox AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_tenant_write(tenant_id) ON dbo.kb_outbox AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_base_sources_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_base_sources,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_base_sources AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_base_sources AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_items_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_items,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_items AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_items AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_runs_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_runs,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_runs AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_runs AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_item_flags_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_item_flags,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_item_flags AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_item_flags AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_item_versions_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_item_versions,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_item_versions AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_item_versions AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_chunks_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_chunks,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_chunks AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_chunks AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_units_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_units,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_units AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_units AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_unit_words_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_unit_words,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_unit_words AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_unit_words AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_unit_vectors_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_unit_vectors,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_unit_vectors AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_unit_vectors AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.kb_unit_claims_isolation
    ADD FILTER PREDICATE ops_security.kb_team_read(tenant_id, team_id) ON dbo.kb_unit_claims,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_unit_claims AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.kb_team_write(tenant_id, team_id) ON dbo.kb_unit_claims AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE TABLE alembic_version_kb (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_kb_pkc PRIMARY KEY (version_num)
);
GO
INSERT INTO alembic_version_kb (version_num) VALUES ('20261227_2300_mssql_vectors');
GO
