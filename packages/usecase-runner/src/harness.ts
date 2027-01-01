// What a Node use case script (the ui layer) shares with the Python harness in docs/usecases/lib: PASS/FAIL checks,
// and services started fresh on the use-case ports. The ui stack is the agents service on the scripted model plus a
// console dev server whose chat points at it, so a browser test never reaches a model provider or another session's
// console.
import { execFileSync, spawn, type ChildProcess } from 'node:child_process';
import { mkdirSync, mkdtempSync, openSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { networkInterfaces, tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { ensureConsoleBuild, materializeConsoleBuild, processAlive } from './console-build.ts';
import { sidePort } from './addresses.ts';
import { closeOnStop, runShielded, unwindingOnStop } from './deployed-stop.ts';
import { caseDir } from './evidence.ts';
import { BASE_URL_VAR, pgUrl } from './isolation.ts';
import { ownConnectionPerCall } from './own-connection.ts';
import { commandFor } from './run.ts';
import { CHROME_URL_VAR, endingOnStop, isHolding, keepFrom, keeping, portBusy } from './watch.ts';
export { requireStagingOrigin } from './deployed.ts';
// The local addresses a script asks for instead of building one from a literal port.
export { pgUrl, sidePort, stackUrl } from './addresses.ts';

import { chromium as playwrightChromium, type Browser, type BrowserContext, type Page } from 'playwright';

/** The tree the runner was invoked from (OPS_USECASE_ROOT, set by the runner), else the one this package sits in. */
export const ROOT = process.env.OPS_USECASE_ROOT ?? resolve(fileURLToPath(new URL('.', import.meta.url)), '../../..');
/**
 * The one place a use case writes anything (not created here): OPS_EVIDENCE_DIR, else .logs/usecases/, ignored by git.
 * `name` is the case's id; scripts/check_usecase_outputs.py fails a use-case script that writes anywhere else.
 */
export function evidenceDir(name: string, ...parts: string[]): string {
  return caseDir(ROOT, name, ...parts);
}
export const AGENTS_PORT = Number(process.env.OPS_USECASE_AGENTS_PORT ?? 8790);
export const CONSOLE_PORT = Number(process.env.OPS_USECASE_CONSOLE_PORT ?? 3018);
/** The embed app (apps/embed), started when a use case asks for `embed`. */
export const EMBED_PORT = Number(process.env.OPS_USECASE_EMBED_PORT ?? 3019);
export const PLATFORM_PORT = Number(process.env.OPS_USECASE_PLATFORM_PORT ?? 8810);
const PLATFORM_INTERNAL_PORT = Number(process.env.OPS_USECASE_PLATFORM_INTERNAL_PORT ?? 8811);
export const TOOLS_PORT = Number(process.env.OPS_USECASE_TOOLS_PORT ?? 8792);
export const KB_PORT = Number(process.env.OPS_USECASE_KB_PORT ?? 8793);
export const FILES_PORT = Number(process.env.OPS_USECASE_FILES_PORT ?? 8796);
/** documents-service: extractions and document types, reading bytes from files-service. */
export const DOCUMENTS_PORT = Number(process.env.OPS_USECASE_DOCUMENTS_PORT ?? 8798);
export const MODELS_PORT = Number(process.env.OPS_USECASE_MODELS_PORT ?? 8794);
export const IDP_PORT = Number(process.env.OPS_USECASE_IDP_PORT ?? 8797);
export const RUNNER_PORT = Number(process.env.OPS_USECASE_RUNNER_PORT ?? 8789);
/** The OIDC client secret name a `signIn` stack's platform-service holds. */
export const SIGNIN_SECRET = 'uc-oidc';
export const FAKE_OPENAI_PORT = Number(process.env.OPS_USECASE_FAKE_OPENAI_PORT ?? 8795);
/** The committed fake-OpenAI rules (the levy's and the demo's); services/models-service/scripts/fake_openai reads `<folder>/script.json`. */
const DEMO_RULES = 'services/models-service/seed/demo-fake-openai';
/** The provider key the run's fake OpenAI expects from a connection that names one (FAKE_OPENAI_API_KEY): a use case
 * saves it on Settings > Model providers and proves it reaches the provider. A stub, never a real key. */
export const FAKE_OPENAI_KEY = 'sk-usecase-fake-openai';
/** platform-service's dev seed: the demo's builder and Security approver, and the dev password. */
const JAMES = 'j.richardson@harborpine.example';
const NADIA = 'n.petrov@harborpine.example';
// The Security team's admin: only they change egress and secrets.
const SAM = 's.adeyemi@harborpine.example';
// The workspace admin, who can make teams: the sample team installer signs in as them.
const WANJIRU = 'w.kamau@harborpine.example';
const DEMO_PASSWORD = 'northfield-demo';
const CONSOLE_DIST_DIR = `node_modules/.cache/next-usecase-${CONSOLE_PORT}`;
// The run's own tsconfig, beside its build directory, relative to apps/console.
const CONSOLE_TSCONFIG = `node_modules/.cache/tsconfig-usecase-${CONSOLE_PORT}.json`;
const EMBED_DIST_DIR = `node_modules/.cache/next-usecase-${EMBED_PORT}`;
const EMBED_TSCONFIG = `node_modules/.cache/tsconfig-usecase-${EMBED_PORT}.json`;

/** Writes the run's tsconfig: the console's, extended, with its includes rebased so they mean the same files. Next adds
 * the build directory's type globs to this file instead of to the committed one. */
function writeRunTsconfig(app = 'apps/console', file = CONSOLE_TSCONFIG): void {
  const appDir = join(ROOT, app);
  const committed = JSON.parse(readFileSync(join(appDir, 'tsconfig.json'), 'utf8')) as { include?: string[] };
  const up = '../../';
  const config = { extends: `${up}tsconfig.json`, include: (committed.include ?? []).map((p) => `${up}${p}`) };
  mkdirSync(join(appDir, 'node_modules/.cache'), { recursive: true });
  writeFileSync(join(appDir, file), `${JSON.stringify(config, null, 2)}\n`);
}
/** Next 16.4 exits on a security-upgrade nudge when it sees a coding agent's variables. */
function forgetAgent(env: NodeJS.ProcessEnv): void {
  for (const name of ['AI_AGENT', 'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT']) delete env[name];
}
const DB = process.env.OPS_USECASE_DB ?? 'ops_usecase';
// The running script's own folder for the services' logs: use-case-NNN-layer.ext names its case, any other script its file name.
const SCRIPT = (process.argv[1] ?? '').split('/').pop()?.replace(/\.\w+$/, '') ?? '';
const LOG_DIR = caseDir(ROOT, /uc-(\d+)/.exec(SCRIPT)?.[1] ?? (SCRIPT.replace(/^(test|evidence)-/, '') || 'run'), 'logs');

let checked = 0;
let failed = 0;

/**
 * What the watched browsers were refused or threw since the last report: a failed check or a crashed script prints
 * these, so a timeout names the request behind it. A passing check does not clear them, since the run's own closing
 * checks pass after a script has crashed. The latest 12 are kept: a page that polls a failing route repeats itself.
 */
const browserTrouble: string[] = [];
function noteTrouble(line: string): void {
  if (browserTrouble.includes(line)) return;
  browserTrouble.push(line);
  if (browserTrouble.length > 12) browserTrouble.shift();
}
function reportTrouble(): void {
  for (const line of browserTrouble.splice(0)) console.log(`  browser: ${line}`);
}
process.once('exit', (code) => {
  if (code !== 0) reportTrouble();
});

export function check(name: string, ok: boolean, detail: unknown = ''): boolean {
  checked++;
  if (ok) console.log(`PASS ${name}`);
  else {
    failed++;
    console.log(`FAIL ${name}: ${typeof detail === 'string' ? detail : JSON.stringify(detail)}`);
    reportTrouble();
  }
  return ok;
}

/**
 * A check the harness makes for itself, such as the console's tsconfig being as the run found it. A pass prints `HOUSE`,
 * which the runner does not count as one of the script's checks, so a script whose own checks never ran cannot pass on
 * the harness's. A failure prints FAIL like any other and fails the run.
 */
export function houseCheck(name: string, ok: boolean, detail: unknown = ''): boolean {
  if (ok) console.log(`HOUSE ${name}`);
  else {
    failed++;
    console.log(`FAIL ${name}: ${typeof detail === 'string' ? detail : JSON.stringify(detail)}`);
    reportTrouble();
  }
  return ok;
}

/** What stepFilter() gives a script. */
export interface StepFilter {
  /** True when the run names steps, so it is a run of part of the script. */
  given: boolean;
  /** Whether this step runs: every one does unless the run names steps. Ask once for each step, by its whole title. */
  runs(title: string): boolean;
  /** The check that the page threw nothing. It counts only when a step ran: a page nobody used threw nothing either. */
  noPageErrors(errors: readonly unknown[], name?: string): boolean;
}

const filters: (() => void)[] = [];

/**
 * A run of some of a script's steps: `UC552_STEPS=1,3b` in `variable` names them by the first word of their titles. An
 * empty value is an unset one. finish() fails a name that no step had, since such a run skips what it was asked to check.
 */
export function stepFilter(variable: string): StepFilter {
  const asked = (process.env[variable] ?? '').split(',').map((name) => name.trim()).filter(Boolean);
  const steps = new Set<string>();
  let ran = 0;
  filters.push(() => {
    const unknown = asked.filter((name) => !steps.has(name));
    if (unknown.length) houseCheck(`${variable} names no step of this script`, false, `${unknown.join(', ')} (steps: ${[...steps].join(', ')})`);
  });
  return {
    given: asked.length > 0,
    runs(title) {
      const name = title.split(' ')[0] ?? title;
      steps.add(name);
      const runs = !asked.length || asked.includes(name);
      if (runs) ran++;
      return runs;
    },
    noPageErrors: (errors, name = 'no page errors') => (ran ? check : houseCheck)(name, errors.length === 0, errors.slice(0, 3)),
  };
}

/** What a page element offers for the two helpers below; a Playwright Locator satisfies both. */
interface Drawn {
  waitFor(options?: { state?: 'visible' | 'attached'; timeout?: number }): Promise<unknown>;
}
interface Countable {
  count(): Promise<number>;
}

/**
 * An absence check that cannot pass on a page that did not draw: `proof` is an element that is on the page once it has
 * drawn what the check is about, and `absent` is what must not be there. `.count() === 0` alone passes on a blank page
 * or an error page, because nothing is there either.
 */
export async function absentAfter(proof: Drawn, absent: Countable, name: string, timeoutMs = 15_000): Promise<boolean> {
  try {
    await proof.waitFor({ state: 'visible', timeout: timeoutMs });
  } catch (e) {
    return check(name, false, `the page did not draw the element that proves it loaded, so absence proves nothing: ${errorText(e)}`);
  }
  const found = await absent.count();
  return check(name, found === 0, `${found} found, expected none`);
}

/** A wait that prints nothing when it is met and a FAIL line when it times out, instead of a `false` the script drops. */
export async function waitOrFail(name: string, wait: () => Promise<unknown>): Promise<boolean> {
  try {
    await wait();
    return true;
  } catch (e) {
    return check(name, false, errorText(e));
  }
}

function errorText(e: unknown): string {
  return String((e as Error)?.message ?? e).split('\n')[0] ?? '';
}

/** A refusal as the platform words it: the error envelope's code and message when the body has them, else the raw text. */
export function refusalText(text: string): string {
  try {
    const error = (JSON.parse(text) as { error?: { code?: string; message?: string } }).error;
    if (error?.code || error?.message) return [error.code, error.message].filter(Boolean).join(': ');
  } catch {
    // not JSON: the raw text is the best description
  }
  return text.slice(0, 300);
}

/**
 * The body of a setup request that must succeed. `res` is a `{ status, data, text }` result of a script's `call`; a
 * non-2xx status throws with the status, the refusal's code and message, so a refused create fails as setup instead
 * of leaving an undefined id for a later product step to trip on.
 */
export function required<T = Record<string, any>>(res: { status: number; data?: unknown; text?: string }, what: string): T {
  if (res.status < 200 || res.status > 299) throw new Error(`setup request refused, ${what}: ${res.status} ${refusalText(res.text ?? '')}`);
  return (res.data ?? {}) as T;
}

/**
 * Approves a tool module's open review in agents-service's Reviews as `headers` (a Security approver), as Human
 * Tasks would; Reviews applies it in tools-service. The module is read as `owner`, a person of its own team:
 * the approver acts in Security, which does not read another team's modules. Returns the module's detail
 * afterwards.
 */
export async function approveToolReview(moduleId: string, headers: Record<string, string>, owner: Record<string, string>): Promise<Record<string, unknown>> {
  const tools = `http://127.0.0.1:${TOOLS_PORT}/v1/tool-modules/${moduleId}`;
  const read = async () => ((await (await fetch(tools, { headers: owner })).json()) as { data: Record<string, any> }).data;
  const waiting = (await read()).versions.find((v: { status: string }) => v.status === 'in_review');
  if (!waiting?.reviewId) throw new Error(`${moduleId} has no version waiting for review`);
  const r = await fetch(`http://127.0.0.1:${AGENTS_PORT}/v1/publish-requests/${waiting.reviewId}/decision`, {
    method: 'POST',
    headers: { ...headers, 'Content-Type': 'application/json' },
    body: JSON.stringify({ decision: 'approved' }),
  });
  if (!r.ok) throw new Error(`approving ${waiting.reviewId}: ${r.status} ${await r.text()}`);
  return read();
}

/**
 * Approves a publish request as `approver`, a second person of the team: on a platform stack the requester may not
 * decide their own request. Takes what the publish call answered: an agent's or workflow's review, or a guardrail
 * naming its `pendingRequestId` (none when the team's rule approved it at once). Returns the decided record; throws on
 * a refusal.
 */
export async function approvePublishRequest(answered: { id: string; status?: string; pendingRequestId?: string | null }, approver: Record<string, string>): Promise<Record<string, unknown>> {
  const guardrail = answered.id.startsWith('gr_');
  if (guardrail ? !answered.pendingRequestId : answered.status === 'approved') return answered;
  const path = guardrail ? `/v1/guardrails/${answered.id}/publish-requests/${answered.pendingRequestId}/decision` : `/v1/publish-requests/${answered.id}/decision`;
  const r = await fetch(`http://127.0.0.1:${AGENTS_PORT}${path}`, {
    method: 'POST',
    headers: { ...approver, 'Content-Type': 'application/json' },
    body: JSON.stringify({ decision: 'approved' }),
  });
  if (!r.ok) throw new Error(`approving ${answered.id}: ${r.status} ${await r.text()}`);
  return ((await r.json()) as { data: Record<string, unknown> }).data;
}

/**
 * Attaches a published skill to an agent as `builder` and publishes that version, as the agent page does; `approver`
 * decides it when the team's rule asks for a second person. A seed pin that waited for review is never retried (the
 * guardrail and skill seeds skip what already exists), so a demo stack attaches the skill the way a customer would.
 * Does nothing when the agent already holds the skill, as it will once the seed applies the pin itself.
 */
async function attachSkillAndPublish(agentId: string, skillId: string, builder: Record<string, string>, approver: Record<string, string>): Promise<void> {
  const base = `http://127.0.0.1:${AGENTS_PORT}/v1/agents/${agentId}`;
  const held = (await (await fetch(`${base}/skills`, { headers: builder })).json()) as { data?: { pins?: { skillId: string }[] } };
  if (held.data?.pins?.some((p) => p.skillId === skillId)) return;
  const attached = await fetch(`${base}/skills/${skillId}`, { method: 'PUT', headers: builder, body: '{}' });
  if (!attached.ok) throw new Error(`attaching ${skillId} to ${agentId}: ${attached.status} ${await attached.text()}`);
  const spec = ((await (await fetch(`${base}/spec`, { headers: builder })).json()) as { data: { version: number } }).data;
  const asked = await fetch(`${base}/publish-requests`, { method: 'POST', headers: builder, body: JSON.stringify({ version: spec.version }) });
  if (!asked.ok) throw new Error(`publishing ${agentId} v${spec.version}: ${asked.status} ${await asked.text()}`);
  await approvePublishRequest(((await asked.json()) as { data: { id: string; status?: string } }).data, approver);
}

/**
 * Proves each unverified domain of a saved sign-in provider as a bank would: publishes the claim's TXT record
 * at the fake identity provider's DNS and asks platform-service to verify it. Throws on any refusal.
 */
export async function proveDomains(provider: { verification?: { domain: string; verifiedAt: string | null; record: { value: string } }[] }, headers: Record<string, string>): Promise<void> {
  for (const c of provider.verification ?? []) {
    if (c.verifiedAt) continue;
    const put = await fetch(`http://127.0.0.1:${IDP_PORT}/dns/txt/${c.domain}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ values: [c.record.value] }) });
    const v = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/settings/sign-in/domains/${c.domain}/verify`, { method: 'POST', headers });
    if (!put.ok || !v.ok) throw new Error(`verifying ${c.domain}: ${put.status} ${v.status} ${await v.text()}`);
  }
}

/** The password every person a use case invites sets when accepting. */
export const INVITED_PASSWORD = "an invited person's password";

/**
 * A person made the way a bank makes one: `adminEmail`, signed in with the demo password, invites `email`
 * with `role` into `team` on platform-service, and the person accepts with a name and INVITED_PASSWORD. Returns the
 * person's session token. Throws on any refusal, so a script never checks a person who was not made.
 */
export async function invitePerson(adminEmail: string, email: string, role: string, team = 'team_ops'): Promise<string> {
  const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
  const json = { 'Content-Type': 'application/json' };
  const signIn = (await (await fetch(`${platform}/v1/auth/sign-in`, { method: 'POST', headers: json, body: JSON.stringify({ email: adminEmail, password: DEMO_PASSWORD }) })).json()) as { data?: { token?: string } };
  const headers = { ...json, Authorization: `Bearer ${signIn.data?.token}`, 'X-Team-Id': team };
  const invited = (await (await fetch(`${platform}/v1/settings/members/invite`, { method: 'POST', headers, body: JSON.stringify({ emails: [email], role }) })).json()) as { data?: { invites?: { token?: string }[] } };
  const token = invited.data?.invites?.[0]?.token;
  if (!token) throw new Error(`inviting ${email} as ${role}: ${JSON.stringify(invited).slice(0, 300)}`);
  const name = email.split('@')[0].replace(/\./g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
  const accepted = (await (await fetch(`${platform}/v1/invites/${token}/accept`, { method: 'POST', headers: json, body: JSON.stringify({ name, password: INVITED_PASSWORD }) })).json()) as { data?: { token?: string } };
  if (!accepted.data?.token) throw new Error(`accepting ${email}: ${JSON.stringify(accepted).slice(0, 300)}`);
  return accepted.data.token;
}

/** Signs `email` in on the console's login page in a fresh browser context and returns the page. */
interface Issued {
  token: string;
  principal: { teamId: string | null; teamIds: string[] };
}

/** The role's seeded person signed in through platform-service's password sign-in: the session it issues. */
async function signInRole(role: string): Promise<Issued> {
  const seed = join(ROOT, 'services/platform-service/seed');
  const email = (JSON.parse(readFileSync(join(seed, 'dev-roles.json'), 'utf8')) as Record<string, string>)[role];
  if (!email || role.startsWith('_')) throw new Error(`asRole: ${role} is not a dev role (dev-roles.json)`);
  const r = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: DEMO_PASSWORD }) });
  if (r.status !== 200) throw new Error(`asRole: ${email} could not sign in (${r.status})`);
  return ((await r.json()) as { data: Issued }).data;
}

