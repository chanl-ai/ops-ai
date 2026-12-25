// The sanity stories' phrases: one or two per area that a person relies on every day. Each phrase says how it is
// made at each layer; a layer it has no way for reports "not available" with the phrase, never a pass.
import { expect } from '@playwright/test';
import { Given, When, Then, by, record } from './fixtures.ts';
import { python, type Persona } from '../abilities/target.ts';
import { rows } from '../abilities/api.ts';

const sdk = (world: any, command: string, args: object = {}) => python(command, { ...world.t, ...args });

// ---- people ------------------------------------------------------------------------------------------------------

When('{word} signs in', async ({ world, api, ui, layerName }, who: Persona) => {
  world.seen.me = await by(layerName, `${who} signs in`, {
    api: async () => { await api.http.signIn(who); const me = await api.http.as(who, 'GET', 'platform', '/v1/me'); return { email: me.user.email, teams: me.teams.map((t: any) => t.id) }; },
    sdk: async () => sdk(world, 'me', { who }),
    ui: async () => {
      const me = ui!.browser.waitForResponse((r) => r.url().includes('/v1/me') && r.request().method() === 'GET', { timeout: 60_000 });
      await ui!.signInAt(who);
      const got = await (await me).json();
      const body = got.data ?? got;
      await ui!.shot(`${who} after signing in`);
      return { email: body.user.email, teams: body.teams.map((t: any) => t.id) };
    },
  });
  await record('after: who the stack says is signed in', world.seen.me);
});

Then('{word} is signed in as himself', async ({ world }, who: Persona) => {
  expect(world.seen.me.email).toBe(world.t.people[who].email);
});

Then('{word} is a member of his team', async ({ world }, who: Persona) => {
  expect(world.seen.me.teams).toContain(world.t.people[who].team);
});

// ---- knowledge ---------------------------------------------------------------------------------------------------

When('{word} opens Knowledge', async ({ world, api, ui, layerName }, who: Persona) => {
  world.seen.bases = await by(layerName, `${who} opens Knowledge`, {
    api: async () => rows(await api.http.as(who, 'GET', 'kb', '/v1/knowledge-bases')).map((b: any) => b.name),
    sdk: async () => sdk(world, 'knowledge_bases', { who }),
    ui: async () => {
      await ui!.signInAt(who);
      const listed = ui!.browser.waitForResponse((r) => /\/v1\/knowledge-bases(\?|$)/.test(r.url()) && r.request().method() === 'GET', { timeout: 60_000 });
      await ui!.shotPage('/knowledge', 'Knowledge');
      const got = await (await listed).json();
      return rows(got).map((b: any) => b.name);
    },
  });
  await record('after: the knowledge bases shown', world.seen.bases);
});

Then('{word} sees at least one knowledge base', async ({ world }, _who: string) => {
  expect(world.seen.bases.length).toBeGreaterThan(0);
});

Given('James has written the page {string} saying {string}', async ({ world, api }, title: string, text: string) => {
  const base = await api.http.as('James', 'POST', 'kb', '/v1/knowledge-bases',
    { name: `${world.t.prefix} sanity`, owner: world.t.people.James.email });
  world.cleanups.push(() => api.http.as('James', 'DELETE', 'kb', `/v1/knowledge-bases/${base.id}`));
  await api.http.as('James', 'POST', 'kb', `/v1/knowledge-bases/${base.id}/pages`, { title, text });
  world.seen.kbId = base.id;
});

When('{word} searches the knowledge for {string}', async ({ world, api, layerName }, who: Persona, question: string) => {
  world.seen.passages = await by(layerName, `${who} searches the knowledge`, {
    api: async () => (await api.http.as(who, 'POST', 'kb', '/v1/knowledge-bases/search', { kbIds: [world.seen.kbId], question })),
  });
  await record('after: the passages found', world.seen.passages);
});

Then('the first passage {word} gets is from {string}', async ({ world }, _who: string, title: string) => {
  const first = (world.seen.passages.passages ?? world.seen.passages)[0];
  expect(JSON.stringify(first)).toContain(title);
});

// ---- apps --------------------------------------------------------------------------------------------------------

