-- Ops AI schema for SQL Server, compiled from the store models by deploy/database/mssql.py; do not edit.
-- For review; apply bundle.sql, not these.
-- models-service, stamped at 20261228_1000_cached_tokens
CREATE TABLE provider_connections (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	type VARCHAR(32) NOT NULL, 
	base_url VARCHAR(400) NULL, 
	key_ref VARCHAR(120) NULL, 
	api_version VARCHAR(32) NULL, 
	region VARCHAR(64) NULL, 
	observed_region VARCHAR(64) NULL, 
	created_at VARCHAR(32) NOT NULL, 
	written_from VARCHAR(64) NULL, 
	CONSTRAINT provider_connections_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_provider_connections_tenant_name UNIQUE (tenant_id, name)
);
GO
CREATE INDEX ix_provider_connections_type ON provider_connections (type);
GO
CREATE TABLE provider_keys (
	tenant_id VARCHAR(64) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	ciphertext VARCHAR(max) NOT NULL, 
	version INTEGER NOT NULL, 
	created_by VARCHAR(320) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(), 
	rotated_at DATETIMEOFFSET NULL, 
	CONSTRAINT provider_keys_pkey PRIMARY KEY (tenant_id, name)
);
GO
CREATE INDEX ix_provider_keys_created_at ON provider_keys (tenant_id, created_at);
GO
CREATE INDEX ix_provider_keys_rotated_at ON provider_keys (tenant_id, rotated_at);
GO
CREATE TABLE model_keys (
	id VARCHAR(200) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	budget NUMERIC(18, 6) NOT NULL, 
	spent NUMERIC(18, 6) NOT NULL, 
	rate_limit_per_minute INTEGER NOT NULL, 
	expires_at DATETIMEOFFSET NULL, 
	status VARCHAR(16) NOT NULL, 
	secret_hash VARCHAR(64) NOT NULL, 
	previous_secret_hash VARCHAR(64) NULL, 
	previous_valid_until DATETIMEOFFSET NULL, 
	created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(), 
	rotated_at DATETIMEOFFSET NULL, 
	tenant_budget NUMERIC(18, 6) NULL, 
	daily_cap NUMERIC(18, 6) NULL, 
	CONSTRAINT model_keys_pkey PRIMARY KEY (id), 
	CONSTRAINT model_keys_secret_hash_key UNIQUE (secret_hash)
);
GO
CREATE UNIQUE INDEX model_keys_previous_secret_hash_key ON model_keys (previous_secret_hash) WHERE previous_secret_hash IS NOT NULL;
GO
CREATE TABLE model_key_tenants (
	key_id VARCHAR(200) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	budget NUMERIC(18, 6) NOT NULL, 
	spent NUMERIC(18, 6) NOT NULL, 
	CONSTRAINT model_key_tenants_pkey PRIMARY KEY (key_id, tenant_id)
);
GO
CREATE TABLE model_call_log (
	id VARCHAR(64) NOT NULL, 
	key_id VARCHAR(200) NOT NULL, 
	alias VARCHAR(120) NOT NULL, 
	alias_version INTEGER NULL, 
	provider_model VARCHAR(200) NULL, 
	input_tokens INTEGER NOT NULL, 
	output_tokens INTEGER NOT NULL, 
	cost NUMERIC(18, 6) NOT NULL, 
	latency_ms INTEGER NOT NULL, 
	outcome VARCHAR(16) NOT NULL, 
	reason VARCHAR(64) NULL, 
	sensitivity VARCHAR(16) NULL, 
	run_id VARCHAR(64) NULL, 
	step_id VARCHAR(200) NULL, 
	thread_id VARCHAR(64) NULL, 
	request_hash VARCHAR(64) NULL, 
	attempt_of VARCHAR(64) NULL, 
	cached_input_tokens INTEGER NOT NULL DEFAULT '0', 
	cache_write_tokens INTEGER NOT NULL DEFAULT '0', 
	tenant_id VARCHAR(64) NULL, 
	created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(), 
	images INTEGER NOT NULL DEFAULT '0', 
	served_by_shared BIT NOT NULL DEFAULT 0, 
	CONSTRAINT model_call_log_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_model_call_log_alias ON model_call_log (alias);
GO
CREATE INDEX ix_model_call_log_created_at ON model_call_log (created_at);
GO
CREATE INDEX ix_model_call_log_key_id ON model_call_log (key_id);
GO
CREATE INDEX ix_model_call_log_key_run ON model_call_log (key_id, run_id);
GO
CREATE INDEX ix_model_call_log_outcome ON model_call_log (outcome);
GO
CREATE INDEX ix_model_call_log_tenant_created ON model_call_log (tenant_id, created_at);
GO
CREATE INDEX ix_model_call_log_thread_id ON model_call_log (thread_id);
GO
CREATE TABLE models_outbox (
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
	CONSTRAINT models_outbox_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_models_outbox_due ON models_outbox (sent_at, next_at);
GO
CREATE TABLE model_calls_untenanted (
	id VARCHAR(64) NOT NULL, 
	key_id VARCHAR(200) NOT NULL, 
	alias VARCHAR(120) NOT NULL, 
	alias_version INTEGER NULL, 
	provider_model VARCHAR(200) NULL, 
	input_tokens INTEGER NOT NULL, 
	output_tokens INTEGER NOT NULL, 
	cost NUMERIC(18, 6) NOT NULL, 
	latency_ms INTEGER NOT NULL, 
	outcome VARCHAR(16) NOT NULL, 
	reason VARCHAR(64) NULL, 
	sensitivity VARCHAR(16) NULL, 
	run_id VARCHAR(64) NULL, 
	step_id VARCHAR(200) NULL, 
	thread_id VARCHAR(64) NULL, 
	request_hash VARCHAR(64) NULL, 
	attempt_of VARCHAR(64) NULL, 
	cached_input_tokens INTEGER NOT NULL DEFAULT '0', 
	cache_write_tokens INTEGER NOT NULL DEFAULT '0', 
	created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(), 
	images INTEGER NOT NULL DEFAULT '0', 
	CONSTRAINT model_calls_untenanted_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_model_calls_untenanted_created_at ON model_calls_untenanted (created_at);
GO
CREATE INDEX ix_model_calls_untenanted_key_id ON model_calls_untenanted (key_id);
GO
CREATE INDEX ix_model_calls_untenanted_thread_id ON model_calls_untenanted (thread_id);
GO
CREATE TABLE model_key_spend (
	key_id VARCHAR(200) NOT NULL, 
	period VARCHAR(80) NOT NULL, 
	amount NUMERIC(18, 6) NOT NULL, 
	calls INTEGER NOT NULL, 
	starts_at DATETIMEOFFSET NOT NULL, 
	last_call_s FLOAT NOT NULL, 
	CONSTRAINT model_key_spend_pkey PRIMARY KEY (key_id, period)
);
GO
CREATE TABLE model_budgets (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(200) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	kind VARCHAR(8) NOT NULL, 
	created_by VARCHAR(80) NOT NULL, 
	expires_at DATETIMEOFFSET NULL, 
	parent_id VARCHAR(200) NULL, 
	max_cost NUMERIC(18, 6) NULL, 
	max_calls INTEGER NULL, 
	max_tokens BIGINT NULL, 
	spent_cost NUMERIC(18, 6) NOT NULL DEFAULT '0', 
	spent_calls INTEGER NOT NULL DEFAULT '0', 
	spent_tokens BIGINT NOT NULL DEFAULT '0', 
	reserved_cost NUMERIC(18, 6) NOT NULL DEFAULT '0', 
	reserved_calls INTEGER NOT NULL DEFAULT '0', 
	reserved_tokens BIGINT NOT NULL DEFAULT '0', 
	closing_keys NVARCHAR(max) NOT NULL, 
	check_calls NVARCHAR(max) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(), 
	updated_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(), 
	CONSTRAINT model_budgets_pkey PRIMARY KEY (tenant_id, id)
);
GO
CREATE INDEX ix_model_budgets_parent ON model_budgets (tenant_id, parent_id);
GO
CREATE TABLE model_budget_reservations (
	id VARCHAR(64) NOT NULL, 
	budget_id VARCHAR(200) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	cost NUMERIC(18, 6) NOT NULL, 
	calls INTEGER NOT NULL, 
	tokens BIGINT NOT NULL, 
	expires_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT model_budget_reservations_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_model_budget_reservations_budget ON model_budget_reservations (tenant_id, budget_id);
GO
CREATE INDEX ix_model_budget_reservations_expires ON model_budget_reservations (expires_at);
GO
CREATE TABLE model_replays (
	tenant_id VARCHAR(64) NOT NULL, 
	replay_key VARCHAR(240) NOT NULL, 
	request_hash VARCHAR(64) NOT NULL, 
	response NVARCHAR(max) NOT NULL, 
	call_id VARCHAR(64) NOT NULL, 
	created_at DATETIMEOFFSET NOT NULL DEFAULT SYSDATETIMEOFFSET(), 
	expires_at DATETIMEOFFSET NOT NULL, 
	CONSTRAINT model_replays_pkey PRIMARY KEY (tenant_id, replay_key, request_hash)
);
GO
CREATE INDEX ix_model_replays_expires ON model_replays (expires_at);
GO
CREATE TABLE model_aliases (
	tenant_id VARCHAR(64) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	version INTEGER NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	provider_id VARCHAR(64) NOT NULL, 
	model_id VARCHAR(200) NOT NULL, 
	cleared_sensitivity VARCHAR(16) NOT NULL, 
	input_per_million NUMERIC(18, 6) NOT NULL, 
	output_per_million NUMERIC(18, 6) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	created_at VARCHAR(32) NOT NULL, 
	reasoning_effort VARCHAR(16) NULL, 
	images BIT NOT NULL DEFAULT 0, 
	cached_input_per_million NUMERIC(18, 6) NULL, 
	cache_write_per_million NUMERIC(18, 6) NULL, 
	CONSTRAINT model_aliases_pkey PRIMARY KEY (tenant_id, name, version), 
	CONSTRAINT model_aliases_provider_id_fkey FOREIGN KEY(provider_id) REFERENCES provider_connections (id)
);
GO
CREATE UNIQUE INDEX ux_model_aliases_current ON model_aliases (tenant_id, name) WHERE status = 'current';
GO
IF SCHEMA_ID(N'ops_security') IS NULL EXEC (N'CREATE SCHEMA ops_security AUTHORIZATION dbo');
GO
CREATE FUNCTION ops_security.models_tenant_read (@tenant_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS visible WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) OR USER_NAME() = N'ops_models_system';
GO
CREATE FUNCTION ops_security.models_tenant_write (@tenant_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS allowed WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) OR USER_NAME() = N'ops_models_system';
GO
CREATE SECURITY POLICY ops_security.provider_connections_tenant
    ADD FILTER PREDICATE ops_security.models_tenant_read(tenant_id) ON dbo.provider_connections,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.provider_connections AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.provider_connections AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.provider_keys_tenant
    ADD FILTER PREDICATE ops_security.models_tenant_read(tenant_id) ON dbo.provider_keys,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.provider_keys AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.provider_keys AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.model_key_tenants_tenant
    ADD FILTER PREDICATE ops_security.models_tenant_read(tenant_id) ON dbo.model_key_tenants,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_key_tenants AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_key_tenants AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.model_call_log_tenant
    ADD FILTER PREDICATE ops_security.models_tenant_read(tenant_id) ON dbo.model_call_log,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_call_log AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_call_log AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.model_budgets_tenant
    ADD FILTER PREDICATE ops_security.models_tenant_read(tenant_id) ON dbo.model_budgets,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_budgets AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_budgets AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.model_budget_reservations_tenant
    ADD FILTER PREDICATE ops_security.models_tenant_read(tenant_id) ON dbo.model_budget_reservations,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_budget_reservations AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_budget_reservations AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.model_replays_tenant
    ADD FILTER PREDICATE ops_security.models_tenant_read(tenant_id) ON dbo.model_replays,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_replays AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_replays AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.model_aliases_tenant
    ADD FILTER PREDICATE ops_security.models_tenant_read(tenant_id) ON dbo.model_aliases,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_aliases AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.models_tenant_write(tenant_id) ON dbo.model_aliases AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE TABLE alembic_version_models (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_models_pkc PRIMARY KEY (version_num)
);
GO
INSERT INTO alembic_version_models (version_num) VALUES ('20261228_1000_cached_tokens');
GO