/**
 * A standard dev user's headers: the role's seeded person (services/platform-service/seed/dev-roles.json: admin,
 * builder, approver, viewer, security, platform) signed in through the password sign-in, acting in the team the sign-in
 * names unless `team` is given. The same map `make api AS=<role>` uses (scripts/api_as.py).
 */
export async function asRole(role: string, team?: string): Promise<Record<string, string>> {
  const session = await signInRole(role);
  const token = session.token;
  const acting = team ?? session.principal.teamId ?? session.principal.teamIds[0];
  return { 'Content-Type': 'application/json', Authorization: `Bearer ${token}`, ...(acting ? { 'X-Team-Id': acting } : {}) };
}

/** The person the script last signed in to the console as: a kept run's command line signs in as them. */
let lastSignIn: { email: string; password: string } | undefined;

/**
 * The command line for a kept stack: `opsai` signed in as the script's person on this stack's own ports (the names
 * sdk/python's command line reads), with the password read from a file only this user can read (never printed) and
 * removed when the hold ends. Undefined when the script signed nobody in.
 */
function keptCommandLine(): { line: string; forget: () => void } | undefined {
  if (!lastSignIn) return undefined;
  mkdirSync(LOG_DIR, { recursive: true });
  const file = join(LOG_DIR, `watch-sign-in-${CONSOLE_PORT}`);
  writeFileSync(file, `${lastSignIn.password}\n`, { mode: 0o600 });
  const ports = { PLATFORM: PLATFORM_PORT, AGENTS: AGENTS_PORT, TOOLS: TOOLS_PORT, KB: KB_PORT, FILES: FILES_PORT, DOCUMENTS: DOCUMENTS_PORT, MODELS: MODELS_PORT };
  const named = Object.entries(ports).map(([name, port]) => `OPS_${name}_PORT=${port}`).join(' ');
  const line = `command line: ${named} OPS_PLATFORM_DEMO_PASSWORD="$(cat ${file})" uv run opsai agents list --as ${lastSignIn.email}`;
  return { line, forget: () => rmSync(file, { force: true }) };
}

export async function consoleSignIn(browser: import('playwright').Browser, consoleUrl: string, email: string, password: string, errors: string[]): Promise<import('playwright').Page> {
  lastSignIn = { email, password };
  const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
  page.on('pageerror', (e) => errors.push(`${email}: ${e.message}`));
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Work email').fill(email);
  await page.getByLabel('Password').fill(password);
  await page.getByTestId('login-submit').click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
}

/**
 * Waits for a chat reply to end: the composer shows Stop while it streams. The response object's finished() never
 * settles on the chat stream, so waiting on it cost the whole `maxMs` each time. In a frame the page's role queries do
 * not reach (the embed), Stop is never found and this returns at once; the caller's next element wait covers the rest.
 */
export async function replyDone(res: import('playwright').Response | null | undefined, maxMs = 60_000): Promise<void> {
  const page = res?.request().frame()?.page();
  await page?.getByRole('button', { name: 'Stop', exact: true }).waitFor({ state: 'hidden', timeout: maxMs }).catch(() => undefined);
  // The page stops waiting on a reply that sends it nothing for its limit, while the service goes on with it.
  const gaveUp = page?.getByText(/^No reply after/).first();
  if (await gaveUp?.isVisible()) throw new Error(`the page gave up on the reply: ${await gaveUp?.innerText()}`);
}

/**
 * Media for a use case page. Files go to docs/usecases/<area>/media/ when OPS_USECASE_MEDIA=1 (so a normal run leaves
 * the tree clean) and to the evidence folder otherwise; the checks run either way.
 */
export function mediaPath(area: string, file: string): string {
  const dir = process.env.OPS_USECASE_MEDIA === '1' ? join(ROOT, 'docs', 'usecases', area, 'media') : evidenceDir('media', area);
  mkdirSync(dir, { recursive: true });
  return join(dir, file);
}

/** One screen at 1440 and at 390 wide: `<name>-1440.png` and `<name>-390.png`. `show` draws the screen at the current width. */
export async function shootBothWidths(page: import('playwright').Page, area: string, name: string, show: () => Promise<void>): Promise<void> {
  for (const [width, height] of [[1440, 1000], [390, 844]] as const) {
    await page.setViewportSize({ width, height });
    await show();
    const file = mediaPath(area, `${name}-${width}.png`);
    await page.screenshot({ path: file });
    // An error page also draws more than 5 KB, so a screenshot is no proof the page worked: it is house, never the script's.
    houseCheck(`screenshot ${name} at ${width}`, statSync(file).size > 5_000, file);
  }
}

/**
 * Cuts the Playwright video a context recorded into a GIF of the part after `skipMs`. A page's clip stays under 15 s
 * and 2 MB; the check fails when it does not.
 */
