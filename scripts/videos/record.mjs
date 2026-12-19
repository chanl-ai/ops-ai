#!/usr/bin/env node
// Records one video of a story on the console: what a person would do, with captions and outlines drawn over it.
//   node scripts/videos/record.mjs <story> --video N [--seed FILE] [--out DIR] [--origin URL] [--brand FILE] [--headed]
//   node scripts/videos/record.mjs --self-test
//   node scripts/videos/record.mjs --check-brand FILE     refuse a brand file that is missing or wrong, naming its path
// The steps come from `story.py plan`, so the recorder, the rehearsal and the check read one expansion of the story.
// The person signs in where nothing records, and that session seeds the recorded context. The steps before the mark run
// quietly (no captions, outlines or typing delay) so a video opens where the one before it ended; the mp4 starts at the
// mark. Output: <out>/<n>-<name>.{webm,mp4}, and under <out>/<n>-<name>.frames/ a screenshot at each caption and the
// page text after every filmed step, which check_video.py scans. While filming it also collects findings (console and
// page errors, failed requests, what probes.mjs reads off the page after each step, steps over 5 s with nothing on
// screen showing progress) with their time in the video, in <out>/<n>-<name>.findings.json; findings.py judges them.
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

if (process.argv.includes('--self-test')) {
  const { selfTest } = await import('./tests/self_test.mjs');
  process.exit(await selfTest());
}

// Checks a brand file and exits, so a take refuses a bad BRAND before it cleans the team or signs anyone in.
const checkAt = process.argv.indexOf('--check-brand');
if (checkAt !== -1) {
  const { loadBrand } = await import('./overlay.mjs');
  try {
    const checked = loadBrand(resolve(process.argv[checkAt + 1] ?? ''));
    console.log(`brand ${checked.file}: ${checked.productName}, ${checked.companyName}`);
    process.exit(0);
  } catch (e) {
    console.log(String(e?.message ?? e));
    process.exit(1);
  }
}

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, '../..');
const SIZE = { width: 1440, height: 900 };

// ---- arguments -------------------------------------------------------------------------------------------------
const args = process.argv.slice(2);
const flag = (name, fallback) => {
  const i = args.indexOf(name);
  if (i === -1) return fallback;
  const value = args[i + 1];
  args.splice(i, 2);
  return value;
};
const headed = args.includes('--headed') && (args.splice(args.indexOf('--headed'), 1), true);
// --plain films the console alone: no caption, outline or corner logo over it.
const plainTake = args.includes('--plain') && (args.splice(args.indexOf('--plain'), 1), true);
const videoNo = Number(flag('--video'));
const seedFlag = flag('--seed');
const outFlag = flag('--out');
const originFlag = flag('--origin');
const brandFlag = flag('--brand');
const storyArg = args[0];
if (!storyArg || !Number.isInteger(videoNo)) {
  console.error('usage: node scripts/videos/record.mjs <story> --video N [--seed FILE] [--out DIR] [--origin URL] [--brand FILE] [--headed]');
  process.exit(2);
}

const runDir = process.env.VIDEO_RUN_DIR ?? join(ROOT, '.run', 'videos');
// VIDEO_PY is a command (`uv run --quiet python` under make), so the shell splits it.
const plan = JSON.parse(execFileSync('sh', ['-c', '${VIDEO_PY:-python3} "$@"', 'sh', join(HERE, 'story.py'), 'plan', storyArg, String(videoNo)], { encoding: 'utf8' }));
const seedFile = seedFlag ?? join(runDir, 'seeds', `${plan.teamFile}.json`);
if (!existsSync(seedFile)) {
  console.log(`FAIL setup: no ${seedFile}; run make video-seed first`);
  process.exit(1);
}
const seed = JSON.parse(readFileSync(seedFile, 'utf8'));
const person = (who) => seed.people[who] ?? { email: who };
const email = person(plan.as).email;
const team = seed.team.id;
const origin = (originFlag ?? seed.origin).replace(/\/$/, '');
const password = process.env.OPS_PLATFORM_DEMO_PASSWORD || 'northfield-demo';
const stem = `${plan.n}-${plan.name}`;
const out = resolve(outFlag ?? join(runDir, plan.series));
const frames = join(out, `${stem}.frames`);
const videoDir = join(out, `${stem}.recording`);
const between = plan.betweenSteps ?? 350;
const slowMo = Number(process.env.VIDEO_SLOWMO ?? 60);

