// What the ui scripts of the workflow editor share: the small workflow they edit, and the editor's page as a person and
// a test see it: opening it, its steps as drawn, the saves it sends, and the stored copy read and put back through the
// API. Every address comes from the caller, so a script runs the same on its own stack and on a deployed app.
import { check } from '@ops-ai/usecase-runner/harness';

export const node = (id, type, name, x, parameters) => ({ id, type, typeVersion: 1, name, ...(parameters ? { parameters } : {}), position: { x, y: 0 } });

/** A live-able workflow of three steps in a row: Limit asked, Note the new limit, Done. */
export const limitWorkflow = (id, name) => ({
  schemaVersion: 2,
  id,
  name,
  nodes: [node('start', 'ops.trigger.request', 'Limit asked', 0), node('note', 'ops.data.set', 'Note the new limit', 300, { values: { limit: '$.input.limit' } }), node('done', 'ops.flow.end', 'Done', 600, { outcome: 'done' })],
  connections: [
    { from: { node: 'start', port: 'payload' }, to: { node: 'note', port: 'in' } },
    { from: { node: 'note', port: 'out' }, to: { node: 'done', port: 'in' } },
  ],
});

/** Runs one step; a step that throws is a failed check, and the steps after it still run. */
export async function step(name, body) {
  try {
    return await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
    return undefined;
  }
}

/** Waits on what the app exposes, never on a guess at how long a save takes: the poll ends the moment `ok` holds. */
export async function until(ok, what = 'the condition', ms = 30_000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (await ok()) return;
    await new Promise((r) => setTimeout(r, 50));
  }
  throw new Error(`timed out waiting for ${what}`);
}

export const posOf = (d, id) => JSON.stringify(d.nodes.find((n) => n.id === id)?.position);

/** The request that stores the working copy. */
export const isSave = (r) => r.url().includes('/working-copy') && r.method() === 'PUT';

