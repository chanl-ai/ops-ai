// Proves the agent walk's detectors fail when they should. The Gone detector needs an agent that holds a tool its team no
// longer offers, so the script makes one: a tool module with one read, approved and published, granted to a new agent,
// and then deleted. Seeded agents are no use for this, since a seed that gives them working tools leaves nothing to find.
// The agent, the module and the egress host are removed at the end, also when a detector missed.
// The Stop and refused-reply detectors then run on that agent's test chat. Exits 0 only when every detector fired.
//
// On a running console (STG_ORIGIN, STG_EMAIL, STG_PASSWORD) the script also signs in two more people, because a module
// needs a second person to approve it and a Security admin to allow its host: RED_APPROVER_EMAIL and
// RED_APPROVER_PASSWORD, RED_SECURITY_EMAIL and RED_SECURITY_PASSWORD. RED_QUESTION (when set) must come back refused.
// Without STG_ORIGIN the script starts the demo stack and uses its people.
import { AGENTS_PORT, PLATFORM_PORT, TOOLS_PORT, consoleSignIn, requireStagingOrigin, withUiStack } from '@ops-ai/usecase-runner/harness';

import { saveAgent } from '../../lib/agent_save.mjs';
import { ask, goneTools, launch, openTab, replyProblems } from '../../lib/agent_walk.mjs';

const TAG = Math.random().toString(36).slice(2, 7);
const HOST = `gone-${TAG}.bank.example`;
const TOOL = `get_retired_${TAG}`;
const NAME = `Gone tool check ${TAG}`;
const DEMO = { builder: ['j.richardson@harborpine.example', 'northfield-demo'], approver: ['n.petrov@harborpine.example', 'northfield-demo'], security: ['s.adeyemi@harborpine.example', 'northfield-demo'] };