export function videoToGif(videoDir: string, area: string, name: string, skipMs: number, durationMs: number): string {
  const webm = readdirSync(videoDir).find((f) => f.endsWith('.webm'));
  if (!webm) throw new Error('no video was recorded');
  const gif = mediaPath(area, `${name}.gif`);
  const filter = 'fps=8,scale=800:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle';
  execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-ss', (skipMs / 1000).toFixed(2), '-i', join(videoDir, webm), '-t', Math.min(durationMs / 1000, 14.5).toFixed(2), '-vf', filter, gif]);
  const size = statSync(gif).size;
  houseCheck(`clip ${name} is under 15 s and 2 MB`, durationMs < 15_000 && size < 2_000_000, { seconds: durationMs / 1000, bytes: size });
  return gif;
}

/**
 * The console writes `[ops-ai sample data] <area> on <path>` when a page reads an area still answered by its mock
 * beside real services (apps/console/src/lib/api/sample-reads.ts). On the use-case stack every area a script reaches
 * should be real, so such a read fails the run unless the script said it expects sample data on that page. Reads the
 * app shell makes on every page are written `on *` and are listed in the sample-data report instead.
 */
const SAMPLE_READ = /^\[ops-ai sample data\] (\S+) on (\S+)$/;
const expectedSample: string[] = [];
const expectedSampleExact: string[] = [];
const sampleReported = new Set<string>();
const watched = new WeakSet<BrowserContext>();

/** Declares that the pages under each path (all pages when none is given) are meant to draw sample data. */
export function expectSampleData(...paths: string[]): void {
  expectedSample.push(...(paths.length ? paths : ['/']));
  // Settings pages still on sample data open only with the sample_settings install flag; set before the stack starts.
  const flags = (process.env.OPS_FLAGS ?? '').split(',').filter(Boolean);
  if (!flags.includes('sample_settings')) process.env.OPS_FLAGS = [...flags, 'sample_settings'].join(',');
}

/** Declares that only these exact pages draw sample data; their child pages still fail the run if they do. */
export function expectSampleDataOn(...paths: string[]): void {
  expectedSampleExact.push(...paths);
}

function sampleExpected(path: string): boolean {
  return expectedSampleExact.includes(path) || expectedSample.some((p) => p === '/' || path === p || path.startsWith(`${p.replace(/\/$/, '')}/`));
}

function watchContext(context: BrowserContext): BrowserContext {
  if (watched.has(context)) return context;
  watched.add(context);
  context.on('console', (message) => {
    const hit = SAMPLE_READ.exec(message.text());
    if (!hit || hit[2] === '*' || sampleExpected(hit[2])) return;
    const key = `${hit[2]} ${hit[1]}`;
    if (sampleReported.has(key)) return;
    sampleReported.add(key);
    check(`the page draws no sample data: ${hit[2]}`, false, `${hit[1]} was answered by the console's mock; call expectSampleData('${hit[2]}') if the use case means it`);
  });
  context.on('response', (response) => {
    const url = new URL(response.url());
    if (response.status() < 400 || !url.pathname.includes('/v1/')) return;
    void response
      .text()
      .catch(() => '')
      .then((body) => noteTrouble(`${response.status()} ${response.request().method()} ${url.pathname} ${refusalText(body).slice(0, 160)}`));
  });
  context.on('weberror', (error) => noteTrouble(`page error: ${error.error().message.slice(0, 200)}`));
  return context;
}

/**
 * The dev role every browser context and every bare call to the run's services is signed in as, while a stack whose
 * script left `platform` unset runs (resolveStack); null otherwise.
 */
let signedInRole: string | null = null;
/** The console keeps its platform session here (apps/console/src/lib/auth/providers/platform.ts, STORAGE_KEY). */
const CONSOLE_SESSION_KEY = 'ops-platform-session';

/**
 * Gives the context a session of its own, written to the console's storage before any page script runs and only when
 * none is there, so the console's own refreshes are kept. One sign-in per context: a refresh token works once, and two
 * contexts spending the same one would end both sessions.
 */
async function signInContext(context: BrowserContext): Promise<BrowserContext> {
  if (!signedInRole) return context;
  const session = JSON.stringify({ ...(await signInRole(signedInRole)), issuedAt: new Date().toISOString() });
  await context.addInitScript(
    ([key, value]) => {
      try {
        // Runs in the page, where localStorage is the page's own; the runner's tsconfig has no DOM types.
        const store = (globalThis as unknown as { localStorage: { getItem(k: string): string | null; setItem(k: string, v: string): void } }).localStorage;
        if (!store.getItem(key)) store.setItem(key, value);
      } catch {
        // about:blank and other opaque origins have no storage; the console's origin does.
      }
    },
    [CONSOLE_SESSION_KEY, session] as const,
  );
  return context;
}

/** The pages a script opened itself, per browser, oldest first. */
const ownPages = new WeakMap<Browser, Page[]>();

/**
 * The page the script opened last through this browser and has not closed, for what a failing script prints. Never
 * `browser.contexts()[0].pages()[0]`: in a Chrome the run is attached to, that is a tab somebody else has open.
 */
export function ownPage(browser: Browser): Page | undefined {
  return (ownPages.get(browser) ?? []).findLast((page) => !page.isClosed());
}

/** Set while a kept ui stack runs its body: takes what closes a browser, to call when the hold ends. */
let deferClose: ((close: () => Promise<void>) => void) | undefined;

function watchBrowser(browser: Browser): Browser {
  const newContext = browser.newContext.bind(browser);
  const newPage = browser.newPage.bind(browser);
  const opened: Page[] = [];
  const own = (page: Page) => void (opened.includes(page) || opened.push(page));
  ownPages.set(browser, opened);
  if (deferClose) {
    // A kept run's page stays until the hold ends (watch.ts, keeping); the script's own close waits for that.
    const close = browser.close.bind(browser);
    const defer = deferClose;
    browser.close = async () => defer(() => close());
  }
  browser.newContext = async (...args) => {
    const context = await newContext(...args);
    context.on('page', own);
    return signInContext(watchContext(context));
  };
  browser.newPage = async (...args) => {
    const page = await newPage(...args);
    own(page);
    await signInContext(watchContext(page.context()));
    return page;
  };
  return browser;
}

/**
 * Signs every call the script makes to the run's services without credentials as `role`, the way dev sign-in answered
 * such a call as its dev user. platform-service itself is left alone, since signing in is a call to it. Returns the undo.
 */
function signBareFetches(role: string): () => void {
  const original = globalThis.fetch;
  const ports = new Set([AGENTS_PORT, TOOLS_PORT, KB_PORT, FILES_PORT, DOCUMENTS_PORT, MODELS_PORT].map(String));
  let signed: Promise<Record<string, string>> | undefined;
  let signedAt = 0;
  globalThis.fetch = async (input: string | URL | Request, init?: RequestInit) => {
    const url = new URL(input instanceof Request ? input.url : String(input));
    const headers = new Headers(input instanceof Request ? input.headers : undefined);
    new Headers(init?.headers).forEach((value, key) => headers.set(key, value));
    const ours = (url.hostname === '127.0.0.1' || url.hostname === 'localhost') && ports.has(url.port);
    if (!ours || headers.has('authorization') || headers.has('x-api-key')) return original(input, init);
    // Access tokens last 15 minutes; a longer run signs in again rather than send one that lapsed.
    if (!signed || Date.now() - signedAt > 10 * 60_000) {
      signedAt = Date.now();
      signed = asRole(role);
    }
    const as = await signed;
    headers.set('Authorization', as.Authorization!);
    if (!headers.has('x-team-id') && as['X-Team-Id']) headers.set('X-Team-Id', as['X-Team-Id']);
    return original(input, { ...init, headers });
  };
  return () => {
    globalThis.fetch = original;
  };
}

/**
 * Playwright's Chromium, with every browser it launches watched for pages that draw sample data. When
 * OPS_USECASE_CHROME_URL holds the DevTools address of a Chrome that is already running (http://127.0.0.1:9222),
 * `launch` connects to that one instead of starting another, and closing the browser leaves it running.
 */
export const chromium: typeof playwrightChromium = new Proxy(playwrightChromium, {
  get(target, key) {
    if (key === 'launch')
      return async (...args: Parameters<typeof target.launch>) => {
        const running = process.env.OPS_USECASE_CHROME_URL;
        // On a deployed app the signals are unwindingOnStop's: Playwright's own handling exits before the script's clean-up.
        if (process.env[BASE_URL_VAR]) {
          const browser = running ? await target.connectOverCDP(running, { noDefaults: true }) : await target.launch({ ...args[0], handleSIGINT: false, handleSIGHUP: false, handleSIGTERM: false });
          return watchBrowser(closeOnStop(browser));
        }
        if (!running) return watchBrowser(await target.launch(...args));
        // noDefaults: the tabs already open keep their theme and their downloads folder. slowMo: a watched run can
        // still be slowed (WALK_SLOW_MS, VIDEO_SLOWMO).
        return watchBrowser(await target.connectOverCDP(running, { noDefaults: true, slowMo: args[0]?.slowMo }));
      };
    if (key === 'launchPersistentContext')
      return async (...args: Parameters<typeof target.launchPersistentContext>) => signInContext(watchContext(await target.launchPersistentContext(...args)));
    const value: unknown = Reflect.get(target, key, target);
    return typeof value === 'function' ? value.bind(target) : value;
  },
});

export function finish(): never {
  for (const settle of filters) settle();
  if (!checked) console.log('FAIL no checks ran');
  process.exit(!checked || failed ? 1 : 0);
}

export { portBusy };

async function waitFor(url: string, child: ChildProcess, timeoutMs: number): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) throw new Error(`process for ${url} exited with ${child.exitCode}; see ${LOG_DIR}`);
    try {
      if ((await fetch(url)).ok) return;
    } catch {
      // not listening yet
    }
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error(`${url} not ready after ${timeoutMs / 1000}s; see ${LOG_DIR}`);
}

/**
 * The process group of every service a stack started that may still be running, and what else the run must undo
 * (its OPA container). A run ended by a signal skips withUiStack's finally, and a pnpm wrapper ignores SIGTERM; either
 * left the stack running for hours. So a signal or the process's exit stops each group, SIGKILL for what outlived a
 * SIGTERM, and runs each cleanup. A SIGKILL to the run itself still leaves the stack: nothing in the process runs.
 */
const groups = new Set<number>();
const cleanups = new Set<() => void>();

function track(child: ChildProcess): ChildProcess {
  if (child.pid) groups.add(child.pid);
  trapEnd();
  return child;
}

/** macOS answers EPERM, not ESRCH, for a group whose members have all exited and wait to be reaped: gone either way. */
function groupAlive(pgid: number): boolean {
  try {
    process.kill(-pgid, 0);
    return true;
  } catch {
    return false;
  }
}

/** SIGKILL to every group still running, then the run's cleanups; synchronous, so it can run on exit. */
function killLeft(): void {
  for (const pgid of groups) {
    if (groupAlive(pgid)) {
      try {
        process.kill(-pgid, 'SIGKILL');
      } catch {
        // gone between the check and the kill
      }
    }
    groups.delete(pgid);
  }
  for (const undo of cleanups) undo();
  cleanups.clear();
}

/** Waits up to `ms` for every group sent SIGTERM to exit, then kills what is left. */
async function settle(ms: number): Promise<void> {
  for (const end = Date.now() + ms; [...groups].some(groupAlive) && Date.now() < end; ) await new Promise((r) => setTimeout(r, 50));
  killLeft();
}

let trapped = false;
function trapEnd(): void {
  if (trapped) return;
  trapped = true;
  process.on('exit', killLeft);
  const codes: Partial<Record<NodeJS.Signals, number>> = { SIGHUP: 129, SIGINT: 130, SIGTERM: 143 };
  for (const [signal, code] of Object.entries(codes) as [NodeJS.Signals, number][]) {
    let ending = false;
    process.on(signal, () => {
      // A kept run waiting (watch.ts) ends its hold on this signal and stops its stack the way any run does.
      if (isHolding() || ending) return;
      ending = true;
      for (const pgid of groups) signalGroup(pgid, 'SIGTERM');
      void settle(5_000).finally(() => process.exit(code));
    });
  }
}

function signalGroup(pgid: number, signal: NodeJS.Signals): void {
  try {
    process.kill(-pgid, signal);
  } catch {
    // already gone
  }
}

/** One `TIME <phase> <seconds>` line per stack phase, so a summary can say where a use case's seconds went. */
function timed<T>(phase: string, work: Promise<T>): Promise<T> {
  const t0 = Date.now();
  return work.finally(() => console.log(`TIME ${phase} ${((Date.now() - t0) / 1000).toFixed(1)}`));
}