/** The editor of workflow `id` on `page`: `agents` is the agents service's address and `headers` the builder's. */
export function editorOn(page, { consoleUrl, agents, headers, id }) {
  const path = `${agents}/v1/workflows/definitions/${id}`;
  const saves = [];
  // Saves the page has sent and not yet had an answer to: "settled" below means none in flight and the header says Saved.
  let inFlight = 0;
  page.on('request', (r) => isSave(r) && (saves.push(r.url()), (inFlight += 1)));
  page.on('requestfinished', (r) => isSave(r) && (inFlight -= 1));
  page.on('requestfailed', (r) => isSave(r) && (inFlight -= 1));
  const state = () => page.getByTestId('save-state');
  const view = async (as = headers) => (await (await fetch(path, { headers: as })).json()).data;
  const stepCard = (text) => page.locator('[data-testid="definition-node"]', { hasText: text });
  return {
    saves,
    state,
    view,
    stepCard,
    open: async () => {
      await page.goto(`${consoleUrl}/build/workflows/definitions/${id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
    },
    // The header says Saved and no save is on its way: what is stored is what is on screen.
    settled: () => until(async () => inFlight === 0 && (await state().getAttribute('data-state')) === 'saved', 'the header to say Saved with no save in flight'),
    // What the page draws for each step: the stored copy as a person sees it after the page is opened again.
    onScreen: () =>
      page.locator('[data-testid="definition-node"]').evaluateAll((els) =>
        els.map((e) => {
          const b = e.getBoundingClientRect();
          return { name: (e.textContent ?? '').trim(), x: b.x, y: b.y };
        }),
      ),
    // Moving a step leaves no field to blur, so only leaving the page or hiding the tab can make the save come early.
    dragStep: async (text, dy) => {
      const box = await stepCard(text).boundingBox();
      await page.mouse.move(box.x + 40, box.y + 12);
      await page.mouse.down();
      await page.mouse.move(box.x + 40, box.y + 12 + dy, { steps: 8 });
      await page.mouse.up();
    },
    nameField: () => page.locator('#definition-node-name'),
    stored: async () => {
      const v = await view();
      return JSON.parse(JSON.stringify(v.workingCopy?.definition ?? v.definition));
    },
    restore: async (definition) => {
      const read = await view();
      const r = await fetch(`${path}/working-copy`, { method: 'PUT', headers, body: JSON.stringify({ definition, baseVersion: read.saveBase.version, baseDigest: read.saveBase.digest }) });
      if (!r.ok) throw new Error(`the stored copy could not be put back: ${r.status} ${await r.text()}`);
    },
  };
}

/**
 * A live workflow whose Check payee step runs a live agent, for the steps that pause that agent. `names` are the agent's
 * name, the workflow's id and its name; `approve` takes each publish request's answer and returns once it is live, or
 * throws. `saveCopy(values)` stores a working copy with `values` as the parameters of its Note the new limit step.
 */
export async function agentInWorkflow({ agents, headers, names, approve }) {
  const post = async (path, body) => {
    const r = await fetch(`${agents}${path}`, { method: 'POST', headers, body: JSON.stringify(body) });
    const answer = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(`POST ${path} answered ${r.status} ${JSON.stringify(answer.error ?? answer).slice(0, 300)}`);
    return answer.data;
  };
  const agent = await post('/v1/agents', { name: names.agent, role: 'Checks new payees' });
  await approve(await post(`/v1/agents/${agent.id}/publish-requests`, { version: agent.version, note: 'first' }));
  const flow = {
    schemaVersion: 2,
    id: names.flowId,
    name: names.flow,
    nodes: [
      node('start', 'ops.trigger.request', 'Payee added', 0),
      node('payee', 'ops.ai.agent', 'Check payee', 300, { agent: agent.id, prompt: 'Check the new payee.' }),
      node('note', 'ops.data.set', 'Note the new limit', 600, { values: { limit: '$.input.limit' } }),
      node('done', 'ops.flow.end', 'Done', 900, { outcome: 'done' }),
      node('failed', 'ops.flow.end', 'Failed', 900, { outcome: 'error' }),
    ],
    connections: [
      { from: { node: 'start', port: 'payload' }, to: { node: 'payee', port: 'in' } },
      { from: { node: 'payee', port: 'ok' }, to: { node: 'note', port: 'in' } },
      { from: { node: 'payee', port: 'error' }, to: { node: 'failed', port: 'in' } },
      { from: { node: 'note', port: 'out' }, to: { node: 'done', port: 'in' } },
    ],
  };
  const flowPath = `/v1/workflows/definitions/${flow.id}`;
  await post('/v1/workflows/definitions', { definition: flow });
  await approve(await post(`${flowPath}/publish-requests`, { note: 'first' }));
  const saveCopy = async (values) => {
    const read = (await (await fetch(`${agents}${flowPath}`, { headers })).json()).data;
    const d = JSON.parse(JSON.stringify(read.workingCopy?.definition ?? flow));
    d.nodes.find((n) => n.id === 'note').parameters = { values };
    return (await fetch(`${agents}${flowPath}/working-copy`, { method: 'PUT', headers, body: JSON.stringify({ definition: d, baseVersion: read.saveBase.version, baseDigest: read.saveBase.digest }) })).status;
  };
  return { agent, flowPath, saveCopy };
}

/** Whether the acting team of `T` (uiTarget) has AI steps on. */
async function aiStepsOn(T) {
  const read = await fetch(`${T.platform}/v1/policies/aiSteps`, { headers: await T.headers() });
  if (!read.ok) throw new Error(`reading whether AI steps are on answered ${read.status}`);
  const value = (await read.json()).data?.value;
  return value && typeof value === 'object' ? Boolean(value[T.team]) : Boolean(value);
}

async function setAiSteps(T, on) {
  const put = await fetch(`${T.platform}/v1/policies/aiSteps`, { method: 'PUT', headers: await T.headers(), body: JSON.stringify({ value: on }) });
  if (put.status === 403) throw new Error(`this script needs AI steps ${on ? 'on' : 'off'} for the team, and the person it signs in as may not change that`);
  if (!put.ok) throw new Error(`turning AI steps ${on ? 'on' : 'off'} for the team answered ${put.status}`);
}

/**
 * Runs `body` with AI steps on for the acting team of `T`, as its builder may turn them on, and leaves them as the team
 * had them. What the team has at the end is read, so a change whose answer was lost is put back too. The change refuses
 * the tokens issued before it, so sign people in inside `body`.
 */
export async function withAiSteps(T, body) {
  if (await aiStepsOn(T)) return body();
  try {
    await setAiSteps(T, true);
    return await body();
  } finally {
    if (await aiStepsOn(T)) await setAiSteps(T, false);
  }
}