When('{word} opens Connected apps', async ({ world, api, ui, layerName }, who: Persona) => {
  world.seen.apps = await by(layerName, `${who} opens Apps`, {
    api: async () => rows(await api.http.as(who, 'GET', 'tools', '/v1/apps')).map((c: any) => ({ name: c.name, state: c.appState })),
    sdk: async () => sdk(world, 'apps', { who }),
    ui: async () => {
      await ui!.signInAt(who);
      const listed = ui!.browser.waitForResponse((r) => r.url().includes('/v1/apps') && r.request().method() === 'GET' && r.status() === 200, { timeout: 60_000 });
      await ui!.shotPage('/data/connectors', 'Connected apps');
      const got = await (await listed).json();
      return rows(got).map((c: any) => ({ name: c.name, state: c.appState }));
    },
  });
  await record('after: the apps shown', world.seen.apps);
});

Then('{word} sees at least one app', async ({ world }, _who: string) => {
  expect(world.seen.apps.length).toBeGreaterThan(0);
});

Then('each app says whether it is connected', async ({ world }) => {
  expect(world.seen.apps.filter((a: any) => !a.state)).toEqual([]);
});

// ---- files -------------------------------------------------------------------------------------------------------

When('{word} uploads a text file named {string}', async ({ world, api, layerName }, who: Persona, name: string) => {
  const named = `${world.t.prefix} ${name}`;
  const text = 'Visited the site on Tuesday; the meter reads 4512.';
  const listed = async () => by(layerName, `the team's files list "${name}"`, {
    api: async () => rows(await api.http.as(who, 'GET', 'files', '/v1/files')).filter((f: any) => f.name === named),
    sdk: async () => sdk(world, 'files_named', { who, name: named }),
  });
  const before = await listed();
  await record('before: files with that name', before);
  const fileId = await by(layerName, `${who} uploads a text file`, {
    api: async () => api.upload(who, named, Buffer.from(text), 'text/plain'),
    sdk: async () => (sdk(world, 'upload_text', { who, name: named, text })).id,
  });
  world.fileIds.push(fileId);
  world.seen.files = await listed();
  world.seen.before = before;
  await record('after: files with that name', world.seen.files);
});

Then("the team's files list {string}", async ({ world }, _name: string) => {
  expect(world.seen.before).toHaveLength(0);
  expect(world.seen.files).toHaveLength(1);
});

Then('{string} is marked clean', async ({ world }, _name: string) => {
  expect(world.seen.files[0].scan?.status).toBe('clean');
});

// ---- workflows and tasks -----------------------------------------------------------------------------------------

function definition(id: string, withTask: boolean) {
  const start = { id: 'start', type: 'ops.trigger.request', typeVersion: 1, name: 'Start', parameters: { inputSchema: { type: 'object', properties: {} } } };
  const end = (nid: string, outcome: string) => ({ id: nid, type: 'ops.flow.end', typeVersion: 1, name: outcome, parameters: { outcome } });
  if (!withTask) return { schemaVersion: 2, id, name: `${id} ends at once`, nodes: [start, end('done', 'done')], connections: [{ from: { node: 'start', port: 'payload' }, to: { node: 'done', port: 'in' } }] };
  const ask = { id: 'ask', type: 'ops.flow.humanReview', typeVersion: 1, name: 'Ask an approver', parameters: { title: 'Approve this sanity run?', summary: { note: 'A sanity story; nothing else happens.' } } };
  return {
    schemaVersion: 2, id, name: `${id} asks an approver`, nodes: [start, ask, end('approved', 'approved'), end('rejected', 'rejected')],
    connections: [
      { from: { node: 'start', port: 'payload' }, to: { node: 'ask', port: 'in' } },
      { from: { node: 'ask', port: 'approve' }, to: { node: 'approved', port: 'in' } },
      { from: { node: 'ask', port: 'reject' }, to: { node: 'rejected', port: 'in' } },
    ],
  };
}

async function publish(world: any, api: any, layerName: any, withTask: boolean) {
  const def = definition(`${world.t.prefix}_${withTask ? 'ask' : 'end'}`, withTask);
  world.workflowIds.push(def.id);
  const made = await by(layerName === 'ui' ? 'api' : layerName, 'James has published a workflow', {
    api: async () => {
      await api.http.as('James', 'POST', 'agents', '/v1/workflows/definitions', { definition: def });
      await api.http.as('James', 'POST', 'agents', `/v1/workflows/definitions/${def.id}/publish-requests`, { note: '' });
      return { stage: (await api.http.as('James', 'GET', 'agents', `/v1/workflows/definitions/${def.id}`)).stage };
    },
    sdk: async () => sdk(world, 'publish_definition', { who: 'James', definition: def }),
  });
  await record('published', made);
  expect(made.stage).toBe('live');
  world.workflowId = def.id;
}