const need = (name) => {
  const v = process.env[name];
  if (!v) throw new Error(`${name} is not set: a deployed console needs the builder, an approver and a Security admin (see the top of this file)`);
  return v;
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Each service's address: the console's own /api/<service> on a deployed console, the run's ports on the demo stack. */
function addresses(origin, deployed) {
  const at = (service, port) => (deployed ? `${origin}/api/${service}` : `http://127.0.0.1:${port}`);
  return { platform: at('platform', PLATFORM_PORT), agents: at('agents', AGENTS_PORT), tools: at('tools', TOOLS_PORT) };
}

/** Request headers for one signed-in person; `team` is theirs unless the person works in another team's pages. */
async function signIn(platform, [email, password], team) {
  const res = await fetch(`${platform}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password }) });
  if (!res.ok) throw new Error(`sign-in for ${email} answered ${res.status}`);
  const { token, principal } = (await res.json()).data;
  const teamId = team ?? principal?.teamId ?? principal?.teamIds?.[0];
  return { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', ...(teamId ? { 'X-Team-Id': teamId } : {}) };
}

async function call(method, url, headers, body) {
  const res = await fetch(url, { method, headers, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
  const text = await res.text();
  if (!res.ok) throw new Error(`${method} ${new URL(url).pathname} answered ${res.status}: ${text.slice(0, 200)}`);
  try {
    return JSON.parse(text).data;
  } catch {
    return undefined;
  }
}

/**
 * Makes an agent that holds a tool its team no longer offers: the module is published, granted, then deleted, and the
 * agent's own read is polled until it names the tool as stale (agents-service keeps a team's tool list for 30 seconds).
 * `made` is filled as each part exists, so the cleanup removes what was made even when a later step fails.
 */
async function makeGoneAgent(svc, who, made) {
  await call('POST', `${svc.tools}/v1/egress/hosts`, who.security, { value: HOST, note: 'agent walk red proof' });
  made.host = HOST;
  const module = await call('POST', `${svc.tools}/v1/tool-modules/blank`, who.builder, { displayName: `Retired reads ${TAG}`, name: `retired-reads-${TAG}`, type: 'http' });
  made.module = module.id;
  const base = `${svc.tools}/v1/tool-modules/${module.id}`;
  await call('POST', `${base}/operations`, who.builder, { name: TOOL, description: 'Reads one record', access: 'read', method: 'GET', url: `https://${HOST}/v1/records` });
  await call('POST', `${base}/reviews`, who.builder, { note: 'agent walk red proof' });
  const waiting = (await call('GET', base, who.builder)).versions.find((v) => v.status === 'in_review');
  if (!waiting?.reviewId) throw new Error(`module ${module.id} has no version waiting for review`);
  await call('POST', `${svc.agents}/v1/publish-requests/${waiting.reviewId}/decision`, who.approver, { decision: 'approved' });

  let offered = false;
  for (let i = 0; i < 45 && !offered; i++) {
    offered = ((await call('GET', `${svc.agents}/v1/tools/options?search=${TOOL}`, who.builder))?.data ?? []).some((o) => o.id === TOOL);
    if (!offered) await sleep(2_000);
  }
  if (!offered) throw new Error(`${TOOL} never reached the agents service's tool list`);

  const agent = await call('POST', `${svc.agents}/v1/agents`, who.builder, { name: NAME, role: 'Reads records for a retail bank.' });
  made.agent = agent.id;
  const granted = await saveAgent(svc.agents, who.builder, agent.id, { toolIds: [TOOL] });
  if (!granted.ok) throw new Error(`granting ${TOOL} answered ${granted.status}: ${(await granted.text()).slice(0, 200)}`);

  await call('DELETE', base, who.builder);
  made.moduleDeleted = true;
  for (let i = 0; i < 24; i++) {
    const read = await call('GET', `${svc.agents}/v1/agents/${agent.id}`, who.builder);
    if (read.staleToolIds?.includes(TOOL)) return agent.id;
    await sleep(5_000);
  }
  throw new Error(`${TOOL} was never reported stale on agent ${agent.id}`);
}

/** Removes what makeGoneAgent made, newest first; each step is tried on its own so one refusal leaves the rest removed. */
async function cleanUp(svc, who, made) {
  const attempts = [
    made.agent && (() => call('DELETE', `${svc.agents}/v1/agents/${made.agent}`, who.builder)),
    made.module && !made.moduleDeleted && (() => call('DELETE', `${svc.tools}/v1/tool-modules/${made.module}`, who.builder)),
    made.host && (() => call('POST', `${svc.tools}/v1/egress/hosts/remove`, who.security, { value: made.host })),
  ].filter(Boolean);
  for (const attempt of attempts) await attempt().catch((e) => console.log(`CLEANUP ${String(e).slice(0, 200)}`));
}

async function prove(origin, deployed) {
  const svc = addresses(origin, deployed);
  const people = deployed
    ? { builder: [need('STG_EMAIL'), need('STG_PASSWORD')], approver: [need('RED_APPROVER_EMAIL'), need('RED_APPROVER_PASSWORD')], security: [need('RED_SECURITY_EMAIL'), need('RED_SECURITY_PASSWORD')] }
    : DEMO;
  const who = {
    builder: await signIn(svc.platform, people.builder),
    approver: await signIn(svc.platform, people.approver, process.env.RED_APPROVER_TEAM ?? 'team_security'),
    security: await signIn(svc.platform, people.security, process.env.RED_SECURITY_TEAM ?? 'team_security'),
  };
  const made = {};
  let missed = 0;
  let browser;
  try {
    const agent = await makeGoneAgent(svc, who, made);
    browser = await launch();
    const page = await consoleSignIn(browser, origin, ...people.builder, []);
    await openTab(page, origin, agent, 'tools');
    const gone = await goneTools(page);
    // The row names the retired tool: a count alone would also pass for a Gone tool the script did not make.
    const named = gone.includes(TOOL);
    console.log(`${named ? 'FIRED ' : 'MISSED'} Gone detector on ${agent}: ${JSON.stringify(gone)}`);
    if (!named) missed++;
    // A reply stopped part-way: Stop is pressed while the answer streams, and the same check ask() uses must see it.
    await openTab(page, origin, agent, 'instructions');
    const panel = page.getByTestId('agent-test-panel');
    const box = panel.getByRole('textbox').first();
    const copiesBefore = await panel.getByRole('button', { name: 'Copy', exact: true }).count();
    await box.fill('List every branch with its opening hours, one per line, with a short note on each.');
    await box.press('Enter');
    await panel.locator('button[aria-label="Stop"]').first().waitFor({ timeout: 30_000 });
    await panel.locator('button[aria-label="Stop"]').click();
    const stopped = await replyProblems(panel, copiesBefore);
    console.log(`${stopped.markers.length ? 'FIRED ' : 'MISSED'} stopped-reply detector: ${JSON.stringify(stopped.markers)}, notice ${(stopped.settleMs / 1000).toFixed(1)} s after Stop`);
    if (!stopped.markers.length) missed++;
    if (process.env.RED_QUESTION) {
      const got = await ask(page, process.env.RED_QUESTION);
      console.log(`${got.ok ? 'MISSED' : 'FIRED '} refused-reply detector: ${got.why}`);
      if (got.ok) missed++;
    }
  } finally {
    await browser?.close();
    await cleanUp(svc, who, made);
  }
  return missed;
}

let missed = 1;
if (process.env.STG_ORIGIN) {
  missed = await prove(requireStagingOrigin(process.env.STG_ORIGIN), true);
} else {
  missed = await withUiStack((consoleUrl) => prove(consoleUrl, false), { demo: true });
}
process.exit(missed ? 1 : 0);
