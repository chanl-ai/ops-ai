-- Rows for deploy/database/proof.sh check 2, on the FROM baseline: one table per fill a later step runs, with values
-- that reach each branch of it. proof.sh holds the expected result.
-- FROM is the offline floor (agents head 0115) or a release already past a fill. A column the baseline has is NOT NULL
-- or already filled, so the rows carry the value the fill would write; a column it lacks is left to the upgrade step.
-- agents 0117: counts from summary; a number is truncated, true is 1, anything else (a string, not an object) is 0.
DO $seed$
DECLARE
  has_counts boolean := EXISTS (SELECT 1 FROM information_schema.columns
    WHERE table_schema = current_schema() AND table_name = 'registry_validations' AND column_name = 'passed');
BEGIN
  EXECUTE 'INSERT INTO registry_validations (tenant_id, id, workflow_id, ran_at, target, results, summary'
    || CASE WHEN has_counts THEN ', passed, total, regressions, checks_failing' ELSE '' END || ') VALUES '
    || $v$('t1', 'v1', 'w1', '2026-11-16T00:00:00Z', 'draft', '[]',
         '{"passed": 3, "total": 4.9, "regressions": true, "checksFailing": "2"}'$v$
    || CASE WHEN has_counts THEN ', 3, 4, 1, 0' ELSE '' END || '), '
    || $v$('t2', 'v2', 'w2', '2026-11-16T00:00:00Z', 'draft', '[]', '[1, 2]'$v$
    || CASE WHEN has_counts THEN ', 0, 0, 0, 0' ELSE '' END || ')';
END
$seed$;
-- agents 0118: the first Email received node's mailbox; nodes that are not a list name none.
INSERT INTO engine_definitions
  (tenant_id, workflow_id, version, digest, name, definition, created_at, created_by, team_id, stage,
   description, trigger, startable, takes_files) VALUES
  ('t1', 'w1', 1, 'd1', 'Inbox',
   '{"nodes": [{"type": "ops.trigger.manual"}, {"type": "ops.trigger.email", "parameters": {"mailbox": "help@example.com"}},
     {"type": "ops.trigger.email", "parameters": {"mailbox": "second@example.com"}}]}',
   '2026-11-16T00:00:00Z', 'p1', 'team1', 'live', '', '', false, false),
  ('t2', 'w2', 1, 'd2', 'None', '{"nodes": "x"}', '2026-11-16T00:00:00Z', 'p2', NULL, 'draft', '', '', false, false);
DO $seed$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns
      WHERE table_schema = current_schema() AND table_name = 'engine_definitions' AND column_name = 'mailbox') THEN
    UPDATE engine_definitions SET mailbox = 'help@example.com' WHERE tenant_id = 't1' AND workflow_id = 'w1';
  END IF;
END
$seed$;
-- platform 20261220_1200 and 1300: two tenants whose same role holds Approvals · decide with different scopes, and
-- team policies with different values, so a downgrade that mixes tenants or restores the wrong run shows in check 2c.
-- t1 and t2 are the tenants above; loan_desk is a custom role in both, builder holds the cell in t2 only.
INSERT INTO tenants (id, name, status, allowed_domains, created_at) VALUES
  ('t1', 't1', 'active', '[]', '2026-11-16T00:00:00Z'), ('t2', 't2', 'active', '[]', '2026-11-16T00:00:00Z'),
  ('t3', 't3', 'active', '[]', '2026-11-16T00:00:00Z');
INSERT INTO roles (tenant_id, id, name, builtin, description, created_at) VALUES
  ('t1', 'admin', 'admin', false, '', '2026-11-16T00:00:00Z'),
  ('t1', 'loan_desk', 'loan_desk', false, '', '2026-11-16T00:00:00Z'),
  ('t2', 'admin', 'admin', false, '', '2026-11-16T00:00:00Z'),
  ('t2', 'loan_desk', 'loan_desk', false, '', '2026-11-16T00:00:00Z'),
  ('t2', 'builder', 'builder', false, '', '2026-11-16T00:00:00Z');
INSERT INTO role_permissions (tenant_id, role_id, area, action, scope) VALUES
  ('t1', 'admin', 'approvals', 'decide', 'all'), ('t1', 'loan_desk', 'approvals', 'decide', 'all'),
  ('t2', 'admin', 'approvals', 'decide', 'all'), ('t2', 'loan_desk', 'approvals', 'decide', 'own'),
  ('t2', 'builder', 'approvals', 'decide', 'team');
INSERT INTO policies (tenant_id, key, value, updated_by, updated_at) VALUES
  ('t1', 'requesterMayDecide', '{"lending": true, "claims": {"reviews": true}}', 'dana@lending.test', '2026-11-16T00:00:00Z'),
  ('t1', 'approvalsFloor', '{"requesterMayDecide": false, "appChanges": "reviewer"}', 'dana@lending.test', '2026-11-16T00:00:00Z'),
  ('t2', 'requesterMayDecide', '{"outage": true}', 'dana@lending.test', '2026-11-16T00:00:00Z'),
  -- t3 stores its own workspace default (on), which a downgrade keeps; t1 and t2 store none and come back off.
  ('t3', 'requesterMayDecide', '{"*": true, "outage": true}', 'dana@lending.test', '2026-11-16T00:00:00Z');
-- documents 20261204_0304: a path of exactly the old width goes down whole.
INSERT INTO extraction_corrections (tenant_id, extraction_id, field, original, original_confidence, corrected,
  corrected_by, corrected_at, team) VALUES
  ('t1', 'ext1', repeat('x', 128), 'a', 1.0, 'b', 'dana@lending.test', '2026-11-16T00:00:00Z', 'team1');