async function start(world: any, api: any, layerName: any, setup: boolean) {
  const run = await by(setup && layerName === 'ui' ? 'api' : layerName, 'James starts a run', {
    api: async () => {
      const s = await api.http.as('James', 'POST', 'agents', '/v1/runs', { workflowId: world.workflowId, input: {} });
      return api.until(s.runId, (r: any) => !['queued', 'running'].includes(r.status));
    },
    sdk: async () => sdk(world, 'start_run', { who: 'James', workflowId: world.workflowId }),
  });
  world.runIds.push(run.id ?? run.runId);
  world.seen.run = run;
  await record('the run', { id: run.id ?? run.runId, status: run.status, outcome: run.outcome });
}

Given('James has published a workflow that ends as soon as it starts', async ({ world, api, layerName }) => publish(world, api, layerName, false));
Given('James has published a workflow that asks an approver before it ends', async ({ world, api, layerName }) => publish(world, api, layerName, true));
When('James starts a run of it', async ({ world, api, layerName }) => start(world, api, layerName, false));
Given('James has started a run of it', async ({ world, api, layerName }) => {
  await start(world, api, layerName, true);
  expect(world.seen.run.status, 'the run waits on the task').toBe('waiting');
});

When('{word} approves the task', async ({ world, api, ui, layerName }, who: Persona) => {
  const runId = world.runIds[0];
  const before = await api.http.as(who, 'GET', 'agents', `/v1/tasks/${encodeURIComponent(world.seen.run.taskId ?? runId)}`);
  world.seen.taskId = before.id;
  await record('before: the task', { status: before.status, decision: before.decision ?? null });
  world.seen.run = await by(layerName, `${who} approves the task`, {
    api: async () => {
      await api.http.as(who, 'POST', 'agents', `/reviews/${encodeURIComponent(before.id)}/decision`, { decision: 'approve' });
      return api.until(runId, (r: any) => !['waiting', 'running', 'queued'].includes(r.status));
    },
    sdk: async () => sdk(world, 'decide', { who, taskId: before.id, decision: 'approve', runId }),
    ui: async () => {
      await ui!.signInAt(who);
      await ui!.shotPage(`/reviews?review=${encodeURIComponent(before.id)}`, 'the task as Maya opens it');
      await ui!.browser.getByTestId('option-approve').click();
      await ui!.browser.getByTestId('decide').click();
      await ui!.browser.waitForResponse((r) => r.url().endsWith('/decision'), { timeout: 60_000 });
      await ui!.shot('after Approve');
      return api.until(runId, (r: any) => !['waiting', 'running', 'queued'].includes(r.status));
    },
  });
  world.seen.task = await api.http.as(who, 'GET', 'agents', `/v1/tasks/${encodeURIComponent(before.id)}`);
  await record('after: the run and the task', { run: { status: world.seen.run.status, outcome: world.seen.run.outcome }, task: { status: world.seen.task.status, approvals: world.seen.task.approvals } });
});

Then('the run succeeds', async ({ world }) => {
  expect(world.seen.run.status, JSON.stringify(world.seen.run.error ?? '')).toBe('succeeded');
});

Then('the run succeeds with the outcome {string}', async ({ world }, outcome: string) => {
  expect(world.seen.run.status).toBe('succeeded');
  expect(world.seen.run.outcome).toBe(outcome);
});

Then('the task shows it was decided by {word}', async ({ world }, who: Persona) => {
  expect(JSON.stringify(world.seen.task)).toContain(world.t.people[who].email);
});

// ---- chat --------------------------------------------------------------------------------------------------------

When('{word} asks the assistant {string}', async ({ layerName }, who: Persona, _q: string) => {
  await by(layerName, `${who} asks the assistant`, {});
});

// The When stores the reply once a layer has an adapter for it; until then the story stops there as not available.
Then('{word} gets a reply that is not empty', async ({ world }, _who: string) => {
  expect(String(world.seen.reply ?? '').trim()).not.toBe('');
});