export async function serve(name: string, port: number, argv: string[], cwd: string, env: NodeJS.ProcessEnv, ready: string, timeoutMs: number): Promise<ChildProcess> {
  return timed(name, serveNow(name, port, argv, cwd, env, ready, timeoutMs));
}

async function serveNow(name: string, port: number, argv: string[], cwd: string, env: NodeJS.ProcessEnv, ready: string, timeoutMs: number): Promise<ChildProcess> {
  // A stack stopped just before (a script with two stacks) frees its ports a moment after the signal.
  for (let i = 0; i < 40 && (await portBusy(port)); i++) await new Promise((r) => setTimeout(r, 250));
  if (await portBusy(port)) throw new Error(`port ${port} is already in use; stop that process or set OPS_USECASE_*_PORT`);
  mkdirSync(LOG_DIR, { recursive: true });
  const log = openSync(join(LOG_DIR, `${name}-${port}.log`), 'a');
  const child = track(spawn(argv[0]!, argv.slice(1), { cwd, env, stdio: ['ignore', log, log], detached: true }));
  try {
    await waitFor(ready, child, timeoutMs);
  } catch (e) {
    // A service that never got healthy still holds its port; leaving it running fails the next run on a busy port.
    stop(child);
    throw e;
  }
  return child;
}

function stop(child: ChildProcess): void {
  // Each service runs in its own process group so the wrapper (uv, pnpm) and the server it started stop together.
  signalGroup(child.pid!, 'SIGTERM');
}

/** Stops the run's embed server and removes its build folder and tsconfig. An embed app that never answered leaves no
 * `server` but has written both, so they go once the run has read `committed`, the tsconfig as it found it. */
export async function clearEmbed(server: ChildProcess | undefined, committed: string | undefined): Promise<void> {
  if (committed === undefined) return;
  if (server) stop(server);
  for (let i = 0; i < 40 && (await portBusy(EMBED_PORT)); i++) await new Promise((r) => setTimeout(r, 250));
  await new Promise((r) => setTimeout(r, 500));
  const after = readFileSync(join(ROOT, 'apps/embed/tsconfig.json'), 'utf8');
  houseCheck('apps/embed/tsconfig.json is as the run found it', after === committed, 'the embed server wrote into the committed tsconfig');
  try {
    rmSync(join(ROOT, 'apps/embed', EMBED_DIST_DIR), { recursive: true, force: true, maxRetries: 5, retryDelay: 300 });
    rmSync(join(ROOT, 'apps/embed', EMBED_TSCONFIG), { force: true });
  } catch {
    // Cleanup never fails a run: a straggling write can still race the delete, which then leaves the folder behind.
  }
}

/** Runs a command to its end, its output in the use-case log; rejects on a non-zero exit. */
function runToEnd(name: string, argv: string[], cwd: string, env: NodeJS.ProcessEnv): Promise<void> {
  return timed(name, runToEndNow(name, argv, cwd, env));
}

function runToEndNow(name: string, argv: string[], cwd: string, env: NodeJS.ProcessEnv): Promise<void> {
  mkdirSync(LOG_DIR, { recursive: true });
  const log = openSync(join(LOG_DIR, `${name}.log`), 'a');
  return new Promise((done, fail) => {
    // Its own group too, so a run killed mid-migration stops the migration with it.
    const child = track(spawn(argv[0]!, argv.slice(1), { cwd, env, stdio: ['ignore', log, log], detached: true }));
    child.on('error', fail);
    child.on('close', (code) => (code === 0 ? done() : fail(new Error(`${name} exited with ${code}; see ${LOG_DIR}`))));
  });
}

/** What a use case sets on the services its stack starts, beside the runner's own environment. */
export interface StackOptions {
  /** Settings for the agents service, e.g. `{ OPS_REGISTRY_AUTO_APPROVE: 'false' }` to keep publish requests pending. */
  agentsEnv?: Record<string, string>;
  /** Settings for platform-service when `platform` is on, e.g. `{ OPS_TEAM_DELETE_AFTER_DAYS: '0' }`. */
  platformEnv?: Record<string, string>;
  /** Settings for models-service with `demo`, applied last: the install's own model (OPENAI_API_BASE, OPS_PROVIDER_MODEL_ID, OPS_PRICES) and its tenancy. */
  modelsEnv?: Record<string, string>;
  /**
   * Settings for kb-service, applied last: the tools-service it reads plugin sources through (OPS_TOOLS_URL) and the
   * plugins it may read (OPS_PLUGIN_PATHS), for a use case whose sources come from a plugin.
   */
  kbEnv?: Record<string, string>;
  /**
   * Start platform-service on the run's database (its own migration chain, the dev seed of team_ops with Priya,
   * James and Maya) and sign the console in through it, so every call carries a person's token. On unless `false`,
   * as on the real stack; see resolveStack for who is signed in when it is left unset.
   */
  platform?: boolean;
  /**
   * With `platform` left unset: the dev role (services/platform-service/seed/dev-roles.json) the harness signs in for
   * the script, `builder` (James, in Operations) by default. A page whose rows another team owns names that team's.
   */
  signedInAs?: string;
  /**
   * Also start tools-service on the run's database (its migration chain and dev seed), deciding with a private OPA,
   * and point the console's Tools pages at it. `bank` adds the https fake bank on this machine's private address
   * (docs/usecases/lib/fake_bank_https.py), which tools-service reaches as `https://api.bank.test`; `'core'` serves the
   * core-banking system there instead (services/tools-service/scripts/fake_bank: customers, accounts, holds, statements).
   */
  tools?: {
    bank?: boolean | 'core';
    /** Point the agents service at this tools-service as its gateway, so agents are granted and call its operations. */
    gateway?: boolean;
    /**
     * Let tools-service reach compose's GreenMail as `mail.harborpine.test` (IMAP) and Mailpit as
     * `smtp.harborpine.test` (SMTP), dialled on this machine's private address; the use case still puts both hosts and
     * `stack.mail.range` on the tenant's allow-list, as a person would.
     */
    mail?: boolean;
    /** Start runner-service beside tools-service, so a code operation runs its Python on WASM. */
    runner?: boolean;
    /**
     * More tools-service settings, applied last: how it reaches an outside system the use case started itself (its
     * CA file and OPS_EGRESS_RESOLVE), as the fake Salesforce of uc-558 gives them.
     */
    env?: Record<string, string>;
  };
  /**
   * The banker demo on the run's own stack: platform sign-in, tools-service with the fake bank as the agents'
   * gateway, models-service answering through the fake OpenAI with the committed demo rules, the demo knowledge
   * seeded into kb-service with its agents wired (services/kb-service/scripts/seed_demo_knowledge.py), and the bank
   * module reimported with its hold approved (services/tools-service/scripts/reimport_bank_module.py).
   */
  demo?: boolean;
  /**
   * With `demo`: another committed fake-OpenAI rules folder (repo-relative, holding script.json) instead of the demo's,
   * for a use case whose model calls the demo does not answer (documents' Detect, say).
   */
  fakeModelRules?: string;
  /** With `demo`, kb-service calls models-service too (its own key), so its embeddings, rerank and rewrite run on the
   * fake OpenAI; off, kb-service runs without models as before. */
  kbModels?: boolean;
  /**
   * The demo stack, with mail, plus the sample team installed in one call by scripts/sample_team.py (`make sample-team`, without the
   * levy story), as the workspace admin: its team, people, agents and workflows. Opt-in, since no default seed reads it
   * and it adds about 8 s to a run.
   */
  sampleTeam?: boolean;
  /** Console variables baked into its build, such as `{ NEXT_PUBLIC_OPS_CACHE: 'off' }`. */
  consoleSwitches?: Record<string, string>;
  /** Also start the embed app (apps/embed) on its own port, its `/v1` and loader routed to the run's agents service.
   * `built` serves the production build, as an install does, which compresses its answers where the dev server may not. */
  embed?: boolean | 'built';
  /**
   * With `platform`: also start the local fake identity provider (`python -m ops_signin.fake_idp`) on the IdP port and
   * set platform-service up for sign-in providers (its public and the console's URLs, the OIDC client secret
   * `uc-oidc`, reset mail written to a folder), so a use case can configure OIDC or SAML and sign in through them.
   */
  signIn?: boolean;
}

/** What the stack started, for a use case to drive: the fake bank's host and the private range it serves on. */
export interface Stack {
  /** The fake identity provider's origin and the folder reset mail is written to, when `signIn` started them. */
  idpUrl?: string;
  mailDir?: string;
  /** With `tools.bank`: the bank's host name, the range it answers on, its own address for reading what it
   * received (`${url}/webhooks.json`, the webhook stand-in), and the CA file its certificate for `host` is signed by. */
  /** The bank stand-in; with `bank: 'core'`, also its certificate-only host and the CA and client certificate's files. */
  bank?: { host: string; range: string; url: string; ca: string; mtlsHost?: string; mtls?: Record<string, string> };
  /** With `tools.mail`: the names tools-service resolves to GreenMail and Mailpit, and the range they answer on. */
  mail?: { imapHost: string; smtpHost: string; range: string };
  /** The embed app's origin when the stack started it: the Ops AI host a bank page loads the loader from. */
  embedUrl?: string;
  /**
   * Starts a workflow runner worker (`python -m ops_agents.api.worker`) on the run's database with the agents service's
   * settings plus `env` (e.g. OPS_ENGINE_FAULT_KILL_AFTER_NODE); resolves once it logs that it started. A run started
   * with none waits in the queue. Every worker still running stops with the stack.
   */
  startWorker(env?: Record<string, string>): Promise<EngineWorker>;
  /** Kills the agents service as a crash does (SIGKILL), leaves it down for `downMs`, and starts it again on the same
   * database and port; resolves once it answers. For a use case that proves what a restart mid-way leaves behind. */
  crashAgents(downMs: number): Promise<void>;
}

export interface EngineWorker {
  /** SIGTERM, then waits for it to exit. */
  stop(): Promise<void>;
  /** The process's exit code once it ends, whether stopped or killed by a fault setting. */
  exited: Promise<number | null>;
}

/** How long a `docker run -d` or `docker ps` may take: a wedged Docker Desktop never answers a container start.
 * The same 60 s is START_TIMEOUT_S in ops_service_kit/harness_containers.py and OPS_DOCKER_TIMEOUT_S in scripts/stack.sh. */
export const DOCKER_TIMEOUT_MS = 60_000;
const OWNER_LABEL = 'ops.harness.owner';

/** Removes the containers of runs whose process is gone, running or stuck in Created, labelled as
 * ops_service_kit.harness_containers labels them. A Docker that does not answer in time is left for the start to report. */
export function reapHarnessContainers(timeoutMs = DOCKER_TIMEOUT_MS) {
  let listed: string;
  try {
    listed = execFileSync('docker', ['ps', '-a', '--filter', `label=${OWNER_LABEL}`, '--filter', 'status=running', '--filter', 'status=created', '--format', `{{.ID}} {{.Label "${OWNER_LABEL}"}}`], { encoding: 'utf8', timeout: timeoutMs });
  } catch (e) {
    if ((e as NodeJS.ErrnoException).code === 'ETIMEDOUT') return;
    throw e;
  }
  const orphans = listed
    .split('\n')
    .map((l) => l.split(' '))
    .filter(([cid, pid]) => cid && /^\d+$/.test(pid ?? '') && !processAlive(Number(pid)))
    .map(([cid]) => cid!);
  if (orphans.length) execFileSync('docker', ['rm', '-f', ...orphans], { stdio: 'ignore', timeout: timeoutMs });
}

/** `docker run -d --rm` owned by this process. A start that does not return in time fails naming Docker, and the
 * half-started container (left in Created) is removed. */
export function startHarnessContainer(args: string[], timeoutMs = DOCKER_TIMEOUT_MS): string {
  try {
    return execFileSync('docker', ['run', '-d', '--rm', '--label', `${OWNER_LABEL}=${process.pid}`, ...args], { encoding: 'utf8', timeout: timeoutMs }).trim();
  } catch (e) {
    if ((e as NodeJS.ErrnoException).code !== 'ETIMEDOUT') throw e;
    try {
      const own = execFileSync('docker', ['ps', '-aq', '--filter', `label=${OWNER_LABEL}=${process.pid}`], { encoding: 'utf8', timeout: timeoutMs }).split('\n').filter(Boolean);
      if (own.length) execFileSync('docker', ['rm', '-f', ...own], { stdio: 'ignore', timeout: timeoutMs });
    } catch {
      // Docker is not answering at all; the message below says so.
    }
    throw new Error(`Docker did not start the container within ${timeoutMs / 1000} s; restart Docker Desktop`);
  }
}

