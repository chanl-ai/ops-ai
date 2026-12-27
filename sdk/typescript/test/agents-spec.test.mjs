// Applying a spec file: a second apply of the same file must save nothing, and a save from an older copy must throw
// StaleBase naming the newer version, so a script can tell it apart from any other 409.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { EvalGateFailed, PublishBlocked, StaleBase, OpsAI } from '../dist/index.js';

const ok = (data, status = 200) => new Response(JSON.stringify({ success: true, data }), { status });
const spec = { apiVersion: 'ops.ai/v2', name: 'Payoff quotes', role: 'Quotes payoff amounts.' };

function stack(diff, save) {
  const calls = [];
  const ops = new OpsAI({
    apiKey: 'ok', baseUrl: 'https://ops.test', team: 't',
    fetch: async (url, init = {}) => {
      const u = new URL(url); u.pathname = u.pathname.replace(/^\/api\/agents/, '');
      calls.push(`${init.method ?? 'GET'} ${u.pathname}`);
      if (u.pathname === '/v1/agents') return ok({ data: [{ id: 'ag1', name: spec.name }], pagination: { page: 1, hasNext: false } });
      if (u.pathname === '/v1/agents/ag1/spec' && (init.method ?? 'GET') === 'GET') return ok({ agentId: 'ag1', version: 4, digest: 'd4', spec });
      if (u.pathname.endsWith('/spec/diff')) return ok({ changes: diff });
      if (u.pathname === '/v1/agents/ag1/spec') return save();
      return new Response(JSON.stringify({ unmatched: `${init.method} ${u.pathname}` }), { status: 500 });
    },
  });
  return { ops, calls };
}

test('applying an unchanged file saves nothing', async () => {
  const { ops, calls } = stack([], () => ok({ version: 5 }));
  assert.deepEqual(await ops.agents.apply(spec), { action: 'unchanged', agentId: 'ag1', version: 4 });
  assert.ok(!calls.includes('PUT /v1/agents/ag1/spec'), calls.join(', '));
});

test('a save from an older copy throws StaleBase with the newer version', async () => {
  const refused = () => new Response(JSON.stringify({ success: false, error: { code: 'stale_base', message: 'saved since', details: { version: 6, savedBy: 'Ana' } } }), { status: 409 });
  const { ops } = stack([{ path: '/role' }], refused);
  const err = await ops.agents.apply({ ...spec, role: 'Changed.' }).catch((e) => e);
  assert.ok(err instanceof StaleBase, String(err));
  assert.equal(err.version, 6);
});

test('a publish the eval gate blocks throws EvalGateFailed, and another blocker PublishBlocked, each with its problems', async () => {
  const blocked = (kind) => new OpsAI({
    apiKey: 'ok', baseUrl: 'https://ops.test', team: 't',
    fetch: async (url, init = {}) => (init.method === 'POST'
      ? new Response(JSON.stringify({ success: false, error: { code: 'cannot_publish', message: 'blocked', details: { problems: [{ kind, message: 'why' }] } } }), { status: 422 })
      : ok({ id: 'ag1', version: 2 })),
  });
  const gated = await blocked('eval_failed').agents.publish('ag1').catch((e) => e);
  assert.ok(gated instanceof EvalGateFailed, String(gated));
  assert.deepEqual(gated.problems.map((p) => p.kind), ['eval_failed']);
  const other = await blocked('missing_tool').agents.publish('ag1').catch((e) => e);
  assert.ok(other instanceof PublishBlocked && !(other instanceof EvalGateFailed), String(other));
});

// A draft runs a model turn that takes about a minute: it must outlive the client's 30 s default, and Stop must cancel it.
test('a draft waits past the client default and Stop cancels it', async () => {
  let seen;
  const ops = new OpsAI({
    apiKey: 'ok', baseUrl: 'https://ops.test', team: 't', timeoutMs: 50,
    fetch: (url, init = {}) => {
      seen = init.signal;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => resolve(ok({ spec, sections: [], reply: 'Drafted.', usage: {} })), 120);
        init.signal.addEventListener('abort', () => { clearTimeout(timer); reject(init.signal.reason); });
      });
    },
  });
  assert.equal((await ops.agents.draft('Quote payoffs.')).reply, 'Drafted.');
  const stop = new AbortController();
  const stopped = ops.agents.draft('Quote payoffs.', {}, { signal: stop.signal });
  stop.abort();
  await assert.rejects(stopped, { name: 'AbortError' });
  assert.ok(seen.aborted);
});

test('a brief section saved without a name is headed by its label in the workspace list', async () => {
  let saved;
  const ops = new OpsAI({
    apiKey: 'ok', baseUrl: 'https://ops.test', team: 't',
    fetch: async (url, init = {}) => {
      const path = new URL(url).pathname.replace(/^\/api\/agents/, '');
      if (path === '/v1/agent-instruction-sections') return ok({ sections: [{ id: 'tone', label: 'Voice', kind: 'menu' }] });
      if (path === '/v1/agents/ag1/spec' && (init.method ?? 'GET') === 'GET') return ok({ agentId: 'ag1', version: 4, digest: 'd4', spec });
      if (path === '/v1/agents/ag1/spec') return (saved = JSON.parse(init.body)), ok({ version: 5 });
      return new Response(JSON.stringify({ unmatched: `${init.method} ${path}` }), { status: 500 });
    },
  });
  await ops.agents.update('ag1', { brief: { purpose: 'Quotes payoff amounts.', sections: [{ kind: 'tone', text: 'Calm and plain.' }] } }, { version: 4, digest: 'd4' });
  const sections = (saved?.spec ?? saved)?.brief?.sections ?? [];
  assert.deepEqual(sections.find((s) => s.kind === 'tone'), { kind: 'tone', heading: 'Voice', text: 'Calm and plain.' });
});
