-- Ops AI schema for SQL Server, compiled from the store models by deploy/database/mssql.py; do not edit.
-- For review; apply bundle.sql, not these.
-- documents-service, stamped at 20261227_1140_type_tries
CREATE TABLE document_types (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	description VARCHAR(1000) NULL, 
	latest_version INTEGER NOT NULL, 
	created_by VARCHAR(320) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT document_types_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT uq_document_types_name UNIQUE (tenant_id, team, name)
);
GO
CREATE INDEX ix_document_types_latest_version ON document_types (tenant_id, team, latest_version);
GO
CREATE TABLE document_type_versions (
	tenant_id VARCHAR(64) NOT NULL, 
	type_id VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	fields VARCHAR(max) NOT NULL, 
	many BIT NOT NULL, 
	review_below FLOAT NULL, 
	date_order VARCHAR(3) NULL, 
	templates VARCHAR(max) NULL, 
	checks VARCHAR(max) NULL, 
	page_images BIT NULL, 
	instructions VARCHAR(max) NULL, 
	offer_at INTEGER NULL, 
	note VARCHAR(500) NULL, 
	created_by VARCHAR(320) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	CONSTRAINT document_type_versions_pkey PRIMARY KEY (tenant_id, type_id, version)
);
GO
CREATE TABLE document_type_samples (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	type_id VARCHAR(64) NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	expected VARCHAR(max) NOT NULL, 
	added_by VARCHAR(320) NOT NULL, 
	added_at DATETIMEOFFSET NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	CONSTRAINT document_type_samples_pkey PRIMARY KEY (tenant_id, id)
);
GO
CREATE INDEX ix_document_type_samples_type ON document_type_samples (tenant_id, type_id);
GO
CREATE TABLE document_type_tests (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	type_id VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	samples INTEGER NOT NULL, 
	result VARCHAR(max) NULL, 
	error VARCHAR(max) NULL, 
	asked_by VARCHAR(320) NOT NULL, 
	asked_at DATETIMEOFFSET NOT NULL, 
	finished_at DATETIMEOFFSET NULL, 
	CONSTRAINT document_type_tests_pkey PRIMARY KEY (tenant_id, id)
);
GO
CREATE INDEX ix_document_type_tests_status ON document_type_tests (status);
GO
CREATE INDEX ix_document_type_tests_type ON document_type_tests (tenant_id, type_id, version);
GO
CREATE TABLE document_type_examples (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	type_id VARCHAR(64) NOT NULL, 
	field VARCHAR(128) NOT NULL, 
	line VARCHAR(max) NULL, 
	value VARCHAR(max) NOT NULL, 
	extraction_id VARCHAR(64) NOT NULL, 
	record INTEGER NOT NULL, 
	corrected_by VARCHAR(320) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT document_type_examples_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT uq_document_type_examples_read UNIQUE (tenant_id, extraction_id, field, record)
);
GO
CREATE INDEX ix_document_type_examples_type ON document_type_examples (tenant_id, team, type_id, created_at);
GO
CREATE TABLE documents_jobs (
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
	CONSTRAINT documents_jobs_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_documents_jobs_key UNIQUE (tenant_id, kind, [key])
);
GO
CREATE INDEX ix_documents_jobs_due ON documents_jobs (status, available_at);
GO
CREATE TABLE documents_exports (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	requested_by VARCHAR(320) NOT NULL, 
	requester_email VARCHAR(320) NOT NULL, 
	format VARCHAR(8) NOT NULL, 
	version INTEGER NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	progress INTEGER NOT NULL, 
	error_code VARCHAR(64) NULL, 
	error_message VARCHAR(500) NULL, 
	time_zone VARCHAR(64) NULL, 
	key_hash VARCHAR(64) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	updated_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT documents_exports_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_documents_exports_key UNIQUE (tenant_id, requested_by, key_hash)
);
GO
CREATE INDEX ix_documents_exports_item ON documents_exports (tenant_id, item_id, created_at);
GO
CREATE UNIQUE INDEX uq_documents_exports_making ON documents_exports (tenant_id, requested_by, item_id, version, format) WHERE status = 'preparing';
GO
CREATE TABLE extractions (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	file_digest VARCHAR(64) NOT NULL, 
	request VARCHAR(max) NOT NULL, 
	schema_digest VARCHAR(64) NOT NULL, 
	alias VARCHAR(64) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	outcome VARCHAR(16) NULL, 
	result VARCHAR(max) NULL, 
	error_code VARCHAR(64) NULL, 
	error VARCHAR(max) NULL, 
	attempts INTEGER NOT NULL, 
	key_hash VARCHAR(64) NOT NULL, 
	request_hash VARCHAR(64) NOT NULL, 
	revision INTEGER NOT NULL DEFAULT '0', 
	asked_by VARCHAR(320) NOT NULL, 
	asked_at DATETIMEOFFSET NOT NULL, 
	started_at DATETIMEOFFSET NULL, 
	finished_at DATETIMEOFFSET NULL, 
	type_id VARCHAR(64) NULL, 
	input_tokens INTEGER NULL, 
	output_tokens INTEGER NULL, 
	layout_fingerprint VARCHAR(32) NULL, 
	segment_id VARCHAR(64) NULL, 
	CONSTRAINT extractions_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_extractions_key UNIQUE (tenant_id, key_hash)
);
GO
CREATE INDEX ix_extractions_file ON extractions (tenant_id, file_id);
GO
CREATE INDEX ix_extractions_status ON extractions (status);
GO
CREATE INDEX ix_extractions_team_asked ON extractions (tenant_id, team, asked_at, id);
GO
CREATE INDEX ix_extractions_type_reads ON extractions (tenant_id, team, type_id, status, finished_at);
GO
CREATE TABLE documents_outbox (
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
	CONSTRAINT documents_outbox_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_documents_outbox_due ON documents_outbox (sent_at, next_at);
GO
CREATE TABLE extraction_corrections (
	id INTEGER NOT NULL IDENTITY, 
	tenant_id VARCHAR(64) NOT NULL, 
	extraction_id VARCHAR(64) NOT NULL, 
	field VARCHAR(256) NOT NULL, 
	action VARCHAR(16) NOT NULL DEFAULT 'set', 
	record INTEGER NULL, 
	original VARCHAR(max) NOT NULL, 
	original_confidence FLOAT NOT NULL, 
	corrected VARCHAR(max) NOT NULL, 
	corrected_by VARCHAR(320) NOT NULL, 
	corrected_at DATETIMEOFFSET NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	CONSTRAINT extraction_corrections_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_extraction_corrections_extraction ON extraction_corrections (tenant_id, extraction_id);
GO
CREATE TABLE documents_readings (
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	file_digest VARCHAR(64) NOT NULL, 
	reader_version VARCHAR(32) NOT NULL, 
	settings_key VARCHAR(64) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	pages_total INTEGER NULL, 
	pages_done INTEGER NOT NULL, 
	facts VARCHAR(max) NULL, 
	error_code VARCHAR(64) NULL, 
	error VARCHAR(max) NULL, 
	attempts INTEGER NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	actor VARCHAR(320) NOT NULL, 
	duration_ms INTEGER NULL, 
	settings_full VARCHAR(200) NULL, 
	rendition_id VARCHAR(64) NULL, 
	redraw_tries INTEGER NULL, 
	redrawn_at DATETIMEOFFSET NULL, 
	redraw_stopped BIT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	started_at DATETIMEOFFSET NULL, 
	finished_at DATETIMEOFFSET NULL, 
	CONSTRAINT documents_readings_pkey PRIMARY KEY (tenant_id, team, file_digest, reader_version, settings_key)
);
GO
CREATE INDEX ix_documents_readings_status ON documents_readings (status);
GO
CREATE INDEX ix_documents_readings_team_created ON documents_readings (tenant_id, team, created_at);
GO
CREATE TABLE documents_reading_pages (
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	file_digest VARCHAR(64) NOT NULL, 
	reader_version VARCHAR(32) NOT NULL, 
	settings_key VARCHAR(64) NOT NULL, 
	page INTEGER NOT NULL, 
	body VARBINARY(max) NOT NULL, 
	picture_retries INTEGER NULL, 
	CONSTRAINT documents_reading_pages_pkey PRIMARY KEY (tenant_id, team, file_digest, reader_version, settings_key, page)
);
GO
CREATE TABLE documents_reading_files (
	tenant_id VARCHAR(64) NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	file_digest VARCHAR(64) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT documents_reading_files_pkey PRIMARY KEY (tenant_id, file_id, team)
);
GO
CREATE INDEX ix_documents_reading_files_digest ON documents_reading_files (tenant_id, file_digest);
GO
CREATE TABLE file_splits (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	file_digest VARCHAR(64) NOT NULL, 
	type_ids VARCHAR(max) NULL, 
	status VARCHAR(16) NOT NULL, 
	revision INTEGER NOT NULL DEFAULT '0', 
	alias VARCHAR(64) NOT NULL, 
	page_count INTEGER NULL, 
	error_code VARCHAR(64) NULL, 
	error VARCHAR(max) NULL, 
	asked_by VARCHAR(320) NOT NULL, 
	asked_at DATETIMEOFFSET NOT NULL, 
	finished_at DATETIMEOFFSET NULL, 
	input_tokens INTEGER NULL, 
	output_tokens INTEGER NULL, 
	key_hash VARCHAR(64) NOT NULL, 
	CONSTRAINT file_splits_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_file_splits_key UNIQUE (tenant_id, key_hash)
);
GO
CREATE INDEX ix_file_splits_file ON file_splits (tenant_id, file_id);
GO
CREATE INDEX ix_file_splits_status ON file_splits (status);
GO
CREATE INDEX ix_file_splits_team_asked ON file_splits (tenant_id, team, asked_at, id);
GO
CREATE TABLE split_segments (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	split_id VARCHAR(64) NOT NULL, 
	ordinal INTEGER NOT NULL, 
	type_id VARCHAR(64) NULL, 
	pages VARCHAR(max) NOT NULL, 
	confidence VARCHAR(8) NOT NULL, 
	quote VARCHAR(max) NULL, 
	extraction_id VARCHAR(64) NULL, 
	pending_extraction_id VARCHAR(64) NULL, 
	read_state VARCHAR(16) NOT NULL, 
	CONSTRAINT split_segments_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_split_segments_split ON split_segments (tenant_id, split_id);
GO
CREATE INDEX ix_split_segments_state ON split_segments (read_state);
GO
CREATE TABLE split_corrections (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	split_id VARCHAR(64) NOT NULL, 
	actor VARCHAR(320) NOT NULL, 
	at DATETIMEOFFSET NOT NULL, 
	before VARCHAR(max) NOT NULL, 
	after VARCHAR(max) NOT NULL, 
	revision INTEGER NOT NULL, 
	CONSTRAINT split_corrections_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_split_corrections_split ON split_corrections (tenant_id, split_id);
GO
CREATE TABLE documents_template_copies (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	record_id VARCHAR(200) NOT NULL, 
	source VARCHAR(200) NOT NULL, 
	template_id VARCHAR(200) NOT NULL, 
	version INTEGER NOT NULL, 
	digest VARCHAR(64) NULL, 
	record_version INTEGER NULL, 
	base NVARCHAR(max) NULL, 
	installed_by VARCHAR(320) NOT NULL, 
	installed_at VARCHAR(32) NOT NULL, 
	removed_at VARCHAR(32) NULL, 
	detached_at VARCHAR(32) NULL, 
	detached_by VARCHAR(320) NULL, 
	CONSTRAINT documents_template_copies_pkey PRIMARY KEY (id)
);
GO
CREATE UNIQUE INDEX uq_documents_template_copies_live ON documents_template_copies (tenant_id, team, source, template_id) WHERE removed_at IS NULL AND detached_at IS NULL;
GO
CREATE TABLE document_type_tries (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	type_id VARCHAR(64) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	draft VARCHAR(max) NOT NULL, 
	files INTEGER NOT NULL, 
	asked_by VARCHAR(320) NOT NULL, 
	asked_at DATETIMEOFFSET NOT NULL, 
	finished_at DATETIMEOFFSET NULL, 
	CONSTRAINT document_type_tries_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_document_type_tries_type ON document_type_tries (tenant_id, type_id);
GO
CREATE UNIQUE INDEX uq_document_type_tries_running ON document_type_tries (tenant_id, team, type_id) WHERE status = 'running';
GO
CREATE TABLE document_type_try_files (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	try_id VARCHAR(64) NOT NULL, 
	ordinal INTEGER NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	records VARCHAR(max) NULL, 
	error_code VARCHAR(64) NULL, 
	error VARCHAR(max) NULL, 
	CONSTRAINT document_type_try_files_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_document_type_try_files_file ON document_type_try_files (tenant_id, file_id);
GO
CREATE INDEX ix_document_type_try_files_try ON document_type_try_files (tenant_id, try_id);
GO
CREATE TABLE documents_heartbeats (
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
	CONSTRAINT documents_heartbeats_pkey PRIMARY KEY (process, instance)
);
GO
IF SCHEMA_ID(N'ops_security') IS NULL EXEC (N'CREATE SCHEMA ops_security AUTHORIZATION dbo');
GO
CREATE FUNCTION ops_security.documents_tenant_read (@tenant_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS visible WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) OR USER_NAME() = N'ops_documents_system';
GO
CREATE FUNCTION ops_security.documents_tenant_write (@tenant_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS allowed WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) OR USER_NAME() = N'ops_documents_system';
GO
CREATE FUNCTION ops_security.documents_team_read (@tenant_id VARCHAR(64), @team_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS visible WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) AND (CAST(SESSION_CONTEXT(N'scope') AS NVARCHAR(16)) = N'tenant' OR @team_id = CAST(SESSION_CONTEXT(N'team_id') AS VARCHAR(64))) OR USER_NAME() = N'ops_documents_system';
GO
CREATE FUNCTION ops_security.documents_team_write (@tenant_id VARCHAR(64), @team_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS allowed WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) AND (CAST(SESSION_CONTEXT(N'scope') AS NVARCHAR(16)) = N'tenant' OR @team_id = CAST(SESSION_CONTEXT(N'team_id') AS VARCHAR(64))) OR USER_NAME() = N'ops_documents_system';
GO
CREATE SECURITY POLICY ops_security.document_types_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.document_types,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_types AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_types AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.document_type_versions_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.document_type_versions,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_versions AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_versions AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.document_type_samples_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.document_type_samples,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_samples AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_samples AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.document_type_tests_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.document_type_tests,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_tests AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_tests AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.document_type_examples_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.document_type_examples,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_examples AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_examples AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.documents_jobs_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.documents_jobs,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_jobs AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_jobs AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.documents_exports_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.documents_exports,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_exports AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_exports AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.extractions_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.extractions,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.extractions AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.extractions AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.documents_outbox_tenant
    ADD FILTER PREDICATE ops_security.documents_tenant_read(tenant_id) ON dbo.documents_outbox,
    ADD BLOCK PREDICATE ops_security.documents_tenant_write(tenant_id) ON dbo.documents_outbox AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_tenant_write(tenant_id) ON dbo.documents_outbox AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.extraction_corrections_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.extraction_corrections,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.extraction_corrections AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.extraction_corrections AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.documents_readings_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.documents_readings,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_readings AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_readings AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.documents_reading_pages_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.documents_reading_pages,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_reading_pages AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_reading_pages AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.documents_reading_files_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.documents_reading_files,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_reading_files AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_reading_files AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.file_splits_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.file_splits,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.file_splits AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.file_splits AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.split_segments_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.split_segments,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.split_segments AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.split_segments AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.split_corrections_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.split_corrections,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.split_corrections AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.split_corrections AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.documents_template_copies_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.documents_template_copies,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_template_copies AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.documents_template_copies AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.document_type_tries_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.document_type_tries,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_tries AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_tries AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.document_type_try_files_isolation
    ADD FILTER PREDICATE ops_security.documents_team_read(tenant_id, team) ON dbo.document_type_try_files,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_try_files AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.documents_team_write(tenant_id, team) ON dbo.document_type_try_files AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE TABLE alembic_version_documents (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_documents_pkc PRIMARY KEY (version_num)
);
GO
INSERT INTO alembic_version_documents (version_num) VALUES ('20261227_1140_type_tries');
GO