/** The OPA tools-service writes its key and policy into: a container of its own, like ops_service_kit.opa_server.
 * `--rm` and the run's finally miss a run stopped by a signal, which left an OPA running per killed run; so the
 * container carries this process's pid, a signal or the process's exit removes it (trapEnd), and each start removes
 * the containers of runs that died without either. */
async function startOpa(): Promise<{ url: string; stop: () => void }> {
  // Without docker (OPS_INFRA=external) every ui run shares the side container's OPA; opa_server.py starts one of its own
  // from the `opa` on PATH, which this does not do yet.
  if (process.env.OPS_INFRA === 'external') return { url: process.env.OPS_OPA_URL ?? 'http://opa:8181', stop: () => {} };
  const policy = join(ROOT, 'services/tools-service/policy');
  reapHarnessContainers();
  const cid = startHarnessContainer(['-p', '127.0.0.1::8181', '-v', `${policy}:/policy:ro`, 'openpolicyagent/opa:1.21.4', 'run', '--server', '--addr', '0.0.0.0:8181', '--log-level', 'error', '/policy']);
  const stopOpa = () => {
    cleanups.delete(stopOpa);
    try {
      execFileSync('docker', ['rm', '-f', cid], { stdio: 'ignore' });
    } catch {
      // already gone
    }
  };
  cleanups.add(stopOpa);
  trapEnd();
  try {
    const port = execFileSync('docker', ['port', cid, '8181/tcp'], { encoding: 'utf8' }).split('\n')[0]!.split(':').pop();
    const url = `http://127.0.0.1:${port}`;
    // Waits on the health check until the container stops, not a fixed 10 s: under load a cold OPA took longer, which
    // failed the use case before its first step though OPA came up seconds later.
    const running = () => {
      try {
        return execFileSync('docker', ['inspect', '-f', '{{.State.Running}}', cid], { encoding: 'utf8' }).trim() === 'true';
      } catch {
        return false;
      }
    };
    const deadline = Date.now() + 90_000;
    while (Date.now() < deadline) {
      if (await fetch(`${url}/health`).then((r) => r.ok, () => false)) return { url, stop: stopOpa };
      if (!running()) throw new Error(`OPA container ${cid.slice(0, 12)} stopped before it was healthy`);
      await new Promise((r) => setTimeout(r, 250));
    }
    throw new Error(`OPA container ${cid.slice(0, 12)} not healthy after 90s`);
  } catch (e) {
    stopOpa();
    throw e;
  }
}

/** The fake bank, run by docs/usecases/lib/fake_bank_serve.py; resolves once it prints how to reach it. */
/** This machine's private IPv4 address: egress refuses loopback, and compose publishes its ports on every address. */
function privateAddress(): string {
  for (const nets of Object.values(networkInterfaces())) {
    for (const net of nets ?? []) {
      if (net.family === 'IPv4' && !net.internal && /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(net.address)) return net.address;
    }
  }
  throw new Error('no private IPv4 address: tools-service refuses loopback, so GreenMail and Mailpit cannot be reached');
}

function startBank(app: 'statements' | 'core' = 'statements'): Promise<{ info: { settings: Record<string, string>; range: string; host: string; mtlsHost?: string; mtls?: Record<string, string> }; child: ChildProcess }> {
  const env = { ...stackEnv(process.env), PYTHONPATH: [join(ROOT, 'docs/usecases/lib'), process.env.PYTHONPATH].filter(Boolean).join(':') };
  const child = spawn('uv', ['run', '--quiet', '--directory', join(ROOT, 'services/agents-service'), 'python', join(ROOT, 'docs/usecases/lib/fake_bank_serve.py')], { env: app === 'core' ? { ...env, OPS_FAKE_BANK_APP: 'core' } : env, stdio: ['pipe', 'pipe', 'inherit'], detached: true });
  track(child);
  return new Promise((done, fail) => {
    let out = '';
    child.stdout!.on('data', (d: Buffer) => {
      out += d.toString();
      const line = out.split('\n')[0];
      if (out.includes('\n')) done({ info: JSON.parse(line!), child });
    });
    child.on('error', fail);
    child.on('close', (code) => fail(new Error(`fake bank exited with ${code} before it was ready`)));
  });
}

/** The services' environment: the caller's, without model keys, the shared stack's models-service and
 * platform-service routes (scripted model only) or a stray venv, plus `extra`. The shared .env's OPS_MODELS_URL would
 * send a run's agents to the shared stack's models-service and its fake OpenAI instead of the scripted model; an
 * inherited OPS_PLATFORM_URL makes a run without platform-service build policy readers that fail closed. A run that
 * wants either passes it in `extra`. */
/** The install's model endpoint settings models-service reads (ops_models.connection_settings). */
const MODEL_ENDPOINT_ENV = ['OPENAI_API_TYPE', 'OPENAI_API_BASE', 'OPENAI_BASE_URL', 'OPENAI_API_VERSION', 'OPENAI_API_REGION'];

const EMPTY_PLUGINS = mkdtempSync(join(tmpdir(), 'usecase-plugins-'));