// The harness reads its ports when it loads, so they are set first: the stack's agents and platform services.
process.env.OPS_USECASE_AGENTS_PORT ??= process.env.OPS_AGENTS_PORT ?? '8700';
process.env.OPS_USECASE_PLATFORM_PORT ??= process.env.OPS_PLATFORM_PORT ?? '8710';
const { chromium, approvePublishRequest } = await import('@ops-ai/usecase-runner/harness');
const { frameOf, unframe, showCaption, hideCaption, loadBrand, useBrand, brandPage, usePlain, appBrandCss, installAppBrand } = await import('./overlay.mjs');
usePlain(plainTake);
const { pageFindings, feedbackVisible, SLOW_MS } = await import('./probes.mjs');
// With no --brand the overlay draws as it always has.
let brand = null;
if (brandFlag) {
  try {
    brand = loadBrand(resolve(brandFlag));
  } catch (e) {
    console.log(String(e?.message ?? e));
    process.exit(1);
  }
  useBrand(brand);
}

for (const dir of [frames, videoDir]) rmSync(dir, { recursive: true, force: true });
for (const ext of ['webm', 'mp4', 'findings.json', 'findings.md', 'take.json']) rmSync(join(out, `${stem}.${ext}`), { force: true });
mkdirSync(frames, { recursive: true });

// ---- targets ---------------------------------------------------------------------------------------------------
// A string written /like this/ is a pattern, since YAML has no regular expression literal.
const pattern = (v) => {
  const m = typeof v === 'string' ? /^\/(.*)\/([a-z]*)$/.exec(v) : null;
  return m ? new RegExp(m[1], m[2]) : v;
};
const vars = {};
const sub = (s) => (typeof s === 'string' ? s.replace(/\$\{(\w+)\}/g, (_, k) => vars[k] ?? '') : s);

function locate(page, step) {
  const scope = step.within ? locate(page, step.within) : page;
  let loc;
  if (step.testid) loc = scope.getByTestId(sub(step.testid));
  else if (step.role) loc = scope.getByRole(step.role, step.name !== undefined ? { name: pattern(sub(step.name)), exact: step.exact } : {});
  else if (step.label) loc = scope.getByLabel(pattern(sub(step.label)), { exact: step.exact });
  else if (step.text) loc = scope.getByText(pattern(sub(step.text)), { exact: step.exact });
  else if (step.css) loc = scope.locator(sub(step.css));
  else throw new Error('no target: give testid, role (and name), label, text or css');
  if (step.hasText !== undefined) loc = loc.filter({ hasText: pattern(step.hasText) });
  return step.nth !== undefined ? loc.nth(step.nth) : loc.first();
}
const targeted = (s) => Boolean(s.testid || s.role || s.label || s.text || s.css);

const describe = (s) => {
  const target = s.testid ? `testid=${s.testid}` : s.role ? `role=${s.role}${s.name ? ` name=${s.name}` : ''}` : s.label ? `label=${s.label}` : s.css ? `css=${s.css}` : s.text && s.kind !== 'caption' ? `text=${s.text}` : '';
  const shown = s.kind === 'type' || s.kind === 'fill' ? JSON.stringify(String(s.value).slice(0, 24)) : s.kind === 'caption' ? JSON.stringify(String(s.text).slice(0, 40)) : s.url ?? '';
  return [s.kind, target, shown].filter(Boolean).join(' ');
};

