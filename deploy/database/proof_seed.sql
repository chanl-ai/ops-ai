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