export function stackEnv(base: NodeJS.ProcessEnv, extra: Record<string, string> = {}): NodeJS.ProcessEnv {
  const inherited = { ...base };
  // The shared stack's fake bank CA and name map stay with it, as in usecase_harness._env: a use case's bank passes its own.
  // So does the shell's model endpoint (OPENAI_API_BASE and the rest), which would move openai-local off the fake.
  for (const key of ['OPS_MODELS_URL', 'OPS_MODELS_KEY', 'OPS_MODELS_FAKE_OPENAI_URL', 'OPS_PLATFORM_URL', 'OPS_PLATFORM_INTERNAL_URL', 'OPS_EGRESS_CA_FILE', 'OPS_EGRESS_RESOLVE', ...MODEL_ENDPOINT_ENV]) delete inherited[key];
  // A run loads only the plugins its use case names (OPS_PLUGIN_PATHS); the repo's plugins/ folder holds whatever was
  // installed there last, and a plugin in both places loads from neither.
  // A service signs callers in unless told otherwise (its default is platform), so a run without platform-service
  // names the fixed dev user here; a run with it passes OPS_AUTH_MODE in `extra`.
  const env: NodeJS.ProcessEnv = { OPS_PLUGINS_DIR: EMPTY_PLUGINS, OPS_AUTH_MODE: 'dev', ...inherited, ...extra };
  for (const key of ['OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'VIRTUAL_ENV']) delete env[key];
  return env;
}

/**
 * A use case's own tools-service settings beside the fake bank's: both name hosts to dial and a CA to trust, so the
 * host maps are joined and the two CAs written to one bundle, or the later would hide the bank.
 */
function withBank(bank: Record<string, string>, extra: Record<string, string>): Record<string, string> {
  const out = { ...extra };
  if (bank.OPS_EGRESS_RESOLVE && extra.OPS_EGRESS_RESOLVE) {
    out.OPS_EGRESS_RESOLVE = JSON.stringify({ ...JSON.parse(bank.OPS_EGRESS_RESOLVE), ...JSON.parse(extra.OPS_EGRESS_RESOLVE) });
  }
  if (bank.OPS_EGRESS_CA_FILE && extra.OPS_EGRESS_CA_FILE) {
    const bundle = join(mkdtempSync(join(tmpdir(), 'usecase-ca-')), 'ca.pem');
    writeFileSync(bundle, `${readFileSync(bank.OPS_EGRESS_CA_FILE, 'utf8')}\n${readFileSync(extra.OPS_EGRESS_CA_FILE, 'utf8')}`);
    out.OPS_EGRESS_CA_FILE = bundle;
  }
  return out;
}

/** The agents service on the scripted model plus a console whose chat calls it. Stops both when `body` returns. */
/**
 * What a ui stack starts and who the harness signs in for the script. platform-service is on unless the script passes
 * `platform: false`: the real stack always signs in through it, and a console without it answers sign-in and the team
 * list from its mock, which the sample-data check fails. A script that left `platform` unset was written for the
 * mock's signed-in builder, so the harness signs the dev builder (James, as dev sign-in named him) in for it: every
 * browser context and every bare call to the run's services. A script that sets `platform: true`, `demo` or
 * `sampleTeam` signs in on /login itself, where a stored session would send it past the form.
 */
export function resolveStack(given: StackOptions): { options: StackOptions; signedInAs: string | null } {
  const signedInAs = given.platform === undefined && !given.demo && !given.sampleTeam ? (given.signedInAs ?? 'builder') : null;
  const base: StackOptions = { ...given, platform: given.platform ?? true };
  // The sample team's mailbox signs in to compose's mail servers, so it needs tools-service to reach them.
  const options: StackOptions = base.demo || base.sampleTeam ? { ...base, demo: true, platform: true, tools: { ...base.tools, bank: true, gateway: true, ...(base.sampleTeam ? { mail: true } : {}) } } : base;
  return { options, signedInAs };
}

/**
 * Where a ui script's browser and calls go, and who signs in. Locally: the stack withUiStack started, and the dev person
 * the script names. On staging (OPS_USECASE_BASE_URL, set by `make usecase-test ENV=staging`): the staging origin, the
 * role's account from the same file the api layer's client() reads (docs/usecases/lib/ui_staging.py, which also applies
 * the deployed-host guard to this script), and a scratch prefix every name the script makes carries. `cleanUp()` deletes
 * what the prefix made in the roles team, or archives a workflow that has run, and prints the counts.
 */
export interface UiTarget {
  deployed: boolean;
  consoleUrl: string;
  agents: string;
  platform: string;
  files: string;
  team: string;
  email: string;
  password: string;
  prefix: string;
  /** `base` with the run's prefix on a deployed host (ids use `_`, labels a space), unchanged locally. */
  name(base: string, kind?: 'id' | 'label'): string;
  /** The role's session as the headers a call to the run's services carries. */
  headers(): Promise<Record<string, string>>;
  cleanUp(): void;
}

function pythonLib(args: string[]): string {
  return runShielded([...commandFor(ROOT, 'docs/usecases/lib/ui_staging.py', 'python'), ...args], ROOT);
}

export function uiTarget(role: string, local: { email: string; password: string; team?: string; consoleUrl?: string } ): UiTarget {
  const origin = process.env[BASE_URL_VAR]?.replace(/\/+$/, '');
  const signIn = (platform: string, email: string, password: string) => async () => {
    const res = await fetch(`${platform}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password }) });
    const token = ((await res.json()) as { data?: { token?: string } }).data?.token;
    if (!res.ok || !token) throw new Error(`setup: ${role} cannot sign in (${res.status})`);
    return token;
  };
  if (!origin) {
    const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
    const team = local.team ?? 'team_ops';
    const token = signIn(platform, local.email, local.password);
    return {
      deployed: false, consoleUrl: local.consoleUrl ?? `http://localhost:${CONSOLE_PORT}`, agents: `http://127.0.0.1:${AGENTS_PORT}`, platform, files: `http://127.0.0.1:${FILES_PORT}`, team,
      email: local.email, password: local.password, prefix: '', name: (base) => base, cleanUp: () => undefined,
      headers: async () => ({ Authorization: `Bearer ${await token()}`, 'X-Team-Id': team, 'Content-Type': 'application/json' }),
    };
  }
  // The prefix comes from the Python harness (run_prefix), the same rule its sweep checks before deleting anything.
  const account = JSON.parse(pythonLib(['account', process.argv[1] ?? '', role])) as { email: string; password: string; team: string; prefix: string };
  const prefix = account.prefix;
  // Said at the start: a run that is killed outright leaves its rows under this name.
  console.log(`everything this run makes is named ${prefix}`);
  const platform = `${origin}/api/platform`;
  const token = signIn(platform, account.email, account.password);
  return {
    deployed: true, consoleUrl: origin, agents: `${origin}/api/agents`, platform, files: `${origin}/api/files`, team: account.team,
    email: account.email, password: account.password, prefix,
    name: (base, kind = 'id') => `${prefix}${kind === 'id' ? '_' : ' '}${base}`,
    headers: async () => ({ Authorization: `Bearer ${await token()}`, 'X-Team-Id': account.team, 'Content-Type': 'application/json' }),
    cleanUp: () => console.log(pythonLib(['sweep', prefix]).trimEnd()),
  };
}

export function withUiStack<T>(body: (consoleUrl: string, stack: Stack) => Promise<T>, given: StackOptions = {}): Promise<T> {
  // A kept run that a person stopped ends here, once this stack is down (watch.ts).
  return endingOnStop(async () => {
    const undo = ownConnectionPerCall();
    try {
      return await uiStack(body, given);
    } finally {
      undo();
    }
  });
}

async function uiStack<T>(body: (consoleUrl: string, stack: Stack) => Promise<T>, given: StackOptions): Promise<T> {
  // On staging nothing is started: the console is the deployed one, and the script signs in as a role account (uiTarget).
  if (process.env[BASE_URL_VAR]) {
    pythonLib(['guard', process.argv[1] ?? '']);
    const origin = process.env[BASE_URL_VAR].replace(/\/+$/, '');
    return unwindingOnStop(() => body(origin, { startWorker: async () => ({ stop: async () => undefined }), crashAgents: async () => undefined } as unknown as Stack));
  }
  const { options, signedInAs } = resolveStack(given);
  let forgetSignIn: (() => void) | undefined;
  const stackStart = Date.now();
  const env = stackEnv(process.env);
  const consoleUrl = `http://localhost:${CONSOLE_PORT}`;
  const runDb = pgUrl(DB);
  let fakeOpenAi: ChildProcess | undefined;
  let modelsProc: ChildProcess | undefined;
  const modelsRoute: Record<string, string> = {};
  if (options.demo) {
    // Turns run through models-service on the fake OpenAI, so the agents service needs both before it starts. The
    // run's database is created by the agents service's migrate step; models-service adds its own chain beside it.
    const agentsDir = join(ROOT, 'services/agents-service');
    await runToEnd('agents-migrate', ['uv', 'run', 'python', 'scripts/scripted_server.py', '--port', '0', '--db', DB, '--migrate-only'], agentsDir, env);
    fakeOpenAi = await serve('fake-openai', FAKE_OPENAI_PORT, ['uv', 'run', '--project', '..', 'python', '-m', 'fake_openai', resolve(ROOT, options.fakeModelRules ?? DEMO_RULES)], join(ROOT, 'services/models-service/scripts'), stackEnv(process.env, { FAKE_OPENAI_PORT: String(FAKE_OPENAI_PORT), FAKE_OPENAI_API_KEY: FAKE_OPENAI_KEY }), `http://127.0.0.1:${FAKE_OPENAI_PORT}/v1/models`, 60_000);
    const modelsDir = join(ROOT, 'services/models-service');
    const modelsEnv = stackEnv(process.env, {
      OPS_DATABASE_URL: runDb,
      OPS_MODELS_PORT: String(MODELS_PORT),
      OPS_MODELS_FAKE_OPENAI_URL: `http://127.0.0.1:${FAKE_OPENAI_PORT}/v1`,
      // The console calls its provider key routes (Settings > Model providers) as the signed-in account admin.
      OPS_CORS_ORIGINS: JSON.stringify([consoleUrl]),
      ...(options.platform ? { OPS_AUTH_MODE: 'platform', OPS_PLATFORM_URL: `http://127.0.0.1:${PLATFORM_PORT}`, OPS_PLATFORM_INTERNAL_PORT: String(PLATFORM_INTERNAL_PORT), OPS_PLATFORM_INTERNAL_URL: `http://127.0.0.1:${PLATFORM_INTERNAL_PORT}` } : {}),
      ...options.modelsEnv,
    });
    await runToEnd('models-migrate', ['uv', 'run', 'alembic', 'upgrade', 'head'], modelsDir, modelsEnv);
    modelsProc = await serve('models', MODELS_PORT, ['uv', 'run', 'python', '-m', 'ops_models'], modelsDir, modelsEnv, `http://127.0.0.1:${MODELS_PORT}/health`, 90_000);
    // models-service's dev seed: agents-service's own key.
    Object.assign(modelsRoute, { OPS_MODELS_URL: `http://127.0.0.1:${MODELS_PORT}`, OPS_MODELS_KEY: 'mk_dev_agents' });
    // The demo's agents (ag_advisor, ag_policy, ag_levy beside the fixtures'), as the shared stack seeds them.
    modelsRoute.OPS_AGENTS_SEED_FILE = 'seed/chat_agents.json';
  }
  let agentsEnv: NodeJS.ProcessEnv = {};
  const startAgents = () => serve(
    'agents',
    AGENTS_PORT,
    [
      'uv', 'run', 'python', 'scripts/scripted_server.py', '--port', String(AGENTS_PORT), '--db', DB, '--cors', consoleUrl,
      // Agents take their tools from tools-service's registry; tools-service starts below, and is asked on first use.
      ...(options.tools?.gateway ? ['--gateway-url', `http://127.0.0.1:${TOOLS_PORT}`] : []),
    ],
    join(ROOT, 'services/agents-service'),
    // Under platform sign-in the agents service verifies the console's tokens against platform-service (started
    // below on known ports; its key set is read on first use), so dev headers no longer work there.
    (agentsEnv = stackEnv(process.env, {
      ...(options.platform ? { OPS_AUTH_MODE: 'platform', OPS_PLATFORM_URL: `http://127.0.0.1:${PLATFORM_PORT}`, OPS_PLATFORM_INTERNAL_PORT: String(PLATFORM_INTERNAL_PORT), OPS_PLATFORM_INTERNAL_URL: `http://127.0.0.1:${PLATFORM_INTERNAL_PORT}` } : {}),
      // kb-service starts below on its known port; agents ask it on first use. Without it agents that hold knowledge
      // bases are refused, so every ui stack has one.
      OPS_KB_URL: `http://127.0.0.1:${KB_PORT}`,
      // Tool module reviews decided in Reviews are applied in tools-service, with or without a gateway.
      OPS_TOOLS_URL: `http://127.0.0.1:${TOOLS_PORT}`,
      // documents-service starts below; a workflow save pins its document types there and a worker's Extract from
      // file step reads through it. Workers inherit this environment.
      OPS_DOCUMENTS_URL: `http://127.0.0.1:${DOCUMENTS_PORT}`,
      // A test email or a set-aside email's Run again stores the email's files in Files from the API process itself.
      OPS_FILES_URL: `http://127.0.0.1:${FILES_PORT}`,
      ...modelsRoute,
      // The embed app's origin is configuration: agents-service trusts no request header to name it.
      // The console's origin too: a preview session is minted for the console's own frame.
      ...(options.embed
        ? { OPS_EMBED_ORIGINS: JSON.stringify([`http://localhost:${EMBED_PORT}`]), OPS_CONSOLE_URL: consoleUrl }
        : {}),
      ...options.agentsEnv,
    })),
    `http://127.0.0.1:${AGENTS_PORT}/health`,
    90_000,
  );
  let agents = await startAgents();
  let consoleProc: ChildProcess | undefined;
  let embedProc: ChildProcess | undefined;
  let embedTsconfig: string | undefined;
  let committedTsconfig: string | undefined;
  let platformProc: ChildProcess | undefined;
  let idpProc: ChildProcess | undefined;
  let unsignFetches: (() => void) | undefined;
  let toolsProc: ChildProcess | undefined;
  let runnerProc: ChildProcess | undefined;
  let kbProc: ChildProcess | undefined;
  let filesProc: ChildProcess | undefined;
  let documentsProc: ChildProcess | undefined;
  const filesDir = mkdtempSync(join(tmpdir(), 'usecase-files-'));
  let bankProc: ChildProcess | undefined;
  let opa: { url: string; stop: () => void } | undefined;
  const workers: ChildProcess[] = [];
  const stack: Stack = {
    crashAgents: async (downMs) => {
      signalGroup(agents.pid!, 'SIGKILL');
      await new Promise((r) => setTimeout(r, downMs));
      agents = await startAgents();
    },
    startWorker: async (extra = {}) => {
      mkdirSync(LOG_DIR, { recursive: true });
      const logPath = join(LOG_DIR, `worker-${AGENTS_PORT}-${workers.length + 1}.log`);
      const log = openSync(logPath, 'a');
      const env = {
        ...agentsEnv,
        OPS_DATABASE_URL: pgUrl(DB),
        OPS_ENGINE_POLL_SECONDS: '0.2',
        // The stack's files-service: the Email received trigger stores attachments there, and without it (or the
        // gateway) the worker leaves mailboxes unread.
        OPS_FILES_URL: `http://127.0.0.1:${FILES_PORT}`,
        ...(options.tools?.gateway ? { OPS_GATEWAY_URL: `http://127.0.0.1:${TOOLS_PORT}` } : {}),
        ...extra,
      };
      const start = readFileSync(logPath, 'utf8').length;
      const child = track(spawn('uv', ['run', 'python', '-m', 'ops_agents.api.worker'], { cwd: join(ROOT, 'services/agents-service'), env, stdio: ['ignore', log, log], detached: true }));
      workers.push(child);
      const exited = new Promise<number | null>((done) => child.on('exit', (code) => done(code)));
      for (let i = 0; i < 240 && !readFileSync(logPath, 'utf8').slice(start).includes('engine_worker_started'); i++) {
        if (child.exitCode !== null) throw new Error(`worker exited with ${child.exitCode} before it started; see ${logPath}`);
        await new Promise((r) => setTimeout(r, 250));
      }
      return {
        exited,
        stop: async () => {
          stop(child);
          await Promise.race([exited, new Promise((r) => setTimeout(r, 10_000))]);
        },
      };
    },
  };
  try {
    const signIn: Record<string, string> = {};
    const toolsUrl: Record<string, string> = {};
    // tools-service and platform-service start while files, documents and kb do: they share the run's database but not
    // tables, and nothing below reads them until the seeds. A rejection is held until `await edge`.
    const edge = (async () => {
    if (options.tools) {
      const toolsDir = join(ROOT, 'services/tools-service');
      const bankSettings: Record<string, string> = {};
      if (options.tools.bank) {
        // The demo's bank is the core-banking system (customers, accounts, holds); the default is the Statements API.
        const bank = await startBank(options.demo || options.tools.bank === 'core' ? 'core' : 'statements');
        bankProc = bank.child;
        Object.assign(bankSettings, bank.info.settings);
        const dialled = (JSON.parse(bank.info.settings.OPS_EGRESS_RESOLVE ?? '{}') as Record<string, string>)[bank.info.host];
        stack.bank = {
          host: bank.info.host,
          range: bank.info.range,
          url: `https://${dialled ?? bank.info.host}`,
          ca: bank.info.settings.OPS_EGRESS_CA_FILE ?? '',
          ...(bank.info.mtlsHost ? { mtlsHost: bank.info.mtlsHost, mtls: bank.info.mtls } : {}),
        };
      }
      if (options.tools.mail) {
        const here = privateAddress();
        const resolve = JSON.parse(bankSettings.OPS_EGRESS_RESOLVE ?? '{}') as Record<string, string>;
        resolve['mail.harborpine.test'] = `${here}:${sidePort('greenmail-imap')}`;
        resolve['smtp.harborpine.test'] = `${here}:${sidePort('mailpit-smtp')}`;
        bankSettings.OPS_EGRESS_RESOLVE = JSON.stringify(resolve);
        stack.mail = { imapHost: 'mail.harborpine.test', smtpHost: 'smtp.harborpine.test', range: `${here}/32` };
      }
      opa = await startOpa();
      const toolsEnv = stackEnv(process.env, {
        OPS_DATABASE_URL: pgUrl(DB),
        OPS_GATEWAY_PORT: String(TOOLS_PORT),
        OPS_OPA_URL: opa.url,
        OPS_CORS_ORIGINS: JSON.stringify([consoleUrl]),
        // Workflow approvals name agents-service's workflows; without this tools-service would ask the dev port.
        OPS_AGENTS_URL: `http://127.0.0.1:${AGENTS_PORT}`,
        // The read_file and read_document tools read the team's files through documents-service.
        OPS_FILES_URL: `http://127.0.0.1:${FILES_PORT}`,
        OPS_DOCUMENTS_URL: `http://127.0.0.1:${DOCUMENTS_PORT}`,
        // An app's resources list the knowledge sources the team made from a plugin, from this run's kb-service.
        OPS_KB_URL: `http://127.0.0.1:${KB_PORT}`,
        // send_reply sends through the provider settings pick and fails with none: the dev fake writes each
        // mail to this run's folder.
        OPS_MAIL_PROVIDER: 'fake',
        OPS_MAIL_FROM: 'ops@harborpine.example',
        OPS_MAIL_FAKE_OUT_DIR: mkdtempSync(join(tmpdir(), 'usecase-mail-out-')),
        // Under platform sign-in tools-service verifies the console's tokens too, so people are told apart by role.
        ...(options.platform ? { OPS_AUTH_MODE: 'platform', OPS_PLATFORM_URL: `http://127.0.0.1:${PLATFORM_PORT}`, OPS_PLATFORM_INTERNAL_PORT: String(PLATFORM_INTERNAL_PORT), OPS_PLATFORM_INTERNAL_URL: `http://127.0.0.1:${PLATFORM_INTERNAL_PORT}` } : {}),
        // Connect links and the sign-in's return page are the run's console.
        OPS_CONSOLE_URL: consoleUrl,
        ...bankSettings,
        ...(options.tools.runner ? { OPS_RUNNER_URL: `http://127.0.0.1:${RUNNER_PORT}` } : {}),
        ...withBank(bankSettings, options.tools.env ?? {}),
      });
      if (options.tools.runner) {
        // The runner calls back to this run's tools-service for each bound call; the pinned Python build is fetched once.
        const runnerDir = join(ROOT, 'services/runner-service');
        const runnerEnv = stackEnv(process.env, { OPS_RUNNER_PORT: String(RUNNER_PORT), OPS_TOOLS_URL: `http://127.0.0.1:${TOOLS_PORT}` });
        await runToEnd('runner-fetch', ['uv', 'run', 'python', '-m', 'ops_runner.fetch'], runnerDir, runnerEnv);
        runnerProc = await serve('runner', RUNNER_PORT, ['uv', 'run', 'python', '-m', 'ops_runner'], runnerDir, runnerEnv, `http://127.0.0.1:${RUNNER_PORT}/health`, 90_000);
      }
      await runToEnd('tools-migrate', ['uv', 'run', 'alembic', 'upgrade', 'head'], toolsDir, toolsEnv);
      toolsProc = await serve('tools', TOOLS_PORT, ['uv', 'run', 'python', '-m', 'ops_tools'], toolsDir, toolsEnv, `http://127.0.0.1:${TOOLS_PORT}/health`, 90_000);
      toolsUrl.NEXT_PUBLIC_OPS_TOOLS_API_URL = `http://127.0.0.1:${TOOLS_PORT}`;
    }
    if (options.platform && options.signIn) {
      // The fake DNS answers on the same port number over UDP, so a domain's TXT record can be proven.
      idpProc = await serve('fake-idp', IDP_PORT, ['uv', 'run', 'python', '-m', 'ops_signin.fake_idp', '--port', String(IDP_PORT), '--dns-port', String(IDP_PORT), '--base', `http://127.0.0.1:${IDP_PORT}`], ROOT, env, `http://127.0.0.1:${IDP_PORT}/health`, 60_000);
      stack.idpUrl = `http://127.0.0.1:${IDP_PORT}`;
      stack.mailDir = mkdtempSync(join(tmpdir(), 'usecase-mail-'));
    }
    if (options.platform) {
      const platformDir = join(ROOT, 'services/platform-service');
      // The agents service created the run's database on start; platform-service adds its own tables beside them.
      const platformEnv = stackEnv(process.env, {
        OPS_DATABASE_URL: pgUrl(DB),
        OPS_PLATFORM_PORT: String(PLATFORM_PORT),
        OPS_PLATFORM_INTERNAL_PORT: String(PLATFORM_INTERNAL_PORT),
        // The seed's own roles: use cases check what a builder or viewer may not do, so nobody is Admin everywhere.
        OPS_SEED_EVERYONE_ADMIN: 'false',
        OPS_CORS_ORIGINS: JSON.stringify([consoleUrl]),
        // What still runs in a team, read before a team is deleted or the workspace closed.
        OPS_AGENTS_URL: `http://127.0.0.1:${AGENTS_PORT}`,
        // The risk area's projects and Policy library are knowledge bases; with risk_source stored, platform-service
        // refuses to start without it. The Jobs page also lists documents-service's jobs, under the same rule.
        OPS_KB_URL: `http://127.0.0.1:${KB_PORT}`,
        OPS_DOCUMENTS_URL: `http://127.0.0.1:${DOCUMENTS_PORT}`,
        ...(stack.mailDir
          ? {
              OPS_PLATFORM_PUBLIC_URL: `http://127.0.0.1:${PLATFORM_PORT}`,
              OPS_CONSOLE_URL: consoleUrl,
              OPS_SIGNIN_DNS_SERVERS: JSON.stringify([`127.0.0.1:${IDP_PORT}`]),
              // The fake provider serves plain http on loopback; provider fetches otherwise refuse all but public https.
              OPS_SIGNIN_FETCH_LOCAL: 'true',
              OPS_MAIL_PROVIDER: 'fake',
              OPS_MAIL_FROM: 'ops@harborpine.example',
              OPS_MAIL_FAKE_OUT_DIR: stack.mailDir,
            }
          : {}),
        ...options.platformEnv,
      });
      await runToEnd('platform-migrate', ['uv', 'run', 'alembic', 'upgrade', 'head'], platformDir, platformEnv);
      // Dev mode seeds on start. The public app has no /health; the key set answers once it serves.
      platformProc = await serve('platform', PLATFORM_PORT, ['uv', 'run', 'python', '-m', 'ops_platform'], platformDir, platformEnv, `http://127.0.0.1:${PLATFORM_PORT}/.well-known/jwks.json`, 90_000);
      if (stack.mailDir) {
        // The OIDC client secret the sign-in use cases name, saved by the seed's Security admin as the workspace's own.
        const sam = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: SAM, password: DEMO_PASSWORD }) });
        const token = ((await sam.json()) as { data: { token: string } }).data.token;
        const saved = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/settings/sign-in/secrets/${SIGNIN_SECRET}`, { method: 'PUT', headers: { Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_security', 'Content-Type': 'application/json' }, body: JSON.stringify({ value: 'uc-oidc-secret' }) });
        if (saved.status !== 200) throw new Error(`sign-in secret ${SIGNIN_SECRET}: ${saved.status} ${await saved.text()}`);
      }
      Object.assign(signIn, { NEXT_PUBLIC_AUTH_PROVIDER: 'platform', NEXT_PUBLIC_OPS_PLATFORM_API_URL: `http://127.0.0.1:${PLATFORM_PORT}` });
    }
    })();
    edge.catch(() => undefined);
    // files-service on the run's database: kb-service stores every upload there, as on the shared stack.
    // Scanning is off unless OPS_USECASE_FILES_SCANNING=eicar runs files-service's test scanner on each upload.
    const auth: Record<string, string> = options.platform ? { OPS_AUTH_MODE: 'platform', OPS_PLATFORM_URL: `http://127.0.0.1:${PLATFORM_PORT}`, OPS_PLATFORM_INTERNAL_PORT: String(PLATFORM_INTERNAL_PORT), OPS_PLATFORM_INTERNAL_URL: `http://127.0.0.1:${PLATFORM_INTERNAL_PORT}` } : {};
    const filesSvcDir = join(ROOT, 'services/files-service');
    const filesEnv = stackEnv(process.env, {
      OPS_DATABASE_URL: pgUrl(DB),
      OPS_FILES_PORT: String(FILES_PORT),
      OPS_FILES_DIR: filesDir,
      OPS_FILES_SCANNING: process.env.OPS_USECASE_FILES_SCANNING || 'off',
      // Service events (file.deleted, file.read_requested) reach this run's agents-service.
      OPS_AGENTS_URL: `http://127.0.0.1:${AGENTS_PORT}`,
      // A watched folder's check reads its app through this run's tools-service; files-service exits at start without it.
      OPS_TOOLS_URL: `http://127.0.0.1:${TOOLS_PORT}`,
      // The console calls files-service for its Storage settings.
      OPS_CORS_ORIGINS: JSON.stringify([consoleUrl]),
      ...auth,
    });
    await runToEnd('files-migrate', ['uv', 'run', 'alembic', 'upgrade', 'head'], filesSvcDir, filesEnv);
    filesProc = await serve('files', FILES_PORT, ['uv', 'run', 'python', '-m', 'ops_files'], filesSvcDir, filesEnv, `http://127.0.0.1:${FILES_PORT}/health`, 90_000);
    // documents-service on the run's database, after files' chain (files_0006 drops the tables documents_0001 makes).
    const documentsDir = join(ROOT, 'services/documents-service');
    const documentsEnv = stackEnv(process.env, {
      OPS_DATABASE_URL: pgUrl(DB),
      OPS_DOCUMENTS_PORT: String(DOCUMENTS_PORT),
      OPS_FILES_URL: `http://127.0.0.1:${FILES_PORT}`,
      // A team's document type templates come from its plugins in tools-service.
      OPS_TOOLS_URL: `http://127.0.0.1:${TOOLS_PORT}`,
      // A type's delete asks this run's agents-service which workflows read the type.
      OPS_AGENTS_URL: `http://127.0.0.1:${AGENTS_PORT}`,
      // A finished reading reaches this run's kb-service, which indexes the items waiting on it.
      OPS_KB_URL: `http://127.0.0.1:${KB_PORT}`,
      OPS_CORS_ORIGINS: JSON.stringify([consoleUrl]),
      ...auth,
      // Extractions run on the run's models-service with documents-service's own dev key.
      ...(modelsRoute.OPS_MODELS_URL ? { OPS_MODELS_URL: modelsRoute.OPS_MODELS_URL, OPS_MODELS_KEY: 'mk_dev_extract' } : {}),
    });
    await runToEnd('documents-migrate', ['uv', 'run', 'alembic', 'upgrade', 'head'], documentsDir, documentsEnv);
    documentsProc = await serve('documents', DOCUMENTS_PORT, ['uv', 'run', 'python', '-m', 'ops_documents'], documentsDir, documentsEnv, `http://127.0.0.1:${DOCUMENTS_PORT}/health`, 90_000);
    // kb-service on the run's database, holding the agents fixtures' knowledge under the ids the seeded agents were
    // granted (docs/usecases/lib/seed_fixture_knowledge.py, through kb-service's API).
    const kbDir = join(ROOT, 'services/kb-service');
    const kbEnv = stackEnv(process.env, {
      OPS_DATABASE_URL: pgUrl(DB),
      OPS_KB_PORT: String(KB_PORT),
      OPS_FILES_URL: `http://127.0.0.1:${FILES_PORT}`,
      // Each file of a source is indexed from its reading in this run's documents-service.
      OPS_DOCUMENTS_URL: `http://127.0.0.1:${DOCUMENTS_PORT}`,
      // A knowledge base's "used by" comes from agents-service, on this run's port.
      OPS_AGENTS_URL: `http://127.0.0.1:${AGENTS_PORT}`,
      OPS_CORS_ORIGINS: JSON.stringify([consoleUrl]),
      ...(options.kbModels && modelsRoute.OPS_MODELS_URL ? { OPS_MODELS_URL: modelsRoute.OPS_MODELS_URL, OPS_MODELS_KEY: 'mk_dev_kb' } : {}),
      ...auth,
      ...options.kbEnv,
    });
    await runToEnd('kb-migrate', ['uv', 'run', 'alembic', 'upgrade', 'head'], kbDir, kbEnv);
    kbProc = await serve('kb', KB_PORT, ['uv', 'run', 'python', '-m', 'ops_kb'], kbDir, kbEnv, `http://127.0.0.1:${KB_PORT}/health`, 90_000);
    await edge;
    const seedArgs = ['--kb', `http://127.0.0.1:${KB_PORT}`, '--files', `http://127.0.0.1:${FILES_PORT}`, ...(options.platform ? ['--platform', `http://127.0.0.1:${PLATFORM_PORT}`] : [])];
    await runToEnd('kb-seed', ['uv', 'run', 'python', join(ROOT, 'docs/usecases/lib/seed_fixture_knowledge.py'), ...seedArgs], ROOT, env);
    // The demo's document types (levy_notice v1 and its samples), which the seeded levy workflows name.
    const typeArgs = options.platform ? ['--platform', `http://127.0.0.1:${PLATFORM_PORT}`] : ['--dev'];
    await runToEnd('document-types', ['uv', 'run', 'python', 'scripts/seed_document_types.py', '--documents', `http://127.0.0.1:${DOCUMENTS_PORT}`, '--files', `http://127.0.0.1:${FILES_PORT}`, ...typeArgs], documentsDir, stackEnv(process.env, { OPS_PLATFORM_DEMO_PASSWORD: DEMO_PASSWORD }));
    if (options.demo) {
      const demoEnv = stackEnv(process.env, { OPS_PLATFORM_DEMO_PASSWORD: DEMO_PASSWORD });
      // The Security admin allows the fake bank's host and the private range it serves on, as the demo's set-up does.
      const signIn = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: SAM, password: DEMO_PASSWORD }) });
      const admin = { Authorization: `Bearer ${((await signIn.json()) as { data: { token: string } }).data.token}`, 'Content-Type': 'application/json' };
      for (const [path, value] of [['hosts', stack.bank!.host], ['ranges', stack.bank!.range]] as const) {
        const r = await fetch(`http://127.0.0.1:${TOOLS_PORT}/v1/egress/${path}`, { method: 'POST', headers: admin, body: JSON.stringify({ value, note: 'demo stack' }) });
        // 200 is tools-service's answer when the value is allowed already (`changed: false`).
        if (![200, 201, 409].includes(r.status)) throw new Error(`egress ${path} ${value}: ${r.status} ${await r.text()}`);
      }
      // The bank reads first: the demo seed grants ag_advisor operations the reimport publishes.
      await runToEnd('demo-bank-module', ['uv', 'run', 'python', 'scripts/reimport_bank_module.py', '--tools', `http://127.0.0.1:${TOOLS_PORT}`, '--platform', `http://127.0.0.1:${PLATFORM_PORT}`, '--agents', `http://127.0.0.1:${AGENTS_PORT}`, '--as', JAMES, '--decide-as', NADIA], join(ROOT, 'services/tools-service'), demoEnv);
      await runToEnd('demo-knowledge', ['uv', 'run', 'python', 'scripts/seed_demo_knowledge.py', '--kb', `http://127.0.0.1:${KB_PORT}`, '--files', `http://127.0.0.1:${FILES_PORT}`, '--platform', `http://127.0.0.1:${PLATFORM_PORT}`, '--agents', `http://127.0.0.1:${AGENTS_PORT}`], kbDir, demoEnv);
      // The advisor's hardship skill (services/agents-service/seed/skills.json, pinnedBy ag_advisor) is not attached by
      // the seed on this stack: it opened a review the seed never retries. Attached here as the builder and decided by the approver.
      await attachSkillAndPublish('ag_advisor', 'sk_hardship_triage', await asRole('builder'), await asRole('approver'));
    }
    if (options.sampleTeam) {
      // The installer starts one dispute run and waits for it at its approval, which only a workflow worker carries it to.
      await stack.startWorker();
      // The installer exits with its FAIL count, so a partial install stops the run before its first step.
      const dir = mkdtempSync(join(tmpdir(), 'sample-team-'));
      const adminEnv = join(dir, 'admin.env');
      writeFileSync(adminEnv, `OPS_DEMO_ADMIN_EMAIL=${WANJIRU}\nOPS_DEMO_ADMIN_PASSWORD=${DEMO_PASSWORD}\nOPS_DEMO_PASSWORD=${DEMO_PASSWORD}\n`, { mode: 0o600 });
      const ports = {
        OPS_PLATFORM_PORT: PLATFORM_PORT, OPS_AGENTS_PORT: AGENTS_PORT, OPS_TOOLS_PORT: TOOLS_PORT, OPS_KB_PORT: KB_PORT,
        OPS_FILES_PORT: FILES_PORT, OPS_DOCUMENTS_PORT: DOCUMENTS_PORT, OPS_MODELS_PORT: MODELS_PORT, OPS_FAKE_OPENAI_PORT: FAKE_OPENAI_PORT,
      };
      try {
        await runToEnd('sample-team', ['uv', 'run', '--quiet', 'python', 'scripts/sample_team.py', 'install', '--origin', consoleUrl, '--admin-env', adminEnv, '--no-levy'], ROOT, stackEnv(process.env, Object.fromEntries(Object.entries(ports).map(([k, v]) => [k, String(v)]))));
      } finally {
        rmSync(dir, { recursive: true, force: true });
      }
    }
    committedTsconfig = readFileSync(join(ROOT, 'apps/console/tsconfig.json'), 'utf8');
    const publicEnv: Record<string, string> = {
      NEXT_PUBLIC_OPS_CHAT_API_URL: `http://127.0.0.1:${AGENTS_PORT}`,
      NEXT_PUBLIC_OPS_CASES_API_URL: `http://127.0.0.1:${AGENTS_PORT}`,
      NEXT_PUBLIC_OPS_REGISTRY_API_URL: `http://127.0.0.1:${AGENTS_PORT}`,
      ...signIn,
      ...toolsUrl,
      // The console appends /v1 itself.
      NEXT_PUBLIC_OPS_KNOWLEDGE_API_URL: `http://127.0.0.1:${KB_PORT}`,
      NEXT_PUBLIC_OPS_FILES_API_URL: `http://127.0.0.1:${FILES_PORT}`,
      NEXT_PUBLIC_OPS_DOCUMENTS_API_URL: `http://127.0.0.1:${DOCUMENTS_PORT}`,
      ...(modelsRoute.OPS_MODELS_URL ? { NEXT_PUBLIC_OPS_MODELS_API_URL: modelsRoute.OPS_MODELS_URL } : {}),
      // The embed app the console's Preview frame loads, when the stack starts one.
      ...(options.embed ? { NEXT_PUBLIC_OPS_EMBED_URL: `http://localhost:${EMBED_PORT}` } : {}),
      // A console switch the use case turns on (NEXT_PUBLIC_*); part of the build's key, so it gets its own build.
      ...options.consoleSwitches,
    };
    // Production build by default: built once per source hash and console switches, then a copy per run (console-build.ts).
    // OPS_USECASE_CONSOLE=dev keeps `next dev`, for a run that needs hot reload or a page the build omits.
    const dev = process.env.OPS_USECASE_CONSOLE === 'dev';
    let consoleArgv = ['pnpm', 'exec', 'next', 'dev', '-p', String(CONSOLE_PORT)];
    const consoleEnv: NodeJS.ProcessEnv = { ...env, ...publicEnv };
    forgetAgent(consoleEnv);
    if (dev) {
      writeRunTsconfig();
    } else {
      const build = await timed('console-build', ensureConsoleBuild(ROOT, publicEnv, env, LOG_DIR));
      materializeConsoleBuild(ROOT, build, CONSOLE_DIST_DIR, publicEnv);
      consoleArgv = ['pnpm', 'exec', 'next', 'start', '-p', String(CONSOLE_PORT)];
      // The dev-only pages (/dev, /preview) answer 404 on a production server unless this is set; no deployment sets it.
      Object.assign(consoleEnv, { OPS_ALLOW_PREVIEW_PAGES: '1', NODE_ENV: 'production' });
    }
    consoleProc = await serve(
      'console',
      CONSOLE_PORT,
      consoleArgv,
      join(ROOT, 'apps/console'),
      {
        ...consoleEnv,
        // Next locks its build directory and refuses a second server on it, so each run (its own console port) gets
        // its own, clear of `make up`'s console and of another session's run.
        OPS_CONSOLE_DIST_DIR: CONSOLE_DIST_DIR,
        OPS_CONSOLE_TSCONFIG: CONSOLE_TSCONFIG,
      },
      `${consoleUrl}/`,
      180_000,
    );
    if (options.embed) {
      embedTsconfig = readFileSync(join(ROOT, 'apps/embed/tsconfig.json'), 'utf8');
      writeRunTsconfig('apps/embed', EMBED_TSCONFIG);
      const embedUrl = `http://localhost:${EMBED_PORT}`;
      const embedEnv: NodeJS.ProcessEnv = {
        ...env,
        OPS_EMBED_AGENTS_URL: `http://127.0.0.1:${AGENTS_PORT}`,
        OPS_EMBED_DIST_DIR: EMBED_DIST_DIR,
        OPS_EMBED_TSCONFIG: EMBED_TSCONFIG,
        // The console may frame the embed page (frame-ancestors), for its Preview.
        OPS_CONSOLE_URL: consoleUrl,
      };
      forgetAgent(embedEnv);
      const built = options.embed === 'built';
      if (built) {
        Object.assign(embedEnv, { NODE_ENV: 'production' });
        // Built for each run: the address its `/v1` goes to is fixed in the build, and is the run's own.
        await runToEnd('embed-build', ['pnpm', 'exec', 'next', 'build'], join(ROOT, 'apps/embed'), embedEnv);
      }
      embedProc = await serve(
        'embed',
        EMBED_PORT,
        ['pnpm', 'exec', 'next', built ? 'start' : 'dev', '-p', String(EMBED_PORT)],
        join(ROOT, 'apps/embed'),
        embedEnv,
        // The loader route is the embed host's rewrite to agents-service, so it answers once both are up.
        `${embedUrl}/embed/v1.js`,
        180_000,
      );
      stack.embedUrl = embedUrl;
    }
    console.log(`TIME stack-ready ${((Date.now() - stackStart) / 1000).toFixed(1)}`);
    if (signedInAs) {
      signedInRole = signedInAs;
      unsignFetches = signBareFetches(signedInAs);
    }
    const kept = keepFrom(process.env);
    const links = () => {
      const cli = keptCommandLine();
      forgetSignIn = cli?.forget;
      return [`app: ${consoleUrl}`, ...(process.env[CHROME_URL_VAR] ? [`Chrome: ${process.env[CHROME_URL_VAR]}`] : []), ...(cli ? [cli.line] : [])];
    };
    return await keeping(
      (defer) => {
        deferClose = kept.keep ? defer : undefined;
        return timed('body', body(consoleUrl, stack));
      },
      { ...kept, signals: process, say: console.log, links },
    );
  } finally {
    forgetSignIn?.();
    deferClose = undefined;
    signedInRole = null;
    unsignFetches?.();
    for (const w of workers) if (w.exitCode === null) stop(w);
    await clearEmbed(embedProc, embedTsconfig);
    if (consoleProc) {
      // The Next server (a child of pnpm) writes its build directory until it exits, after pnpm does; removing the
      // directory sooner leaves it recreated. It holds the console port until then.
      stop(consoleProc);
      for (let i = 0; i < 40 && (await portBusy(CONSOLE_PORT)); i++) await new Promise((r) => setTimeout(r, 250));
      await new Promise((r) => setTimeout(r, 500));
    }
    // Next writes its build directory's type globs into the tsconfig it reads. The run hands it its own, so a change to
    // the committed file means that broke, and the shared tree would carry the diff into someone's commit.
    if (committedTsconfig !== undefined) {
      const after = readFileSync(join(ROOT, 'apps/console/tsconfig.json'), 'utf8');
      houseCheck('apps/console/tsconfig.json is as the run found it', after === committedTsconfig, 'the console server wrote into the committed tsconfig');
    }
    // Cleanup never fails a run: a straggling write can still race the delete, which then leaves the folder behind.
    try {
      rmSync(join(ROOT, 'apps/console', CONSOLE_DIST_DIR), { recursive: true, force: true, maxRetries: 5, retryDelay: 300 });
      rmSync(join(ROOT, 'apps/console', CONSOLE_TSCONFIG), { force: true });
    } catch {
      // left for the next run's cleanup or a manual remove
    }
    if (platformProc) stop(platformProc);
    if (idpProc) stop(idpProc);
    if (stack.mailDir) rmSync(stack.mailDir, { recursive: true, force: true });
    if (toolsProc) stop(toolsProc);
    if (runnerProc) stop(runnerProc);
    if (kbProc) stop(kbProc);
    if (documentsProc) stop(documentsProc);
    if (filesProc) stop(filesProc);
    rmSync(filesDir, { recursive: true, force: true });
    opa?.stop();
    if (bankProc) {
      bankProc.stdin?.end();
      stop(bankProc);
    }
    stop(agents);
    if (modelsProc) stop(modelsProc);
    if (fakeOpenAi) stop(fakeOpenAi);
    // A wrapper that ignores SIGTERM (pnpm) outlives the stop above; what is still running after a grace is killed.
    await settle(10_000);
  }
}
