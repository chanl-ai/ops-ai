// Background jobs in the client, by failure mode: a filter that never reaches the joined list, a caller who cannot
// tell an incomplete list, and a verb sent to the wrong route.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { OpsAI } from '../dist/index.js';

const run = {
  id: 'agents:run_1', kind: 'workflow_run', state: 'failed', subject: { kind: 'workflow', id: 'wf_refund', name: 'Refund' },
  teamId: 'team_a', teamName: 'Claims', canRetry: true, canCancel: false,
};
const page = {
  data: [run],
  pagination: { page: 2, pageSize: 10, total: 11, hasNext: false },
  counts: { byState: { failed: 11 }, byKind: { workflow_run: 11 } },
  unreachable: ['documents'],
  sources: ['agents', 'kb'],
};
const totals = { running: 2, failed: 1, stuck: 0, unreachable: [] };

test('jobs send their filters to the joined list, keep what could not be reached, and each verb reaches its route', async () => {
  const seen = [];
  const ops = new OpsAI({
    apiKey: 'ok', baseUrl: 'https://ops.test', team: 'team_a',
    fetch: async (url, init) => {
      const u = new URL(url);
      seen.push({ method: init?.method ?? 'GET', path: decodeURIComponent(u.pathname).replace('/api/platform', ''), query: u.searchParams });
      const data = u.pathname.endsWith('/v1/jobs') ? page : u.pathname.endsWith('/counts') ? totals : run;
      return new Response(JSON.stringify({ success: true, data }));
    },
  });
  const found = await ops.jobs.list({
    state: ['failed', 'stuck'], kind: ['workflow_run'], team: 'all', since: '2026-12-01T00:00:00Z', search: 'refund', page: 2, pageSize: 10,
  });
  const asked = seen[0].query;
  assert.deepEqual(asked.getAll('state'), ['failed', 'stuck']);
  assert.deepEqual(asked.getAll('kind'), ['workflow_run']);
  assert.deepEqual(
    ['team', 'since', 'search', 'page', 'pageSize'].map((k) => asked.get(k)),
    ['all', '2026-12-01T00:00:00Z', 'refund', '2', '10'],
  );
  assert.deepEqual(found.data.map((j) => [j.id, j.state, j.subject.name]), [['agents:run_1', 'failed', 'Refund']]);
  assert.deepEqual(found.unreachable, ['documents']);

  assert.equal((await ops.jobs.get('agents:run_1')).id, 'agents:run_1');
  assert.equal((await ops.jobs.retry('agents:run_1')).id, 'agents:run_1');
  assert.equal((await ops.jobs.cancel('agents:run_1')).id, 'agents:run_1');
  assert.deepEqual(await ops.jobs.counts(), totals);
  assert.deepEqual(seen.map((s) => `${s.method} ${s.path}`), [
    'GET /v1/jobs',
    'GET /v1/jobs/agents:run_1',
    'POST /v1/jobs/agents:run_1/retry',
    'POST /v1/jobs/agents:run_1/cancel',
    'GET /v1/jobs/counts',
  ]);
});
