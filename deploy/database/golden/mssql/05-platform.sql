-- Ops AI schema for SQL Server, compiled from the store models by deploy/database/mssql.py; do not edit.
-- For review; apply bundle.sql, not these.
-- platform-service, stamped at 20261223_1600_risk_list_index
CREATE TABLE tenants (
	id VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	allowed_domains NVARCHAR(max) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	permission_version INTEGER NOT NULL DEFAULT '1', 
	security_team_id VARCHAR(64) NULL, 
	default_team_id VARCHAR(64) NULL, 
	closed_at VARCHAR(40) NULL, 
	closed_by VARCHAR(64) NULL, 
	CONSTRAINT tenants_pkey PRIMARY KEY (id), 
	CONSTRAINT ck_tenants_id_not_reserved CHECK (SUBSTRING(id, 1, 1) <> '_')
);
GO
CREATE TABLE signin_email_failures (
	email_hash VARCHAR(64) NOT NULL, 
	failures INTEGER NOT NULL, 
	first_failed_at VARCHAR(40) NOT NULL, 
	locked_until VARCHAR(40) NULL, 
	CONSTRAINT signin_email_failures_pkey PRIMARY KEY (email_hash)
);
GO
CREATE TABLE oauth_clients (
	id VARCHAR(64) NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	redirect_uris NVARCHAR(max) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	consented_at VARCHAR(40) NULL, 
	tenant_id VARCHAR(64) NULL, 
	CONSTRAINT oauth_clients_pkey PRIMARY KEY (id)
);
GO
CREATE TABLE oauth_address_counts (
	kind VARCHAR(16) NOT NULL, 
	address VARCHAR(64) NOT NULL, 
	hits INTEGER NOT NULL, 
	window_start VARCHAR(40) NOT NULL, 
	CONSTRAINT oauth_address_counts_pkey PRIMARY KEY (kind, address)
);
GO
CREATE TABLE platform_outbox (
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
	CONSTRAINT platform_outbox_pkey PRIMARY KEY (id)
);
GO
CREATE INDEX ix_platform_outbox_due ON platform_outbox (sent_at, next_at);
GO
CREATE TABLE teams (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	owner_groups NVARCHAR(max) NOT NULL, 
	scope VARCHAR(16) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	status VARCHAR(16) NOT NULL DEFAULT 'active', 
	archived_at VARCHAR(40) NULL, 
	name_key VARCHAR(200) NOT NULL, 
	template_id VARCHAR(64) NULL, 
	protection VARCHAR(16) NOT NULL DEFAULT 'none', 
	CONSTRAINT teams_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_teams_tenant_id UNIQUE (tenant_id, id), 
	CONSTRAINT uq_teams_tenant_name UNIQUE (tenant_id, name_key), 
	CONSTRAINT teams_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_teams_tenant_id ON teams (tenant_id);
GO
CREATE TABLE users (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	email VARCHAR(320) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	CONSTRAINT users_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_users_tenant_email UNIQUE (tenant_id, email), 
	CONSTRAINT uq_users_tenant_id UNIQUE (tenant_id, id), 
	CONSTRAINT users_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_users_tenant_id ON users (tenant_id);
GO
CREATE TABLE roles (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	builtin BIT NOT NULL, 
	description VARCHAR(500) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	CONSTRAINT roles_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT roles_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_roles_builtin ON roles (tenant_id, builtin);
GO
CREATE INDEX ix_roles_name ON roles (tenant_id, name);
GO
CREATE TABLE groups (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	provider_id VARCHAR(64) NULL, 
	external_value VARCHAR(255) NULL, 
	created_by VARCHAR(320) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	CONSTRAINT groups_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT uq_groups_name UNIQUE (tenant_id, name), 
	CONSTRAINT groups_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE TABLE signin_secrets (
	tenant_id VARCHAR(64) NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	ciphertext VARCHAR(max) NOT NULL, 
	version INTEGER NOT NULL, 
	created_by VARCHAR(64) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	rotated_at VARCHAR(40) NULL, 
	CONSTRAINT signin_secrets_pkey PRIMARY KEY (tenant_id, name), 
	CONSTRAINT signin_secrets_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE TABLE policies (
	tenant_id VARCHAR(64) NOT NULL, 
	[key] VARCHAR(64) NOT NULL, 
	value NVARCHAR(max) NOT NULL, 
	updated_by VARCHAR(320) NOT NULL, 
	updated_at VARCHAR(40) NOT NULL, 
	CONSTRAINT policies_pkey PRIMARY KEY (tenant_id, [key]), 
	CONSTRAINT policies_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE TABLE members (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NULL, 
	email VARCHAR(320) NOT NULL, 
	role VARCHAR(16) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	invite_token_hash VARCHAR(64) NULL, 
	invite_expires_at VARCHAR(40) NULL, 
	created_at VARCHAR(40) NOT NULL, 
	updated_at VARCHAR(40) NOT NULL, 
	CONSTRAINT members_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_members_team_email UNIQUE (team_id, email), 
	CONSTRAINT fk_members_team FOREIGN KEY(tenant_id, team_id) REFERENCES teams (tenant_id, id), 
	CONSTRAINT fk_members_user FOREIGN KEY(tenant_id, user_id) REFERENCES users (tenant_id, id), 
	CONSTRAINT members_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_members_team_id ON members (team_id);
GO
CREATE INDEX ix_members_team_role ON members (team_id, role);
GO
CREATE INDEX ix_members_team_status ON members (team_id, status);
GO
CREATE INDEX ix_members_tenant_id ON members (tenant_id);
GO
CREATE UNIQUE INDEX members_invite_token_hash_key ON members (invite_token_hash) WHERE invite_token_hash IS NOT NULL;
GO
CREATE TABLE api_keys (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	name VARCHAR(200) NOT NULL, 
	prefix VARCHAR(64) NOT NULL, 
	secret_hash VARCHAR(64) NOT NULL, 
	scopes NVARCHAR(max) NOT NULL, 
	created_by VARCHAR(64) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	last_used_at VARCHAR(40) NULL, 
	revoked_at VARCHAR(40) NULL, 
	disabled_at VARCHAR(40) NULL, 
	expires_at VARCHAR(40) NULL, 
	target_kind VARCHAR(16) NULL, 
	target_id VARCHAR(64) NULL, 
	target_version INTEGER NULL, 
	revision INTEGER NOT NULL DEFAULT 1, 
	CONSTRAINT api_keys_pkey PRIMARY KEY (id), 
	CONSTRAINT fk_api_keys_team FOREIGN KEY(tenant_id, team_id) REFERENCES teams (tenant_id, id), 
	CONSTRAINT fk_api_keys_creator FOREIGN KEY(tenant_id, created_by) REFERENCES users (tenant_id, id), 
	CONSTRAINT api_keys_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id), 
	CONSTRAINT api_keys_prefix_key UNIQUE (prefix)
);
GO
CREATE INDEX ix_api_keys_team_created_at ON api_keys (team_id, created_at);
GO
CREATE INDEX ix_api_keys_team_expires_at ON api_keys (team_id, expires_at);
GO
CREATE INDEX ix_api_keys_team_id ON api_keys (team_id);
GO
CREATE INDEX ix_api_keys_team_last_used_at ON api_keys (team_id, last_used_at);
GO
CREATE INDEX ix_api_keys_team_name ON api_keys (team_id, name);
GO
CREATE INDEX ix_api_keys_team_target_id ON api_keys (team_id, target_id);
GO
CREATE INDEX ix_api_keys_team_target_kind ON api_keys (team_id, target_kind);
GO
CREATE INDEX ix_api_keys_tenant_id ON api_keys (tenant_id);
GO
CREATE TABLE sessions (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	auth_method VARCHAR(16) NOT NULL, 
	provider_id VARCHAR(64) NULL, 
	refresh_hash VARCHAR(64) NOT NULL, 
	prev_refresh_hash VARCHAR(64) NULL, 
	rotated_at VARCHAR(40) NULL, 
	expires_at VARCHAR(40) NOT NULL, 
	revoked_at VARCHAR(40) NULL, 
	last_seen_at VARCHAR(40) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	kind VARCHAR(8) NOT NULL DEFAULT 'console', 
	client_id VARCHAR(64) NULL, 
	team_id VARCHAR(64) NULL, 
	resource VARCHAR(500) NULL, 
	code_hash VARCHAR(64) NULL, 
	code_challenge VARCHAR(64) NULL, 
	redirect_uri VARCHAR(500) NULL, 
	code_expires_at VARCHAR(40) NULL, 
	code_used_at VARCHAR(40) NULL, 
	CONSTRAINT sessions_pkey PRIMARY KEY (id), 
	CONSTRAINT fk_sessions_user FOREIGN KEY(tenant_id, user_id) REFERENCES users (tenant_id, id), 
	CONSTRAINT sessions_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id), 
	CONSTRAINT sessions_refresh_hash_key UNIQUE (refresh_hash)
);
GO
CREATE INDEX ix_sessions_tenant_id ON sessions (tenant_id);
GO
CREATE INDEX ix_sessions_user_id ON sessions (user_id);
GO
CREATE TABLE audit_entries (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NULL, 
	actor VARCHAR(320) NOT NULL, 
	action VARCHAR(80) NOT NULL, 
	target_kind VARCHAR(40) NOT NULL, 
	target_id VARCHAR(64) NOT NULL, 
	request_id VARCHAR(64) NOT NULL, 
	at VARCHAR(40) NOT NULL, 
	detail NVARCHAR(max) NOT NULL, 
	CONSTRAINT audit_entries_pkey PRIMARY KEY (id), 
	CONSTRAINT fk_audit_entries_team FOREIGN KEY(tenant_id, team_id) REFERENCES teams (tenant_id, id), 
	CONSTRAINT audit_entries_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_audit_entries_at ON audit_entries (tenant_id, at);
GO
CREATE INDEX ix_audit_entries_target ON audit_entries (tenant_id, target_kind, target_id, at);
GO
CREATE INDEX ix_audit_entries_team_id ON audit_entries (team_id);
GO
CREATE INDEX ix_audit_entries_tenant_id ON audit_entries (tenant_id);
GO
CREATE TABLE role_permissions (
	tenant_id VARCHAR(64) NOT NULL, 
	role_id VARCHAR(64) NOT NULL, 
	area VARCHAR(32) NOT NULL, 
	action VARCHAR(16) NOT NULL, 
	scope VARCHAR(8) NOT NULL, 
	CONSTRAINT role_permissions_pkey PRIMARY KEY (tenant_id, role_id, area, action), 
	CONSTRAINT fk_role_permissions_role FOREIGN KEY(tenant_id, role_id) REFERENCES roles (tenant_id, id)
);
GO
CREATE TABLE role_assignments (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	subject_kind VARCHAR(8) NOT NULL, 
	subject_id VARCHAR(64) NOT NULL, 
	role_id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	expires_at VARCHAR(40) NULL, 
	granted_by VARCHAR(320) NOT NULL, 
	reason VARCHAR(500) NOT NULL, 
	source VARCHAR(16) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	CONSTRAINT role_assignments_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_role_assignments UNIQUE (tenant_id, subject_kind, subject_id, role_id, team_id), 
	CONSTRAINT fk_role_assignments_role FOREIGN KEY(tenant_id, role_id) REFERENCES roles (tenant_id, id), 
	CONSTRAINT role_assignments_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_role_assignments_role ON role_assignments (tenant_id, role_id);
GO
CREATE INDEX ix_role_assignments_subject ON role_assignments (tenant_id, subject_id);
GO
CREATE UNIQUE INDEX ux_role_assignments_owner ON role_assignments (tenant_id) WHERE role_id = 'owner';
GO
CREATE TABLE group_members (
	tenant_id VARCHAR(64) NOT NULL, 
	group_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	source VARCHAR(16) NOT NULL, 
	added_by VARCHAR(320) NOT NULL, 
	added_at VARCHAR(40) NOT NULL, 
	CONSTRAINT group_members_pkey PRIMARY KEY (tenant_id, group_id, user_id), 
	CONSTRAINT fk_group_members_group FOREIGN KEY(tenant_id, group_id) REFERENCES groups (tenant_id, id) ON DELETE CASCADE, 
	CONSTRAINT fk_group_members_user FOREIGN KEY(tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE
);
GO
CREATE INDEX ix_group_members_user ON group_members (tenant_id, user_id);
GO
CREATE TABLE signin_providers (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	label VARCHAR(200) NOT NULL, 
	enabled BIT NOT NULL, 
	config NVARCHAR(max) NOT NULL, 
	jit_team_id VARCHAR(64) NULL, 
	jit_role VARCHAR(16) NULL, 
	created_at VARCHAR(40) NOT NULL, 
	updated_at VARCHAR(40) NOT NULL, 
	sp_id VARCHAR(40) NULL, 
	CONSTRAINT signin_providers_pkey PRIMARY KEY (id, tenant_id), 
	CONSTRAINT fk_signin_jit_team FOREIGN KEY(tenant_id, jit_team_id) REFERENCES teams (tenant_id, id), 
	CONSTRAINT signin_providers_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE UNIQUE INDEX ux_signin_providers_sp_id ON signin_providers (sp_id) WHERE sp_id IS NOT NULL;
GO
CREATE TABLE signin_break_glass (
	tenant_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	added_by VARCHAR(64) NOT NULL, 
	added_at VARCHAR(40) NOT NULL, 
	last_used_at VARCHAR(40) NULL, 
	CONSTRAINT signin_break_glass_pkey PRIMARY KEY (tenant_id, user_id), 
	CONSTRAINT fk_signin_break_glass_user FOREIGN KEY(tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE
);
GO
CREATE TABLE password_credentials (
	user_id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	hash VARCHAR(255) NOT NULL, 
	updated_at VARCHAR(40) NOT NULL, 
	CONSTRAINT password_credentials_pkey PRIMARY KEY (user_id), 
	CONSTRAINT fk_password_user FOREIGN KEY(tenant_id, user_id) REFERENCES users (tenant_id, id), 
	CONSTRAINT password_credentials_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_password_credentials_tenant_id ON password_credentials (tenant_id);
GO
CREATE TABLE password_resets (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	token_hash VARCHAR(64) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	expires_at VARCHAR(40) NOT NULL, 
	used_at VARCHAR(40) NULL, 
	CONSTRAINT password_resets_pkey PRIMARY KEY (id), 
	CONSTRAINT fk_password_resets_user FOREIGN KEY(tenant_id, user_id) REFERENCES users (tenant_id, id), 
	CONSTRAINT password_resets_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id), 
	CONSTRAINT password_resets_token_hash_key UNIQUE (token_hash)
);
GO
CREATE INDEX ix_password_resets_tenant_id ON password_resets (tenant_id);
GO
CREATE TABLE signin_lockouts (
	tenant_id VARCHAR(64) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	failures INTEGER NOT NULL, 
	first_failed_at VARCHAR(40) NOT NULL, 
	locked_until VARCHAR(40) NULL, 
	CONSTRAINT signin_lockouts_pkey PRIMARY KEY (tenant_id, user_id), 
	CONSTRAINT fk_signin_lockouts_user FOREIGN KEY(tenant_id, user_id) REFERENCES users (tenant_id, id), 
	CONSTRAINT signin_lockouts_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE TABLE risk_projects (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	name_key VARCHAR(120) NOT NULL, 
	kind VARCHAR(24) NULL, 
	subject_kind VARCHAR(16) NULL, 
	subject_id VARCHAR(64) NULL, 
	business_line VARCHAR(80) NULL, 
	owner_user_id VARCHAR(64) NOT NULL, 
	uses_ai BIT NOT NULL, 
	status VARCHAR(24) NOT NULL, 
	residual VARCHAR(8) NULL, 
	provider VARCHAR(80) NULL, 
	model VARCHAR(120) NULL, 
	version VARCHAR(40) NULL, 
	level_source VARCHAR(16) NULL, 
	level_reason VARCHAR(500) NULL, 
	sign_off_requested_at VARCHAR(40) NULL, 
	approved_at VARCHAR(40) NULL, 
	kb_id VARCHAR(64) NOT NULL, 
	revision INTEGER NOT NULL, 
	created_by VARCHAR(64) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	updated_at VARCHAR(40) NOT NULL, 
	CONSTRAINT risk_projects_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT fk_risk_projects_team FOREIGN KEY(tenant_id, team_id) REFERENCES teams (tenant_id, id) ON DELETE CASCADE, 
	CONSTRAINT uq_risk_projects_name UNIQUE (tenant_id, team_id, name_key), 
	CONSTRAINT uq_risk_projects_kb UNIQUE (tenant_id, kb_id), 
	CONSTRAINT risk_projects_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_risk_projects_kind ON risk_projects (tenant_id, team_id, kind);
GO
CREATE INDEX ix_risk_projects_provider ON risk_projects (tenant_id, team_id, provider);
GO
CREATE INDEX ix_risk_projects_team ON risk_projects (tenant_id, team_id, residual);
GO
CREATE UNIQUE INDEX ux_risk_projects_subject ON risk_projects (tenant_id, team_id, subject_kind, subject_id) WHERE subject_id IS NOT NULL AND subject_kind IS NOT NULL;
GO
CREATE TABLE signin_domains (
	domain VARCHAR(253) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	provider_id VARCHAR(64) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	token VARCHAR(64) NOT NULL, 
	verified_at VARCHAR(40) NULL, 
	CONSTRAINT signin_domains_pkey PRIMARY KEY (domain, tenant_id), 
	CONSTRAINT fk_signin_domains_provider FOREIGN KEY(provider_id, tenant_id) REFERENCES signin_providers (id, tenant_id) ON DELETE CASCADE, 
	CONSTRAINT signin_domains_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_signin_domains_tenant_id ON signin_domains (tenant_id);
GO
CREATE UNIQUE INDEX ux_signin_domains_verified ON signin_domains (domain) WHERE verified_at IS NOT NULL;
GO
CREATE TABLE signin_certificates (
	tenant_id VARCHAR(64) NOT NULL, 
	provider_id VARCHAR(64) NOT NULL, 
	fingerprint VARCHAR(64) NOT NULL, 
	pem VARCHAR(max) NOT NULL, 
	not_before VARCHAR(40) NOT NULL, 
	not_after VARCHAR(40) NOT NULL, 
	source VARCHAR(16) NOT NULL, 
	added_at VARCHAR(40) NOT NULL, 
	added_by VARCHAR(64) NOT NULL, 
	removed_at VARCHAR(40) NULL, 
	warned VARCHAR(16) NULL, 
	CONSTRAINT signin_certificates_pkey PRIMARY KEY (tenant_id, provider_id, fingerprint), 
	CONSTRAINT fk_signin_certificates_provider FOREIGN KEY(provider_id, tenant_id) REFERENCES signin_providers (id, tenant_id) ON DELETE CASCADE
);
GO
CREATE INDEX ix_signin_certificates_not_after ON signin_certificates (not_after);
GO
CREATE TABLE signin_group_rules (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	provider_id VARCHAR(64) NOT NULL, 
	group_value VARCHAR(255) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	role VARCHAR(16) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	created_by VARCHAR(64) NOT NULL, 
	CONSTRAINT signin_group_rules_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_signin_group_rules UNIQUE (provider_id, group_value, team_id), 
	CONSTRAINT fk_signin_group_rules_provider FOREIGN KEY(provider_id, tenant_id) REFERENCES signin_providers (id, tenant_id) ON DELETE CASCADE, 
	CONSTRAINT fk_signin_group_rules_team FOREIGN KEY(tenant_id, team_id) REFERENCES teams (tenant_id, id)
);
GO
CREATE INDEX ix_signin_group_rules_tenant_id ON signin_group_rules (tenant_id);
GO
CREATE TABLE signin_identities (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	provider_id VARCHAR(64) NOT NULL, 
	subject VARCHAR(255) NOT NULL, 
	user_id VARCHAR(64) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	last_used_at VARCHAR(40) NOT NULL, 
	CONSTRAINT signin_identities_pkey PRIMARY KEY (id), 
	CONSTRAINT uq_signin_identities_subject UNIQUE (tenant_id, provider_id, subject), 
	CONSTRAINT uq_signin_identities_person UNIQUE (tenant_id, provider_id, user_id), 
	CONSTRAINT fk_signin_identities_provider FOREIGN KEY(provider_id, tenant_id) REFERENCES signin_providers (id, tenant_id) ON DELETE CASCADE, 
	CONSTRAINT fk_signin_identities_user FOREIGN KEY(tenant_id, user_id) REFERENCES users (tenant_id, id), 
	CONSTRAINT signin_identities_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_signin_identities_tenant_id ON signin_identities (tenant_id);
GO
CREATE TABLE signin_flows (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	provider_id VARCHAR(64) NOT NULL, 
	purpose VARCHAR(16) NOT NULL, 
	state_hash VARCHAR(64) NOT NULL, 
	browser_hash VARCHAR(64) NOT NULL, 
	verifier VARCHAR(128) NULL, 
	nonce VARCHAR(128) NULL, 
	request_id VARCHAR(64) NULL, 
	next_path VARCHAR(500) NULL, 
	session_id VARCHAR(64) NULL, 
	user_id VARCHAR(64) NULL, 
	handoff_hash VARCHAR(64) NULL, 
	created_at VARCHAR(40) NOT NULL, 
	expires_at VARCHAR(40) NOT NULL, 
	answered_at VARCHAR(40) NULL, 
	used_at VARCHAR(40) NULL, 
	test_result NVARCHAR(max) NULL, 
	subject VARCHAR(255) NULL, 
	invite_hash VARCHAR(64) NULL, 
	CONSTRAINT signin_flows_pkey PRIMARY KEY (id), 
	CONSTRAINT fk_signin_flows_provider FOREIGN KEY(provider_id, tenant_id) REFERENCES signin_providers (id, tenant_id) ON DELETE CASCADE, 
	CONSTRAINT signin_flows_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id), 
	CONSTRAINT signin_flows_state_hash_key UNIQUE (state_hash)
);
GO
CREATE INDEX ix_signin_flows_tenant_id ON signin_flows (tenant_id);
GO
CREATE UNIQUE INDEX signin_flows_handoff_hash_key ON signin_flows (handoff_hash) WHERE handoff_hash IS NOT NULL;
GO
CREATE TABLE risk_assessments (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	project_id VARCHAR(64) NOT NULL, 
	answers NVARCHAR(max) NOT NULL, 
	points INTEGER NOT NULL, 
	level VARCHAR(8) NOT NULL, 
	reviews NVARCHAR(max) NOT NULL, 
	created_by VARCHAR(64) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	handed_over_at VARCHAR(40) NULL, 
	CONSTRAINT risk_assessments_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT fk_risk_assessments_project FOREIGN KEY(tenant_id, project_id) REFERENCES risk_projects (tenant_id, id) ON DELETE CASCADE, 
	CONSTRAINT risk_assessments_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_risk_assessments_project ON risk_assessments (tenant_id, project_id, created_at);
GO
CREATE TABLE risk_entries (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	project_id VARCHAR(64) NOT NULL, 
	title VARCHAR(200) NOT NULL, 
	category VARCHAR(80) NOT NULL, 
	likelihood INTEGER NOT NULL, 
	impact INTEGER NOT NULL, 
	residual_likelihood INTEGER NULL, 
	residual_impact INTEGER NULL, 
	inherent_score INTEGER NOT NULL, 
	residual_score INTEGER NULL, 
	owner_user_id VARCHAR(64) NULL, 
	mitigation VARCHAR(2000) NULL, 
	due_on VARCHAR(10) NULL, 
	status VARCHAR(16) NOT NULL, 
	cause VARCHAR(1000) NULL, 
	consequence VARCHAR(1000) NULL, 
	origin VARCHAR(16) NOT NULL, 
	draft_item_id VARCHAR(64) NULL, 
	revision INTEGER NOT NULL, 
	created_by VARCHAR(64) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	updated_at VARCHAR(40) NOT NULL, 
	closed_at VARCHAR(40) NULL, 
	closed_by VARCHAR(64) NULL, 
	CONSTRAINT risk_entries_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT fk_risk_entries_project FOREIGN KEY(tenant_id, project_id) REFERENCES risk_projects (tenant_id, id) ON DELETE CASCADE, 
	CONSTRAINT risk_entries_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
CREATE INDEX ix_risk_entries_category ON risk_entries (tenant_id, team_id, status, category);
GO
CREATE INDEX ix_risk_entries_list_category ON risk_entries (tenant_id, team_id, category);
GO
CREATE INDEX ix_risk_entries_list_due_on ON risk_entries (tenant_id, team_id, due_on);
GO
CREATE INDEX ix_risk_entries_list_origin ON risk_entries (tenant_id, team_id, origin);
GO
CREATE INDEX ix_risk_entries_list_owner_user_id ON risk_entries (tenant_id, team_id, owner_user_id);
GO
CREATE INDEX ix_risk_entries_list_title ON risk_entries (tenant_id, team_id, title);
GO
CREATE INDEX ix_risk_entries_project ON risk_entries (tenant_id, team_id, project_id, status, created_at);
GO
CREATE UNIQUE INDEX ux_risk_entries_draft_item ON risk_entries (tenant_id, team_id, draft_item_id) WHERE draft_item_id IS NOT NULL;
GO
CREATE TABLE signin_grants (
	id VARCHAR(64) NOT NULL, 
	tenant_id VARCHAR(64) NOT NULL, 
	member_id VARCHAR(64) NOT NULL, 
	provider_id VARCHAR(64) NOT NULL, 
	rule_id VARCHAR(64) NULL, 
	why VARCHAR(8) NOT NULL, 
	granted_at VARCHAR(40) NOT NULL, 
	CONSTRAINT signin_grants_pkey PRIMARY KEY (id), 
	CONSTRAINT fk_signin_grants_provider FOREIGN KEY(provider_id, tenant_id) REFERENCES signin_providers (id, tenant_id) ON DELETE CASCADE, 
	CONSTRAINT signin_grants_member_id_fkey FOREIGN KEY(member_id) REFERENCES members (id) ON DELETE CASCADE, 
	CONSTRAINT signin_grants_rule_id_fkey FOREIGN KEY(rule_id) REFERENCES signin_group_rules (id) ON DELETE NO ACTION
);
GO
CREATE INDEX ix_signin_grants_member_id ON signin_grants (member_id);
GO
CREATE INDEX ix_signin_grants_tenant_id ON signin_grants (tenant_id);
GO
CREATE TABLE risk_drafts (
	tenant_id VARCHAR(64) NOT NULL, 
	id VARCHAR(64) NOT NULL, 
	team_id VARCHAR(64) NOT NULL, 
	project_id VARCHAR(64) NOT NULL, 
	assessment_id VARCHAR(64) NOT NULL, 
	items NVARCHAR(max) NOT NULL, 
	created_by VARCHAR(64) NOT NULL, 
	created_at VARCHAR(40) NOT NULL, 
	CONSTRAINT risk_drafts_pkey PRIMARY KEY (tenant_id, id), 
	CONSTRAINT fk_risk_drafts_assessment FOREIGN KEY(tenant_id, assessment_id) REFERENCES risk_assessments (tenant_id, id) ON DELETE CASCADE, 
	CONSTRAINT uq_risk_drafts_assessment UNIQUE (tenant_id, team_id, assessment_id), 
	CONSTRAINT risk_drafts_tenant_id_fkey FOREIGN KEY(tenant_id) REFERENCES tenants (id)
);
GO
IF USER_ID(N'ops_platform_system') IS NULL CREATE USER ops_platform_system WITHOUT LOGIN;
GO
IF SCHEMA_ID(N'ops_security') IS NULL EXEC (N'CREATE SCHEMA ops_security AUTHORIZATION dbo');
GO
CREATE FUNCTION ops_security.platform_tenant_read (@tenant_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS visible WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) OR USER_NAME() = N'ops_platform_system';
GO
CREATE FUNCTION ops_security.platform_tenant_write (@tenant_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS allowed WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) OR USER_NAME() = N'ops_platform_system';
GO
CREATE FUNCTION ops_security.platform_team_read (@tenant_id VARCHAR(64), @team_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS visible WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) AND (CAST(SESSION_CONTEXT(N'scope') AS NVARCHAR(16)) = N'tenant' OR @team_id = CAST(SESSION_CONTEXT(N'team_id') AS VARCHAR(64))) OR USER_NAME() = N'ops_platform_system';
GO
CREATE FUNCTION ops_security.platform_team_write (@tenant_id VARCHAR(64), @team_id VARCHAR(64))
RETURNS TABLE WITH SCHEMABINDING AS RETURN
SELECT 1 AS allowed WHERE @tenant_id = CAST(SESSION_CONTEXT(N'tenant_id') AS VARCHAR(64)) AND (CAST(SESSION_CONTEXT(N'scope') AS NVARCHAR(16)) = N'tenant' OR @team_id = CAST(SESSION_CONTEXT(N'team_id') AS VARCHAR(64))) OR USER_NAME() = N'ops_platform_system';
GO
CREATE SECURITY POLICY ops_security.tenants_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(id) ON dbo.tenants,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(id) ON dbo.tenants AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(id) ON dbo.tenants AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.teams_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.teams,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.teams AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.teams AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.users_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.users,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.users AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.users AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.roles_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.roles,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.roles AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.roles AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.groups_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.groups,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.groups AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.groups AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.signin_secrets_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.signin_secrets,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_secrets AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_secrets AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.policies_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.policies,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.policies AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.policies AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.members_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.members,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.members AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.members AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.api_keys_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.api_keys,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.api_keys AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.api_keys AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.sessions_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.sessions,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.sessions AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.sessions AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.audit_entries_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.audit_entries,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.audit_entries AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.audit_entries AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.role_permissions_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.role_permissions,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.role_permissions AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.role_permissions AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.role_assignments_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.role_assignments,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.role_assignments AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.role_assignments AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.group_members_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.group_members,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.group_members AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.group_members AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.signin_providers_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.signin_providers,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_providers AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_providers AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.signin_break_glass_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.signin_break_glass,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_break_glass AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_break_glass AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.password_credentials_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.password_credentials,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.password_credentials AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.password_credentials AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.password_resets_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.password_resets,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.password_resets AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.password_resets AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.signin_lockouts_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.signin_lockouts,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_lockouts AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_lockouts AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.risk_projects_isolation
    ADD FILTER PREDICATE ops_security.platform_team_read(tenant_id, team_id) ON dbo.risk_projects,
    ADD BLOCK PREDICATE ops_security.platform_team_write(tenant_id, team_id) ON dbo.risk_projects AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_team_write(tenant_id, team_id) ON dbo.risk_projects AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.signin_domains_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.signin_domains,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_domains AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_domains AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.signin_certificates_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.signin_certificates,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_certificates AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_certificates AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.signin_group_rules_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.signin_group_rules,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_group_rules AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_group_rules AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.signin_identities_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.signin_identities,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_identities AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_identities AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.signin_flows_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.signin_flows,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_flows AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_flows AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.risk_assessments_isolation
    ADD FILTER PREDICATE ops_security.platform_team_read(tenant_id, team_id) ON dbo.risk_assessments,
    ADD BLOCK PREDICATE ops_security.platform_team_write(tenant_id, team_id) ON dbo.risk_assessments AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_team_write(tenant_id, team_id) ON dbo.risk_assessments AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.risk_entries_isolation
    ADD FILTER PREDICATE ops_security.platform_team_read(tenant_id, team_id) ON dbo.risk_entries,
    ADD BLOCK PREDICATE ops_security.platform_team_write(tenant_id, team_id) ON dbo.risk_entries AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_team_write(tenant_id, team_id) ON dbo.risk_entries AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.signin_grants_tenant
    ADD FILTER PREDICATE ops_security.platform_tenant_read(tenant_id) ON dbo.signin_grants,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_grants AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_tenant_write(tenant_id) ON dbo.signin_grants AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE SECURITY POLICY ops_security.risk_drafts_isolation
    ADD FILTER PREDICATE ops_security.platform_team_read(tenant_id, team_id) ON dbo.risk_drafts,
    ADD BLOCK PREDICATE ops_security.platform_team_write(tenant_id, team_id) ON dbo.risk_drafts AFTER INSERT,
    ADD BLOCK PREDICATE ops_security.platform_team_write(tenant_id, team_id) ON dbo.risk_drafts AFTER UPDATE
    WITH (STATE = ON, SCHEMABINDING = ON);
GO
CREATE FUNCTION dbo.platform_users_by_email (@email VARCHAR(8000))
RETURNS @found TABLE (tenant_id VARCHAR(400), id VARCHAR(400), email VARCHAR(400), name VARCHAR(400))
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT u.tenant_id, u.id, u.email, u.name FROM dbo.users u WHERE LOWER(u.email) = LOWER(@email) AND u.status = 'active';
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_session (@session_id VARCHAR(8000))
RETURNS @found TABLE (tenant_id VARCHAR(400), user_id VARCHAR(400), id VARCHAR(400))
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT s.tenant_id, s.user_id, s.id FROM dbo.sessions s WHERE s.id = @session_id;
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_key (@prefix VARCHAR(8000), @now VARCHAR(8000))
RETURNS @found TABLE (id VARCHAR(400), tenant_id VARCHAR(400), team_id VARCHAR(400), secret_hash VARCHAR(400), scopes NVARCHAR(max), created_by VARCHAR(400), usable BIT)
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT k.id, k.tenant_id, k.team_id, k.secret_hash, k.scopes, k.created_by, CAST(CASE WHEN k.revoked_at IS NULL AND k.disabled_at IS NULL AND (k.expires_at IS NULL OR k.expires_at > @now) THEN 1 ELSE 0 END AS BIT) FROM dbo.api_keys k WHERE k.prefix = @prefix;
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_team (@team_id VARCHAR(8000))
RETURNS @found TABLE (tenant_id VARCHAR(400), id VARCHAR(400), status VARCHAR(400))
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT t.tenant_id, t.id, t.status FROM dbo.teams t WHERE t.id = @team_id;
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_signin_flow (@state_hash VARCHAR(8000))
RETURNS @found TABLE (id VARCHAR(400), tenant_id VARCHAR(400))
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT f.id, f.tenant_id FROM dbo.signin_flows f WHERE f.state_hash = @state_hash;
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_signin_handoff (@handoff_hash VARCHAR(8000))
RETURNS @found TABLE (id VARCHAR(400), tenant_id VARCHAR(400))
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT f.id, f.tenant_id FROM dbo.signin_flows f WHERE f.handoff_hash = @handoff_hash;
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_signin_domain (@domain VARCHAR(8000))
RETURNS @found TABLE (tenant_id VARCHAR(400), provider_id VARCHAR(400), kind VARCHAR(400), label VARCHAR(400), enabled BIT, password_enabled BIT)
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT d.tenant_id, d.provider_id, p.kind, p.label, p.enabled, CAST(CASE WHEN EXISTS (SELECT 1 FROM dbo.signin_providers q WHERE q.tenant_id = d.tenant_id AND q.kind = 'password' AND q.enabled = 1) THEN 1 ELSE 0 END AS BIT) FROM dbo.signin_domains d JOIN dbo.signin_providers p ON p.id = d.provider_id AND p.tenant_id = d.tenant_id WHERE d.domain = LOWER(@domain) AND d.verified_at IS NOT NULL;
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_signin_sp (@sp_id VARCHAR(8000))
RETURNS @found TABLE (tenant_id VARCHAR(400), provider_id VARCHAR(400), kind VARCHAR(400), enabled BIT, tiles BIT)
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT p.tenant_id, p.id, p.kind, p.enabled, CAST(CASE WHEN COALESCE(JSON_VALUE(p.config, '$.tiles'), 'true') <> 'false' THEN 1 ELSE 0 END AS BIT) FROM dbo.signin_providers p WHERE p.sp_id = @sp_id;
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_signin_watch ()
RETURNS @found TABLE (tenant_id VARCHAR(400), provider_id VARCHAR(400))
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT p.tenant_id, p.id FROM dbo.signin_providers p JOIN dbo.tenants t ON t.id = p.tenant_id WHERE p.kind = 'saml' AND t.status = 'active';
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_password_reset (@token_hash VARCHAR(8000))
RETURNS @found TABLE (id VARCHAR(400), tenant_id VARCHAR(400))
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT r.id, r.tenant_id FROM dbo.password_resets r WHERE r.token_hash = @token_hash;
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_invite (@token_hash VARCHAR(8000))
RETURNS @found TABLE (member_id VARCHAR(400), tenant_id VARCHAR(400), team_id VARCHAR(400), team VARCHAR(400), email VARCHAR(400), role VARCHAR(400), status VARCHAR(400), invited_at VARCHAR(400), expires_at VARCHAR(400), allowed_domains NVARCHAR(max))
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT m.id, m.tenant_id, m.team_id, t.name, m.email, m.role, m.status, m.created_at, m.invite_expires_at, n.allowed_domains FROM dbo.members m JOIN dbo.teams t ON t.id = m.team_id JOIN dbo.tenants n ON n.id = m.tenant_id WHERE m.invite_token_hash = @token_hash;
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_purge_due (@cutoff VARCHAR(8000))
RETURNS @found TABLE (tenant_id VARCHAR(400))
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT t.id FROM dbo.tenants t WHERE t.status = 'closed' AND t.closed_at <= @cutoff;
    RETURN;
END;
GO
CREATE FUNCTION dbo.platform_risk_handover ()
RETURNS @found TABLE (tenant_id VARCHAR(400), team_id VARCHAR(400))
WITH EXECUTE AS 'ops_platform_system'
AS BEGIN
    INSERT INTO @found SELECT DISTINCT a.tenant_id, a.team_id FROM dbo.risk_assessments a JOIN dbo.tenants t ON t.id = a.tenant_id WHERE a.handed_over_at IS NULL AND t.status NOT IN ('closed', 'purging');
    RETURN;
END;
GO
CREATE TABLE alembic_version_platform (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_platform_pkc PRIMARY KEY (version_num)
);
GO
INSERT INTO alembic_version_platform (version_num) VALUES ('20261223_1600_risk_list_index');
GO
