// Setting an agent up end to end, by failure mode against a fake fetch: an import that brings in more or fewer
// operations than were ticked; a security decision sent for a version that waits on none; a grant that drops the tools
// the agent already holds; and a held write approved without the step-up it asks for.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { BadRequest, OpsAI } from '../dist/index.js';

const SPEC = { operations: [{ name: 'get_account' }, { name: 'get_statement' }, { name: 'place_hold' }] };

function client(answer, seen = []) {
  return new OpsAI({
    apiKey: 'ok_test', baseUrl: 'https://ops.test', team: 'team_a',
    fetch: async (url, init = {}) => {
      const u = new URL(url);
      const body = init.body ? JSON.parse(init.body) : undefined;
      seen.push({ path: u.pathname, method: init.method ?? 'GET', body });
      const [status, data] = answer({ path: u.pathname, body });
      return new Response(JSON.stringify(status >= 400 ? { success: false, error: data } : { success: true, data }), { status });
    },
  });
}

test('a module is made empty and named for the import', async () => {
  const seen = [];
  const ops = client(() => [200, { id: 'mod_1' }], seen);
  await ops.tools.createModule('core_banking', 'Core banking');
  assert.ok(seen.at(-1).path.endsWith('/v1/tool-modules/blank'));
  assert.deepEqual(seen.at(-1).body, { name: 'core_banking', displayName: 'Core banking', type: 'openapi' });
});

test('import brings in exactly the ticked operations and refuses a name the document lacks', async () => {
  const seen = [];
  // Discovery stores the document's operations and answers an id and a total; the names are read from it.
  const answer = ({ path }) => {
    if (path.endsWith('/discover')) return [200, { id: 'dsc_1', operationTotal: SPEC.operations.length }];
    if (path.endsWith('/discoveries/dsc_1/names')) return [200, { data: SPEC.operations.map((o) => ({ name: o.name, access: 'read' })) }];
    return [200, { id: 'mod_1' }];
  };
  const ops = client(answer, seen);
  await ops.tools.importOpenapi('mod_1', 'https://api.bank.test/openapi.json', ['get_account', 'place_hold']);
  const sent = seen.at(-1).body;
  assert.deepEqual(sent.operations.map((o) => o.name), ['get_account', 'place_hold']);
  assert.deepEqual(sent.source, { kind: 'openapi', specUrl: 'https://api.bank.test/openapi.json' });
  await assert.rejects(ops.tools.importOpenapi('mod_1', 'https://api.bank.test/openapi.json', ['place_holds']), /place_holds/);
});

test('a review decision goes to the review the version waits on', async () => {
  const seen = [];
  const waiting = { id: 'mod_1', versions: [{ status: 'published' }, { status: 'in_review', reviewId: 'rev_9' }] };
  const ops = client(() => [200, { status: 'approved' }], seen);
  await ops.tools.decideReview(ops.tools.reviewOf(waiting), 'approved', { reason: 'reads only' });
  assert.ok(seen.at(-1).path.endsWith('/v1/publish-requests/rev_9/decision'));
  assert.deepEqual(seen.at(-1).body, { decision: 'approved', reason: 'reads only' });
  assert.throws(() => ops.tools.reviewOf({ versions: [{ status: 'published' }] }), /request one first/);
});

test('granting tools keeps the ones the agent already holds', async () => {
  const seen = [];
  const ops = client(({ path }) => (path.endsWith('/spec')
    ? [200, { version: 3, digest: 'd3', spec: { name: 'Desk', toolIds: ['op:a', 'op:b'] } }]
    : [200, { id: 'agt_1', version: 3, digest: 'd3', toolIds: ['op:a', 'op:b'] }]), seen);
  await ops.agents.grantTools('agt_1', ['op:b', 'op:c']);
  // Tools live in the spec, so the grant is a spec save naming the copy it was added to; the service refuses it when
  // that copy has moved on, and a PATCH carrying toolIds answers use_spec.
  const saved = seen.at(-1);
  assert.equal(saved.method, 'PUT');
  assert.deepEqual(saved.body, { spec: { name: 'Desk', toolIds: ['op:a', 'op:b', 'op:c'] }, baseVersion: 3, baseDigest: 'd3' });
});

test('a held write asks for the step-up and is retried once with its token', async () => {
  const seen = [];
  const ops = client(({ path, body }) => {
    if (path.endsWith('/step-up')) return [200, { token: 'su_1' }];
    if (body?.stepUpToken) return [200, { decided: 'approve' }];
    return [400, { code: 'step_up_required', message: 'confirm it is you' }];
  }, seen);
  assert.deepEqual(await ops.tasks.approve('thr_1', { password: 'pw' }), { decided: 'approve' });
  assert.equal(seen.at(-1).body.stepUpToken, 'su_1');
  assert.ok(seen.every((r) => !r.body || !('approvalId' in r.body)));
  await assert.rejects(ops.tasks.approve('thr_1'), BadRequest);
  // An approval named is named on both calls, the one before the password step and the one after.
  seen.length = 0;
  await ops.tasks.approve('thr_1', { password: 'pw', approvalId: 'step1' });
  assert.deepEqual(seen.filter((r) => r.path.endsWith('/decision')).map((r) => r.body.approvalId), ['step1', 'step1']);
});