// ---- the stack's own routes, for the one step a viewer is not shown: a second person approving ---------------------
async function approve(step) {
  const who = person(step.as ?? 'publisher');
  const platform = `http://127.0.0.1:${process.env.OPS_USECASE_PLATFORM_PORT}`;
  const agents = `http://127.0.0.1:${process.env.OPS_USECASE_AGENTS_PORT}`;
  const signed = await fetch(`${platform}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: who.email, password }) });
  if (!signed.ok) throw new Error(`${who.email} could not sign in to approve: ${signed.status}`);
  const headers = { Authorization: `Bearer ${(await signed.json()).data.token}`, 'X-Team-Id': team };
  const agent = sub(step.agent);
  let review;
  for (let i = 0; i < 30 && !review; i++) {
    const listed = await fetch(`${agents}/reviews?pageSize=50&kind=agent_publish&status=pending`, { headers });
    const rows = listed.ok ? ((await listed.json()).data?.data ?? []) : [];
    review = rows.find((r) => r.agentPublish?.agentId === agent);
    if (!review) await new Promise((r) => setTimeout(r, 1000));
  }
  if (!review) throw new Error(`no pending publish request for ${agent}`);
  await approvePublishRequest({ id: review.id, status: review.status }, headers);
}

// ---- steps -----------------------------------------------------------------------------------------------------
let caption = null;
let shots = 0;
let started = 0;
let filming = false;

// Findings, each reported once with how many times it came up. The mp4 starts 0.3 s before the mark, so a finding's
// time in the video is its time since the mark plus that.
const found = new Map();
const videoTime = () => (started ? Math.max(0, (Date.now() - started) / 1000 + 0.3) : 0);
function note(kind, severity, what, t = videoTime()) {
  if (!filming) return;
  const key = `${kind}|${what}`;
  const seen = found.get(key);
  if (seen) seen.count += 1;
  else found.set(key, { t: Number(t.toFixed(1)), kind, severity, what, count: 1 });
}
// Steps that wait on the app. A step that only waits for a caption, a hover or typing is slow on purpose.
const WAITS_ON_APP = new Set(['goto', 'click', 'wait', 'waitText', 'waitTestId', 'waitUrl', 'remember', 'approve']);

async function shot(page, label) {
  shots += 1;
  const n = String(shots).padStart(2, '0');
  await page.screenshot({ path: join(frames, `frame-${n}-${String(label).replace(/[^a-z0-9]+/gi, '-').toLowerCase().slice(0, 40)}.png`) }).catch(() => {});
}

async function run(page, step) {
  const t = step.timeout ?? 30_000;
  switch (step.kind) {
    case 'goto':
      await page.goto(origin + sub(step.url), { waitUntil: 'domcontentloaded', timeout: t * 2 });
      if (step.waitTestId) await page.getByTestId(sub(step.waitTestId)).first().waitFor({ timeout: t * 2 });
      if (caption) await showCaption(page, caption.text, caption.kicker);
      break;
    case 'click': {
      const loc = locate(page, step);
      await loc.waitFor({ timeout: t });
      if (step.highlight !== false) {
        const rect = await frameOf(page, loc);
        await page.mouse.move(rect.x + rect.width / 2, rect.y + rect.height / 2, { steps: 12 });
        await page.waitForTimeout(step.highlightMs ?? 650);
        await unframe(page);
      } else await loc.scrollIntoViewIfNeeded();
      await loc.click({ timeout: t, clickCount: step.clickCount ?? 1 });
      break;
    }
    case 'highlight': {
      const loc = locate(page, step);
      await loc.waitFor({ timeout: t });
      const rect = await frameOf(page, loc);
      await page.mouse.move(rect.x + rect.width / 2, rect.y + rect.height / 2, { steps: 12 });
      await page.waitForTimeout(step.ms ?? 1200);
      await unframe(page);
      break;
    }
    case 'hover': {
      const loc = locate(page, step);
      await loc.waitFor({ timeout: t });
      await loc.scrollIntoViewIfNeeded();
      const box = await loc.boundingBox();
      if (box) await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 15 });
      await loc.hover({ timeout: t });
      await page.waitForTimeout(step.ms ?? 2000);
      break;
    }
    case 'fill': {
      const loc = locate(page, step);
      await loc.waitFor({ timeout: t });
      await loc.fill(sub(step.value), { timeout: t });
      break;
    }
    case 'type': {
      const loc = locate(page, step);
      await loc.waitFor({ timeout: t });
      await loc.click({ timeout: t });
      if (step.clear !== false) await loc.fill('');
      await loc.pressSequentially(sub(step.value), { delay: step.delay ?? 55 });
      break;
    }
    case 'paste':
      // Plain text into the focused editor: a rich editor turns typed Markdown into lists.
      await page.evaluate((text) => {
        const data = new DataTransfer();
        data.setData('text/plain', text);
        document.activeElement?.dispatchEvent(new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
      }, sub(step.value));
      break;
    case 'press':
      if (targeted(step)) await locate(page, step).press(step.key, { timeout: t });
      else await page.keyboard.press(step.key);
      break;
    case 'wait':
      await locate(page, step).waitFor({ state: step.state ?? 'visible', timeout: t });
      break;
    case 'waitText':
      await page.getByText(pattern(sub(step.text)), { exact: step.exact }).first().waitFor({ timeout: t });
      break;
    case 'waitTestId':
      await page.getByTestId(sub(step.testid)).first().waitFor({ state: step.state ?? 'visible', timeout: t });
      break;
    case 'waitUrl':
      await page.waitForURL(new RegExp(sub(step.pattern)), { timeout: t });
      break;
    case 'remember': {
      // Keeps a capture group of the current address as ${key}, for the id of the agent just made.
      await page.waitForURL(new RegExp(step.pattern), { timeout: t });
      vars[step.key] = new RegExp(step.pattern).exec(page.url())[1];
      break;
    }
    case 'pause':
      await page.waitForTimeout(step.ms ?? 1000);
      break;
    case 'mark':
      started = Date.now();
      break;
    case 'caption':
      caption = { text: sub(step.text), kicker: step.kicker };
      await showCaption(page, caption.text, caption.kicker);
      await page.waitForTimeout(step.ms ?? 2200);
      if (step.frame !== false) await shot(page, step.text);
      if (!step.keep) {
        caption = null;
        await hideCaption(page);
      }
      break;
    case 'clearCaption':
      caption = null;
      await hideCaption(page);
      break;
    case 'screenshot':
      await shot(page, step.label ?? 'shot');
      break;
    case 'approve':
      await approve(step);
      break;
    default:
      throw new Error(`unknown step kind ${step.kind}`);
  }
  // A page load drops the overlay; the logo goes back on at once, not at the next caption.
  if (brand) await brandPage(page).catch(() => {});
  await page.waitForTimeout(step.after ?? between);
}

/** What the viewer could read after a step, for check_video.py. */
async function dumpText(page, name) {
  const text = await page.evaluate(() => document.body?.innerText ?? '').catch(() => '');
  writeFileSync(join(frames, `${name}.txt`), text);
}

// ---- the take --------------------------------------------------------------------------------------------------
const browser = await chromium.launch({ headless: !headed, slowMo });
let failed = null;
let context;
let recordedAt = 0;
let count = 0;
// The take's window, from before the sign-in (the token is issued there) to the last step: findings.py sets a team
// write that lands inside it against the 401s that follow.
const takeFrom = Date.now();
let takeTo = takeFrom;
try {
  // Sign in where nothing records; the session seeds the recorded context.
  const login = await browser.newContext({ viewport: SIZE });
  await login.addInitScript((t) => sessionStorage.setItem('ops-team', t), team);
  const lp = await login.newPage();
  await lp.goto(`${origin}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await lp.getByLabel('Work email').fill(email);
  await lp.getByLabel('Password').fill(password);
  await lp.getByTestId('login-submit').click();
  await lp.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  const state = await login.storageState();
  await login.close();

  context = await browser.newContext({ viewport: SIZE, storageState: state, recordVideo: { dir: videoDir, size: SIZE } });
  await context.addInitScript((t) => sessionStorage.setItem('ops-team', t), team);
  const brandCss = appBrandCss(brand);
  if (brandCss) await context.addInitScript(installAppBrand, brandCss);
  recordedAt = Date.now();
  const page = await context.newPage();
  const problem = (severity, line) => {
    console.log(`PROBLEM ${line}`);
    note('bug', severity, line);
  };
  page.on('pageerror', (e) => problem('high', `page error: ${e.message.slice(0, 200)}`));
  // The browser logs "Failed to load resource" for each failed request, which the response listener already names.
  page.on('console', (m) => m.type() === 'error' && !/^Failed to load resource/.test(m.text()) && problem('high', `console error: ${m.text().slice(0, 240)}`));
  page.on('response', (r) => r.status() >= 400 && problem(r.status() >= 500 ? 'high' : 'medium', `request failed: HTTP ${r.status()} ${r.request().method()} ${new URL(r.url()).pathname.slice(0, 160)}`));

  const steps = [
    ...(plan.start ? [{ kind: 'goto', ...plan.start, timeout: 60_000, after: 0 }] : []),
    ...plan.setup,
    { kind: 'pause', ms: 800 },
    { kind: 'mark' },
    { kind: 'pause', ms: 600 },
    ...plan.film,
  ];
  const markAt = steps.findIndex((s) => s.kind === 'mark');
  for (const [i, step] of steps.entries()) {
    const label = `step ${i + 1}/${steps.length} ${describe(step)}`;
    if (i === markAt) filming = true;
    // Past SLOW_MS a step needs something on screen that says the app is working; look once a second.
    const began = Date.now();
    const beganAt = videoTime();
    let quiet = false;
    const watch =
      filming && WAITS_ON_APP.has(step.kind)
        ? setInterval(async () => {
            if (!quiet && Date.now() - began >= SLOW_MS && !(await feedbackVisible(page))) quiet = true;
          }, 1000)
        : null;
    try {
      await run(page, step);
      clearInterval(watch);
      if (quiet) note('UX', 'medium', `${describe(step)} took ${((Date.now() - began) / 1000).toFixed(1)} s and nothing on screen showed progress`, beganAt + SLOW_MS / 1000);
      count += 1;
      if (filming) {
        await dumpText(page, `step-${String(i + 1).padStart(3, '0')}`);
        for (const f of await pageFindings(page)) note(f.kind, f.severity, f.what);
      }
      console.log(`ok   ${label}`);
    } catch (e) {
      clearInterval(watch);
      const msg = String(e?.message ?? e).split('\n')[0].slice(0, 240);
      if (step.optional) {
        console.log(`WARN ${label}: ${msg}`);
        continue;
      }
      failed = msg.startsWith('FAIL frame') ? `${msg} (${label})` : `FAIL ${label}: ${msg}`;
      await page.screenshot({ path: join(out, `${stem}.fail.png`) }).catch(() => {});
      break;
    }
  }
  if (!failed) {
    await shot(page, 'end');
    await dumpText(page, 'end');
    for (const f of await pageFindings(page)) note(f.kind, f.severity, f.what);
    await page.waitForTimeout(1500);
  }
} catch (e) {
  failed = failed ?? `FAIL setup: ${String(e?.message ?? e).split('\n')[0].slice(0, 240)}`;
} finally {
  // Closing the page makes the browser log errors of its own (sessionStorage after the context goes), which no viewer sees.
  filming = false;
  takeTo = Date.now();
  await context?.close().catch(() => {});
  await browser.close().catch(() => {});
}

// ---- the files -------------------------------------------------------------------------------------------------
const webms = existsSync(videoDir) ? readdirSync(videoDir).filter((f) => f.endsWith('.webm')) : [];
if (webms.length) {
  const webm = join(out, `${stem}.webm`);
  renameSync(join(videoDir, webms[0]), webm);
  rmSync(videoDir, { recursive: true, force: true });
  try {
    execFileSync('ffmpeg', ['-version'], { stdio: 'ignore' });
  } catch {
    console.log('FAIL ffmpeg is not installed; install it (brew install ffmpeg) to make the mp4');
    process.exit(1);
  }
  // The first page load is blank: the mp4 starts at the mark, less a moment so the page has drawn.
  const skip = started && recordedAt ? Math.max(0, (started - recordedAt) / 1000 - 0.3) : 0;
  const mp4 = join(out, `${stem}.mp4`);
  execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-ss', skip.toFixed(2), '-i', webm, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-preset', 'veryfast', '-crf', '22', '-movflags', '+faststart', mp4]);
  console.log(`video ${mp4}`);
}
// Written whatever the outcome, so a failed take still says what it saw. findings.py decides which ones fail the check.
const list = [...found.values()]
  .map(({ count, ...f }) => ({ ...f, what: count > 1 ? `${f.what} (x${count})` : f.what }))
  .sort((a, b) => a.t - b.t);
writeFileSync(join(out, `${stem}.findings.json`), `${JSON.stringify(list, null, 2)}\n`);
writeFileSync(join(out, `${stem}.take.json`), `${JSON.stringify({ from: takeFrom, mark: started || recordedAt || takeFrom, to: takeTo })}\n`);
if (failed) {
  console.log(failed);
  process.exit(1);
}
console.log(`PASS ${plan.title} (${count} steps) -> ${join(out, `${stem}.mp4`)}`);
