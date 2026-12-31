-- Ops AI schema for SQL Server, compiled from the store models by deploy/database/mssql.py; do not edit.
-- For review; apply bundle.sql, not these.
-- files-service, stamped at 20261229_0900_written_templates
CREATE TABLE files (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	mime VARCHAR(127) NOT NULL, 
	sniffed_mime VARCHAR(127) NULL, 
	size BIGINT NOT NULL, 
	digest VARCHAR(64) NULL, 
	purpose VARCHAR(32) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	scan_status VARCHAR(16) NOT NULL, 
	scan_engine VARCHAR(64) NULL, 
	scan_at DATETIMEOFFSET NULL, 
	scan_detail VARCHAR(500) NULL, 
	sensitivity VARCHAR(16) NOT NULL, 
	sensitivity_suggested BIT NOT NULL, 
	retention_class_id VARCHAR(64) NOT NULL, 
	delete_after DATE NULL, 
	immutable BIT NOT NULL, 
	storage_backend VARCHAR(16) NOT NULL, 
	storage_container VARCHAR(255) NOT NULL, 
	storage_key VARCHAR(512) NOT NULL, 
	multipart_upload_id VARCHAR(255) NULL, 
	declared_size BIGINT NOT NULL, 
	declared_digest VARCHAR(64) NULL, 
	upload_expires_at DATETIMEOFFSET NULL, 
	uploaded_by VARCHAR(320) NOT NULL, 
	maker_id VARCHAR(320) NULL, 
	uploaded_at DATETIMEOFFSET NOT NULL, 
	version_count INTEGER NOT NULL, 
	data NVARCHAR(max) NULL, 
	read_as VARCHAR(64) NULL, 
	read_path VARCHAR(16) NULL, 
	source_scope VARCHAR(16) NOT NULL, 
	source_key_hash VARCHAR(64) NOT NULL, 
	source_id VARCHAR(1024) NULL, 
	source_path VARCHAR(1024) NULL, 
	removed_at DATETIMEOFFSET NULL, 
	access_list NVARCHAR(max) NULL, 
	access_read_at DATETIMEOFFSET NULL, 
	watch_id VARCHAR(64) NULL, 
	source_marker VARCHAR(200) NULL, 
	gone_count INTEGER NOT NULL DEFAULT '0', 
	CONSTRAINT files_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_files_delete_after ON files (tenant_id, delete_after);
GO
CREATE INDEX ix_files_name ON files (tenant_id, name);
GO
CREATE INDEX ix_files_purpose ON files (tenant_id, purpose);
GO
CREATE INDEX ix_files_read_as ON files (tenant_id, read_as, team);
GO
CREATE INDEX ix_files_read_path ON files (tenant_id, read_path);
GO
CREATE INDEX ix_files_scan_status ON files (tenant_id, scan_status);
GO
CREATE INDEX ix_files_sensitivity ON files (tenant_id, sensitivity);
GO
CREATE INDEX ix_files_size ON files (tenant_id, size);
GO
CREATE INDEX ix_files_team_status ON files (tenant_id, team, status, uploaded_at);
GO
CREATE INDEX ix_files_uploaded_at ON files (tenant_id, uploaded_at);
GO
CREATE UNIQUE INDEX ux_files_source_key ON files (tenant_id, team, source_scope, source_key_hash);
GO
CREATE TABLE files_outbox (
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
	CONSTRAINT files_outbox_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_files_outbox_due ON files_outbox (sent_at, next_at);
GO
CREATE TABLE file_blobs (
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	digest VARCHAR(64) NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	CONSTRAINT file_blobs_pkey PRIMARY KEY (tenant_id, team, digest)
);
GO
CREATE TABLE file_versions (
	file_id VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	digest VARCHAR(64) NOT NULL, 
	size BIGINT NOT NULL, 
	storage_key VARCHAR(512) NOT NULL, 
	uploaded_by VARCHAR(320) NOT NULL, 
	uploaded_at DATETIMEOFFSET NOT NULL, 
	[current] BIT NOT NULL, 
	source_tag VARCHAR(200) NULL, 
	source_changed_at DATETIMEOFFSET NULL, 
	scan_status VARCHAR(16) NOT NULL, 
	scan_at DATETIMEOFFSET NULL, 
	team VARCHAR(64) NOT NULL, 
	CONSTRAINT file_versions_pkey PRIMARY KEY (file_id, version)
);
GO
CREATE TABLE file_references (
	file_id VARCHAR(64) NOT NULL, 
	ref_type VARCHAR(32) NOT NULL, 
	ref_id VARCHAR(128) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	owner_service VARCHAR(32) NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	href VARCHAR(512) NULL, 
	added_at DATETIMEOFFSET NOT NULL, 
	blocked VARCHAR(500) NULL, 
	team VARCHAR(64) NOT NULL, 
	CONSTRAINT file_references_pkey PRIMARY KEY (file_id, ref_type, ref_id)
);
GO
CREATE INDEX ix_file_references_owner ON file_references (tenant_id, ref_type, ref_id);
GO
CREATE TABLE file_idempotency (
	tenant_id VARCHAR(64) NOT NULL, 
	key_hash VARCHAR(64) NOT NULL, 
	request_hash VARCHAR(64) NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT file_idempotency_pkey PRIMARY KEY (tenant_id, key_hash)
);
GO
CREATE INDEX ix_file_idempotency_file ON file_idempotency (tenant_id, file_id);
GO
CREATE TABLE file_legal_holds (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	placed_by VARCHAR(320) NOT NULL, 
	placed_at DATETIMEOFFSET NOT NULL, 
	reason VARCHAR(500) NOT NULL, 
	released_by VARCHAR(320) NULL, 
	released_at DATETIMEOFFSET NULL, 
	release_reason VARCHAR(500) NULL, 
	team VARCHAR(64) NOT NULL, 
	CONSTRAINT file_legal_holds_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_file_legal_holds_file ON file_legal_holds (file_id, released_at);
GO
CREATE TABLE written_items (
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	maker_id VARCHAR(320) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	title NVARCHAR(400) NOT NULL, 
	revision INTEGER NOT NULL, 
	version INTEGER NOT NULL, 
	bytes INTEGER NOT NULL, 
	parts INTEGER NOT NULL, 
	preview NVARCHAR(max) NULL, 
	format INTEGER NOT NULL, 
	type_id VARCHAR(64) NULL, 
	type_version INTEGER NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	updated_at DATETIMEOFFSET NOT NULL, 
	deleted_at DATETIMEOFFSET NULL, 
	purge_after DATETIMEOFFSET NULL, 
	CONSTRAINT written_items_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_written_items_list ON written_items (tenant_id, team, maker_id, updated_at, id);
GO
CREATE INDEX ix_written_items_purge ON written_items (purge_after);
GO
CREATE INDEX ix_written_items_title ON written_items (tenant_id, maker_id, title);
GO
CREATE TABLE written_units (
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	maker_id VARCHAR(320) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	unit_id VARCHAR(64) NOT NULL, 
	from_rev INTEGER NOT NULL, 
	to_rev INTEGER NOT NULL, 
	written_by VARCHAR(320) NOT NULL, 
	parent_id VARCHAR(64) NOT NULL, 
	slot SMALLINT NOT NULL, 
	pos VARCHAR(64) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	body NVARCHAR(max) NOT NULL, 
	body_hash VARCHAR(64) NOT NULL, 
	CONSTRAINT written_units_pkey PRIMARY KEY (item_id, unit_id, from_rev)
);
GO
CREATE INDEX ix_written_units_current ON written_units (item_id, to_rev, parent_id, slot, pos);
GO
CREATE INDEX ix_written_units_from ON written_units (item_id, from_rev);
GO
CREATE TABLE written_versions (
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	maker_id VARCHAR(320) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	number INTEGER NOT NULL, 
	first_rev INTEGER NOT NULL, 
	last_rev INTEGER NOT NULL, 
	turn_id VARCHAR(128) NULL, 
	sitting_id VARCHAR(128) NULL, 
	run_id VARCHAR(128) NULL, 
	thread_id VARCHAR(128) NULL, 
	author VARCHAR(320) NOT NULL, 
	author_kind VARCHAR(16) NOT NULL, 
	also_by_person BIT NOT NULL, 
	changes NVARCHAR(max) NOT NULL, 
	closed_at DATETIMEOFFSET NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	updated_at DATETIMEOFFSET NOT NULL, 
	line NVARCHAR(400) NULL, 
	CONSTRAINT written_versions_pkey PRIMARY KEY (item_id, number)
);
GO
CREATE INDEX ix_written_versions_turn ON written_versions (tenant_id, turn_id);
GO
CREATE TABLE written_saves (
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	maker_id VARCHAR(320) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	rev INTEGER NOT NULL, 
	number INTEGER NOT NULL, 
	author VARCHAR(320) NOT NULL, 
	turn_id VARCHAR(128) NULL, 
	sitting_id VARCHAR(128) NULL, 
	request_hash VARCHAR(64) NULL, 
	changed NVARCHAR(max) NOT NULL, 
	touched NVARCHAR(max) NOT NULL, 
	leftovers NVARCHAR(max) NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT written_saves_pkey PRIMARY KEY (item_id, rev)
);
GO
CREATE INDEX ix_written_saves_created ON written_saves (created_at);
GO
CREATE TABLE written_brands (
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	body NVARCHAR(max) NOT NULL, 
	created_by VARCHAR(320) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT written_brands_pkey PRIMARY KEY (tenant_id, team, version)
);
GO
CREATE TABLE written_templates (
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	name NVARCHAR(200) NOT NULL, 
	name_key NVARCHAR(200) NOT NULL, 
	description NVARCHAR(1000) NOT NULL, 
	version INTEGER NOT NULL, 
	seed_version INTEGER NULL, 
	preview NVARCHAR(max) NOT NULL, 
	body NVARCHAR(max) NOT NULL, 
	created_by VARCHAR(320) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	updated_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT written_templates_pkey PRIMARY KEY (tenant_id, team, id), 
	CONSTRAINT uq_written_templates_name UNIQUE (tenant_id, team, name_key)
);
GO
CREATE TABLE written_threads (
	tenant_id VARCHAR(64) NOT NULL, 
	thread_id VARCHAR(128) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	maker_id VARCHAR(320) NOT NULL, 
	number INTEGER NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT written_threads_pkey PRIMARY KEY (tenant_id, thread_id, item_id), 
	CONSTRAINT uq_written_threads_number UNIQUE (tenant_id, team, thread_id, maker_id, number)
);
GO
CREATE TABLE written_made (
	tenant_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	maker_id VARCHAR(320) NOT NULL, 
	item_id VARCHAR(64) NOT NULL, 
	export_id VARCHAR(64) NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	format VARCHAR(8) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT written_made_pkey PRIMARY KEY (item_id, export_id), 
	CONSTRAINT uq_written_made_file UNIQUE (tenant_id, file_id)
);
GO
CREATE TABLE file_read_requests (
	tenant_id VARCHAR(64) NOT NULL, 
	request_key VARCHAR(200) NOT NULL, 
	file_id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	requested_by VARCHAR(320) NOT NULL, 
	document_type_id VARCHAR(64) NULL, 
	version INTEGER NULL, 
	type_name VARCHAR(200) NULL, 
	status VARCHAR(16) NOT NULL, 
	run_id VARCHAR(64) NULL, 
	requested_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT file_read_requests_pkey PRIMARY KEY (tenant_id, request_key)
);
GO
CREATE INDEX ix_file_read_requests_file ON file_read_requests (tenant_id, file_id);
GO
CREATE TABLE storage_settings (
	tenant_id VARCHAR(64) NOT NULL, 
	version INTEGER NOT NULL, 
	document VARCHAR(max) NOT NULL, 
	updated_by VARCHAR(320) NOT NULL, 
	updated_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT storage_settings_pkey PRIMARY KEY (tenant_id)
);
GO
CREATE TABLE storage_credentials (
	tenant_id VARCHAR(64) NOT NULL, 
	name VARCHAR(64) NOT NULL, 
	kind VARCHAR(32) NOT NULL, 
	sealed VARCHAR(max) NOT NULL, 
	set_by VARCHAR(320) NOT NULL, 
	set_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT storage_credentials_pkey PRIMARY KEY (tenant_id, name)
);
GO
CREATE TABLE storage_settings_audit (
	id INTEGER NOT NULL IDENTITY, 
	tenant_id VARCHAR(64) NOT NULL, 
	action VARCHAR(32) NOT NULL, 
	subject VARCHAR(64) NOT NULL, 
	detail VARCHAR(max) NOT NULL, 
	actor VARCHAR(320) NOT NULL, 
	at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT storage_settings_audit_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_storage_settings_audit_tenant ON storage_settings_audit (tenant_id, at);
GO
CREATE TABLE file_watches (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	plugin VARCHAR(120) NOT NULL, 
	source VARCHAR(120) NOT NULL, 
	connection_id VARCHAR(64) NULL, 
	[values] NVARCHAR(max) NOT NULL, 
	value_names NVARCHAR(max) NULL, 
	place NVARCHAR(max) NOT NULL, 
	created_by VARCHAR(320) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL, 
	updated_at DATETIMEOFFSET NOT NULL, 
	check_requested_at DATETIMEOFFSET NULL, 
	lease_owner VARCHAR(64) NULL, 
	lease_until DATETIMEOFFSET NULL, 
	last_check_at DATETIMEOFFSET NULL, 
	last_outcome NVARCHAR(max) NULL, 
	next_event INTEGER NOT NULL DEFAULT '1', 
	refused_sizes NVARCHAR(max) NULL, 
	CONSTRAINT file_watches_pkey PRIMARY KEY (tenant_id, id)
);
GO
CREATE INDEX ix_file_watches_requested ON file_watches (check_requested_at);
GO
CREATE TABLE file_watch_events (
	tenant_id VARCHAR(64) NOT NULL, 
	watch_id VARCHAR(64) NOT NULL, 
	number INTEGER NOT NULL, 
	team VARCHAR(64) NOT NULL, 
	file_id VARCHAR(64) NULL, 
	version INTEGER NULL, 
	kind VARCHAR(16) NOT NULL, 
	reason VARCHAR(500) NULL, 
	code VARCHAR(32) NULL, 
	size BIGINT NULL, 
	path VARCHAR(1024) NULL, 
	at DATETIMEOFFSET NOT NULL, 
	linked_file_id VARCHAR(64) NULL, 
	CONSTRAINT file_watch_events_pkey PRIMARY KEY (tenant_id, watch_id, number)
);
GO
CREATE INDEX ix_file_watch_events_at ON file_watch_events (at);
GO
IF SCHEMA_ID(N'ops_security') IS NULL EXEC (N'CREATE SCHEMA ops_security AUTHORIZATION dbo');
GO
CREATE FUNCTION ops_security.files_tenant_read (@tenant_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS visible WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) OR USER_NAME() = N'ops_files_system';
GO
CREATE FUNCTION ops_security.files_tenant_write (@tenant_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS allowed WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) OR USER_NAME() = N'ops_files_system';
GO
CREATE FUNCTION ops_security.files_team_read (@tenant_id VARCHAR(64), @team_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS visible WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) AND (CAST(SESSION_CONTEXT(N'scope') AS NVARCHAR(16)) = N'tenant' OR @team_id = CAST(SESSION_CONTEXT(N'team_id') AS VARCHAR(64))) OR USER_NAME() = N'ops_files_system';
GO
CREATE FUNCTION ops_security.files_team_write (@tenant_id VARCHAR(64), @team_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS allowed WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) AND (CAST(SESSION_CONTEXT(N'scope') AS NVARCHAR(16)) = N'tenant' OR @team_id = CAST(SESSION_CONTEXT(N'team_id') AS VARCHAR(64))) OR USER_NAME() = N'ops_files_system';
GO
CREATE SECURITY POLICY ops_security.files_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.files,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.files AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.files AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.files_outbox_tenant
    ADD FILTER PREDICATE ops_security.files_tenant_read(tenant_id) ON dbo.files_outbox,
    ADD BLOCK PREDICATE ops_security.files_tenant_write(tenant_id) ON dbo.files_outbox AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_tenant_write(tenant_id) ON dbo.files_outbox AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.file_blobs_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.file_blobs,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_blobs AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_blobs AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.file_versions_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.file_versions,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_versions AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_versions AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.file_references_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.file_references,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_references AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_references AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.file_idempotency_tenant
    ADD FILTER PREDICATE ops_security.files_tenant_read(tenant_id) ON dbo.file_idempotency,
    ADD BLOCK PREDICATE ops_security.files_tenant_write(tenant_id) ON dbo.file_idempotency AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_tenant_write(tenant_id) ON dbo.file_idempotency AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.file_legal_holds_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.file_legal_holds,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_legal_holds AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_legal_holds AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.written_items_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.written_items,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_items AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_items AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.written_units_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.written_units,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_units AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_units AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.written_versions_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.written_versions,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_versions AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_versions AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.written_saves_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.written_saves,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_saves AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_saves AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.written_brands_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.written_brands,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_brands AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_brands AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.written_templates_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.written_templates,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_templates AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_templates AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.written_threads_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.written_threads,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_threads AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_threads AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.written_made_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.written_made,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_made AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.written_made AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.file_read_requests_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.file_read_requests,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_read_requests AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_read_requests AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.storage_settings_tenant
    ADD FILTER PREDICATE ops_security.files_tenant_read(tenant_id) ON dbo.storage_settings,
    ADD BLOCK PREDICATE ops_security.files_tenant_write(tenant_id) ON dbo.storage_settings AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_tenant_write(tenant_id) ON dbo.storage_settings AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.storage_credentials_tenant
    ADD FILTER PREDICATE ops_security.files_tenant_read(tenant_id) ON dbo.storage_credentials,
    ADD BLOCK PREDICATE ops_security.files_tenant_write(tenant_id) ON dbo.storage_credentials AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_tenant_write(tenant_id) ON dbo.storage_credentials AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.storage_settings_audit_tenant
    ADD FILTER PREDICATE ops_security.files_tenant_read(tenant_id) ON dbo.storage_settings_audit,
    ADD BLOCK PREDICATE ops_security.files_tenant_write(tenant_id) ON dbo.storage_settings_audit AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_tenant_write(tenant_id) ON dbo.storage_settings_audit AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.file_watches_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.file_watches,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_watches AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_watches AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.file_watch_events_isolation
    ADD FILTER PREDICATE ops_security.files_team_read(tenant_id, team) ON dbo.file_watch_events,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_watch_events AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.files_team_write(tenant_id, team) ON dbo.file_watch_events AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE TABLE alembic_version_files (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_files_pkc PRIMARY KEY (version_num)
);
GO
INSERT INTO alembic_version_files (version_num) VALUES ('20261229_0900_written_templates');
GO
