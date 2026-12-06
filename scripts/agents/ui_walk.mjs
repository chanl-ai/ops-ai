#!/usr/bin/env node
// Walks routes of the running console in a headless browser as each role at each width and writes the evidence a
// browser test or a UX review starts from: a screenshot per route, role and width, and a report of page errors,
// console errors, failed requests, sideways overflow, error text on the page, and the loading, error and empty
// states when asked. The profile's "Console" section owns the origin, the sign-in page, the roles and the widths;
// flags override a row. Read-only on the stack: it signs in and opens pages, nothing else.
//
//   node scripts/agents/ui_walk.mjs --routes /knowledge /tools [--as admin,member] [--widths 1440,390]
//        [--states] [--origin http://localhost:3016] [--out .logs/agents/ui-walk] [--roles-env FILE] [--no-seed] [--verbose]
// A deployed origin has none of the profile's dev people (they exist only in dev mode), so there the roles come from
// --roles-env, default ~/.config/ops-ai/staging-roles.env (deploy/fly/role_accounts.py): admin, builder, approver,
// viewer (also named member) and chat_user. On a box, set BOX_KEY (the box's ~/box/key) and pass its public address.
//   node scripts/agents/ui_walk.mjs --self-test     a local page with a known error, a failed request and overflow
//
// Output: <out>/<route>-<role>-<width>[-<state>].png and <out>/report.md (plus report.json), always. On stdout only a
// page with findings gets a line (FAIL, its route, role and width, then what was found), then one line,
// `walk: N pages, M failed`; --verbose adds an OK line per page and the report path. Exit 1 when any page failed, 2 when
// the walk could not start (no routes, no role account, a seed that failed).
import { spawn, spawnSync } from 'node:child_process';
import { createServer } from 'node:http';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';

import { loadProfile, plain } from './project_profile.mjs';

const args = process.argv.slice(2);
const verbose = args.includes('--verbose');
const flag = (name) => {
  const i = args.indexOf(`--${name}`);
  return i < 0 ? undefined : args[i + 1] && !args[i + 1].startsWith('--') ? args[i + 1] : true;
};
/** Every value after `--name` up to the next flag, split on commas and spaces. */
const list = (name, fallback) => {
  const i = args.indexOf(`--${name}`);
  if (i < 0) return fallback;
  const values = [];
  for (let j = i + 1; j < args.length && !args[j].startsWith('--'); j++) values.push(...args[j].split(/[,\s]+/));
  return values.filter(Boolean);
};

/** The role accounts of a deployed install, from a staging-roles.env file; a missing file or role names its fix. */
export function deployedRoles(file) {
  if (!existsSync(file)) throw new Error(`${file} not found: a deployed origin needs its own role accounts. Copy deploy/fly/staging-roles.env.example there, or run make seed-roles ENV=staging`);
  const kept = Object.fromEntries(readFileSync(file, 'utf8').split('\n').filter((l) => l.includes('=') && !l.startsWith('#')).map((l) => [l.slice(0, l.indexOf('=')).trim(), l.slice(l.indexOf('=') + 1).trim()]));
  const names = ['admin', 'builder', 'approver', 'viewer', 'chat_user'];
  const roles = names.map((role) => ({ role, email: kept[`STG_ROLE_${role.toUpperCase()}_EMAIL`], password: kept[`STG_ROLE_${role.toUpperCase()}_PASSWORD`] })).filter((r) => r.email && r.password);
  const viewer = roles.find((r) => r.role === 'viewer');
  return viewer ? [...roles, { ...viewer, role: 'member' }] : roles;
}

/** The console to walk: the flag, OPS_CONSOLE_ORIGIN, the console port make exports for the stack's OPS_PORT_OFFSET,
 * then the profile's. A local origin is written as localhost: the dev server refuses scripts loaded from 127.0.0.1, so
 * a walk there never signs in. */
export function originOf(flagged, env, profiled) {
  const port = env.OPS_CONSOLE_PORT ?? (env.OPS_PORT_OFFSET ? String(3016 + Number(env.OPS_PORT_OFFSET)) : undefined);
  const raw = flagged ?? env.OPS_CONSOLE_ORIGIN ?? (port ? `http://localhost:${port}` : profiled);
  return raw.replace(/^(https?:\/\/)127\.0\.0\.1(?=[:/]|$)/, '$1localhost');
}

/** Facts the walk needs, read from the profile with the flags on top. */
function settings(profile) {
  const console_ = profile.table('Console', 'Setting');
  const value = (key) => plain(console_.find((r) => plain(r.Setting).toLowerCase() === key)?.Value ?? '');
  const origin = originOf(flag('origin'), process.env, value('console origin').split(/\s/)[0]);
  const local = /^https?:\/\/(localhost|127\.0\.0\.1)(:|\/|$)/.test(origin);
  const rolesEnv = typeof flag('roles-env') === 'string' ? flag('roles-env') : local ? undefined : join(process.env.OPS_STAGING_CONFIG ?? join(homedir(), '.config', 'ops-ai'), 'staging-roles.env');
  const roles = rolesEnv
    ? deployedRoles(rolesEnv)
    : profile.table('Console', 'Role for walks').map((r) => ({ role: plain(r['Role for walks']), email: plain(r.Email), password: plain(r.Password) }));
  const signIn = value('sign-in page');
  const states = value('loading, error and empty states');
  return {
    origin,
    loginPath: (signIn.match(/^(\/[\w/-]*)/) ?? [, '/login'])[1],
    emailLabel: (signIn.match(/labelled (\w+) and (\w+)/) ?? [, 'Email', 'Password'])[1],
    passwordLabel: (signIn.match(/labelled (\w+) and (\w+)/) ?? [, 'Email', 'Password'])[2],
    signInButton: (signIn.match(/starts with ([^;.]+)/) ?? [, 'Sign in'])[1].trim(),
    widths: list('widths', value('widths').split(/\D+/).filter(Boolean)).map(Number),
    states: [...states.matchAll(/\?mock=(\w+)/g)].map((m) => m[1]).filter((s) => s !== 'off'),
    roles: list('as', ['admin', 'member']).map((name) => {
      const r = roles.find((x) => x.role === name);
      if (!r && rolesEnv) throw new Error(`no account for role "${name}" in ${rolesEnv} (has ${roles.map((x) => x.role).join(', ') || 'none'}); run make seed-roles ENV=staging`);
      if (!r) throw new Error(`no role "${name}" in the profile's "Role for walks" table (${roles.map((x) => x.role).join(', ')})`);
      return r;
    }),
  };
}

/** Opens one route on `page` and returns what a reviewer needs to know about it. */
export async function inspect(page, url, { settleMs = 800 } = {}) {
  const errors = [];
  const consoleErrors = [];
  const failed = [];
  const onErr = (e) => errors.push(e.message.slice(0, 160));
  const onConsole = (m) => {
    if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 160));
  };
  const seen = []; // every response, so a 401 that the console renews and retries is not a finding
  const onResp = (r) => {
    const path = new URL(r.url()).pathname;
    seen.push({ path, status: r.status() });
    if (r.status() >= 400) failed.push(`${r.status()} ${path}`);
  };
  // A navigation the page itself cancels (a redirect after sign-in) is not a failed request.
  const onReqFailed = (r) => {
    const why = r.failure()?.errorText ?? '';
    if (why !== 'net::ERR_ABORTED') failed.push(`failed ${new URL(r.url()).pathname} ${why}`.trim());
  };
  page.on('pageerror', onErr);
  page.on('console', onConsole);
  page.on('response', onResp);
  page.on('requestfailed', onReqFailed);
  let status = 0;
  try {
    const res = await page.goto(url, { waitUntil: 'load', timeout: 60_000 });
    status = res?.status() ?? 0;
    await page.waitForLoadState('networkidle', { timeout: 15_000 }).catch(() => {});
    await page.waitForTimeout(settleMs);
  } catch (e) {
    errors.push(`goto: ${String(e.message).slice(0, 120)}`);
  }
  const facts = await page
    .evaluate(() => {
      const root = document.scrollingElement ?? document.documentElement;
      const overflowing = [...document.querySelectorAll('body *')]
        .filter((el) => {
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.right > innerWidth + 1 && getComputedStyle(el).position !== 'fixed';
        })
        .slice(0, 5)
        .map((el) => `${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''}${el.className && typeof el.className === 'string' ? '.' + el.className.split(/\s+/).slice(0, 2).join('.') : ''}`);
      const text = (document.querySelector('main') ?? document.body).innerText.replace(/\s+/g, ' ');
      const errorText = text.match(/(something went wrong|failed to load|could not load|try again|unexpected error|not found)/i)?.[0] ?? '';
      const unnamed = [...document.querySelectorAll('button, a[href], input, select, textarea, [role=button]')].filter((el) => {
        const name = el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || el.getAttribute('title') || (el.labels && el.labels.length) || el.textContent.trim() || el.getAttribute('placeholder');
        return !name && el.getClientRects().length;
      }).length;
      return { scrollsSideways: root.scrollWidth > innerWidth + 1, overflowing, errorText, headings: document.querySelectorAll('h1').length, unnamedControls: unnamed, title: document.title };
    })
    .catch((e) => ({ scrollsSideways: false, overflowing: [], errorText: `evaluate: ${e.message}`, headings: 0, unnamedControls: 0, title: '' }));
  page.off('pageerror', onErr);
  page.off('console', onConsole);
  page.off('response', onResp);
  page.off('requestfailed', onReqFailed);
  const renewed = (entry) => {
    const m = /^401 (.+)$/.exec(entry);
    return m && seen.some((s) => s.path === m[1] && s.status < 400);
  };
  const real = [...new Set(failed)].filter((f) => !renewed(f));
  const consoleReal = consoleErrors.filter((e) => !(/status of 401/.test(e) && real.every((f) => !f.startsWith('401'))));
  const ok = status < 400 && !errors.length && !consoleReal.length && !real.length && !facts.scrollsSideways && !facts.errorText;
  return { url, status, ok, errors, consoleErrors: consoleReal, failed: real, ...facts };
}

/** Sends the page's calls to OPS_WALK_API_FROM to OPS_WALK_API_TO instead. A box's console is built to call the box's
 * public address, which from inside the box is behind its gate and on another origin, so those calls fail; inside the
 * box they go to the local front door, and the answer carries the headers a cross-origin call needs. */
export async function routeApi(ctx, env, pageOrigin) {
  const from = (env.OPS_WALK_API_FROM ?? '').replace(/\/$/, '');
  const to = (env.OPS_WALK_API_TO ?? '').replace(/\/$/, '');
  if (!from || !to) return;
  await ctx.route(`${from}/**`, async (route) => {
    const req = route.request();
    const cors = {
      'access-control-allow-origin': pageOrigin,
      'access-control-allow-credentials': 'true',
      'access-control-allow-headers': req.headers()['access-control-request-headers'] ?? '*',
      'access-control-allow-methods': 'GET, POST, PUT, PATCH, DELETE, OPTIONS',
    };
    if (req.method() === 'OPTIONS') return route.fulfill({ status: 204, headers: cors });
    const res = await route.fetch({ url: to + req.url().slice(from.length), maxRedirects: 0 });
    return route.fulfill({ response: res, headers: { ...res.headers(), ...cors } });
  });
}

async function signIn(page, s, role) {
  await page.goto(`${s.origin}${s.loginPath}`, { waitUntil: 'domcontentloaded', timeout: 60_000 });
  // The form renders only after the sign-in policy request answers, which is slow on a cold start.
  await page.getByLabel(s.emailLabel).waitFor({ state: 'visible', timeout: 60_000 });
  await page.getByLabel(s.emailLabel).fill(role.email);
  await page.getByLabel(s.passwordLabel).fill(role.password);
  await page.getByRole('button', { name: new RegExp(`^${s.signInButton}`) }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith(s.loginPath), { timeout: 60_000 });
}

/** One page's line on stdout: a page with findings always, a clean one only when --verbose. */
function emit(r, label) {
  if (verbose || !r.ok) console.log(line(r, label));
}

function line(r, label) {
  const why = [
    ...(r.status >= 400 ? [`http ${r.status}`] : []),
    ...r.errors.map((e) => `page error: ${e}`),
    ...r.consoleErrors.map((e) => `console: ${e}`),
    ...(r.failed.length ? [`requests: ${r.failed.join(', ')}`] : []),
    ...(r.scrollsSideways ? [`scrolls sideways: ${r.overflowing.join(', ')}`] : []),
    ...(r.errorText ? [`text: ${r.errorText}`] : []),
  ];
  return `${r.ok ? 'OK  ' : 'FAIL'} ${label}${why.length ? ' | ' + why.join(' | ') : ''}`;
}

async function walk() {
  const routes = list('routes', []);
  if (!routes.length) {
    console.error('ui_walk: name the routes, e.g. --routes /knowledge /tools');
    return 2;
  }
  const profile = loadProfile(flag('profile'));
  const s = settings(profile);
  // Setup on a deployed origin: the role accounts it lacks are made and each signs in before a page is opened
  // (make seed-roles ENV=staging; safe to run again). A local stack got its people from make up. --no-seed skips it.
  if (!flag('no-seed') && !/^https?:\/\/(localhost|127\.0\.0\.1)(:|\/|$)/.test(s.origin)) {
    const seeded = spawnSync('make', ['-s', 'seed-roles', 'ENV=staging'], { cwd: new URL('../..', import.meta.url).pathname, encoding: 'utf8' });
    if (seeded.status !== 0) {
      console.error(`role accounts are not ready on ${s.origin}:\n${seeded.stdout}${seeded.stderr}`);
      process.exit(2);
    }
  }
  const out = flag('out') ?? join(profile.root, '.logs', 'agents', 'ui-walk');
  mkdirSync(out, { recursive: true });
  const { chromium } = await import('@ops-ai/usecase-runner/harness');
  const browser = await chromium.launch();
  const results = [];
  try {
    for (const role of s.roles) {
      for (const width of s.widths) {
        const ctx = await browser.newContext({ viewport: { width, height: 1000 }, reducedMotion: 'reduce', deviceScaleFactor: 1 });
        // A box's public address admits only a browser holding its gate cookie (scripts/box-setup.sh), and its console
        // calls the API on that address, so a walk on the box goes through the gate rather than localhost.
        if (process.env.BOX_KEY) await ctx.request.get(`${s.origin}/__box?key=${process.env.BOX_KEY}`, { maxRedirects: 0 });
        await routeApi(ctx, process.env, s.origin);
        const page = await ctx.newPage();
        // A sign-in that never leaves the login page says only "timeout"; the calls that failed say why.
        const signInFailed = [];
        const onSignInResponse = (r) => r.status() >= 400 && signInFailed.push(`${r.status()} ${r.url()}`);
        const onSignInFailed = (r) => signInFailed.push(`${r.failure()?.errorText ?? 'failed'} ${r.url()}`);
        page.on('response', onSignInResponse);
        page.on('requestfailed', onSignInFailed);
        try {
          await signIn(page, s, role);
          page.off('response', onSignInResponse);
          page.off('requestfailed', onSignInFailed);
        } catch (e) {
          const name = `signin-${role.role}-${width}`;
          await page.screenshot({ path: join(out, `${name}.png`), fullPage: true }).catch(() => {});
          const r = { url: `${s.origin}${s.loginPath}`, status: 0, ok: false, errors: [`sign in as ${role.role}: ${String(e.message).split('\n')[0].slice(0, 120)}`], consoleErrors: [], failed: signInFailed.slice(0, 5), scrollsSideways: false, overflowing: [], errorText: '', role: role.role, width, route: s.loginPath, state: '', screenshot: `${name}.png` };
          results.push(r);
          emit(r, `${s.loginPath} ${role.role} ${width}`);
          await ctx.close();
          continue;
        }
        for (const route of routes) {
          const variants = [''].concat(flag('states') ? s.states : []);
          for (const state of variants) {
            const join_ = route.includes('?') ? '&' : '?';
            const url = `${s.origin}${route}${state ? `${join_}mock=${state}` : ''}`;
            const r = await inspect(page, url, { settleMs: state === 'slow' ? 300 : 800 });
            const name = `${route.replace(/^\//, '').replace(/[^a-z0-9]+/gi, '-') || 'home'}-${role.role.replace(/\s+/g, '-')}-${width}${state ? `-${state}` : ''}`;
            await page.screenshot({ path: join(out, `${name}.png`), fullPage: true }).catch(() => {});
            Object.assign(r, { role: role.role, width, route, state, screenshot: `${name}.png` });
            results.push(r);
            emit(r, `${route} ${role.role} ${width}${state ? ` ?mock=${state}` : ''}`);
          }
        }
        await ctx.close();
      }
    }
  } finally {
    await browser.close();
  }
  const failed = results.filter((r) => !r.ok);
  const md = [
    `# UI walk: ${routes.join(' ')}`,
    '',
    `Origin ${s.origin}; roles ${s.roles.map((r) => r.role).join(', ')}; widths ${s.widths.join(', ')}${flag('states') ? `; states ${s.states.join(', ')}` : ''}.`,
    `${results.length} pages, ${failed.length} with findings.`,
    '',
    '| Route | Role | Width | State | Result | Screenshot |',
    '|---|---|---|---|---|---|',
    ...results.map((r) => `| ${r.route} | ${r.role} | ${r.width} | ${r.state || '-'} | ${line(r, '').replace(/^(OK|FAIL)\s*\|?\s*/, '$1 ')} | ${r.screenshot ?? ''} |`),
    '',
  ].join('\n');
  writeFileSync(join(out, 'report.md'), md);
  writeFileSync(join(out, 'report.json'), JSON.stringify(results, null, 1));
  if (verbose) console.log(`report: ${join(out, 'report.md')}`);
  console.log(`walk: ${results.length} pages, ${failed.length} failed`);
  return failed.length ? 1 : 0;
}

function runWalk(argv) {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [process.argv[1], ...argv], { env: { ...process.env, OPS_CONSOLE_ORIGIN: '', OPS_PORT_OFFSET: '', OPS_CONSOLE_PORT: '' } });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (d) => (stdout += d));
    child.stderr.on('data', (d) => (stderr += d));
    child.on('close', (code) => resolve({ code, stdout, stderr }));
  });
}

/** A local page with a thrown error, a request that 404s and an element wider than the viewport; the walk must name all three. */
async function selfTest() {
  const html = `<!doctype html><html><head><title>probe</title></head><body><main><h1>Probe</h1>
  <div id="wide" style="width:3000px;height:10px;background:#ddd"></div>
  <button aria-label="Close">x</button><button></button>
  <script>fetch('/missing');setTimeout(()=>{throw new Error('probe error')},10);</script></main></body></html>`;
  const server = createServer((req, res) => {
    if (req.url === '/missing') {
      res.writeHead(404);
      res.end('no');
      return;
    }
    res.writeHead(200, { 'content-type': 'text/html' });
    if (req.url === '/login') {
      res.end(`<!doctype html><title>login</title><main><h1>Welcome</h1><label for="e">Email</label><input id="e"><label for="p">Password</label><input id="p" type="password"><button onclick="location.href='/clean'">Sign in</button></main>`);
      return;
    }
    res.end(req.url === '/clean' ? '<!doctype html><title>clean</title><main><h1>Clean</h1><button>Save</button></main>' : html);
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const { chromium } = await import('@ops-ai/usecase-runner/harness');
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 390, height: 800 } })).newPage();
  const bad = await inspect(page, `${origin}/`, { settleMs: 300 });
  const good = await inspect(page, `${origin}/clean`, { settleMs: 100 });
  await browser.close();
  // The walk itself, as a subprocess (the server above lives in this process), against the page set above.
  const dir = mkdtempSync(join(tmpdir(), 'ui-walk-test-'));
  const roles = join(dir, 'roles.env');
  writeFileSync(roles, 'STG_ROLE_ADMIN_EMAIL=admin@example.test\nSTG_ROLE_ADMIN_PASSWORD=probe\n');
  const walkArgs = (...more) => ['--as', 'admin', '--widths', '390', '--origin', origin, '--roles-env', roles, '--out', join(dir, 'out'), ...more];
  const quiet = await runWalk(['--routes', '/clean', '/', ...walkArgs()]);
  const verbose = await runWalk(['--routes', '/clean', ...walkArgs('--verbose')]);
  const unready = await runWalk(['--routes', '/clean', '--as', 'admin', '--origin', origin, '--roles-env', join(dir, 'missing.env')]);
  const report = existsSync(join(dir, 'out', 'report.md')) ? readFileSync(join(dir, 'out', 'report.md'), 'utf8') : '';
  rmSync(dir, { recursive: true, force: true });
  server.close();
  const quietLines = quiet.stdout.trim().split('\n');
  const cases = [
    ['a thrown error on the page is reported', bad.errors.some((e) => e.includes('probe error'))],
    ['a request that fails is reported with its status and path', bad.failed.includes('404 /missing')],
    ['an element wider than the viewport is reported as sideways scroll', bad.scrollsSideways && bad.overflowing.some((o) => o.includes('#wide'))],
    ['a control with no accessible name is counted', bad.unnamedControls === 1],
    ['a clean page is OK with nothing listed', good.ok && !good.errors.length && !good.failed.length && !good.scrollsSideways],
    ['the origin follows the stack offset on localhost', originOf(undefined, { OPS_PORT_OFFSET: '100' }, 'http://localhost:3016') === 'http://localhost:3116'],
    ['a local 127.0.0.1 origin is walked as localhost', originOf('http://127.0.0.1:3216', {}, 'x') === 'http://localhost:3216'],
    ['a walk prints only the failing page and one summary line, exits 1, and still writes the full report', quiet.code === 1 && quietLines.length === 2 && quietLines[0].startsWith('FAIL / admin 390 | ') && quietLines[1] === 'walk: 2 pages, 1 failed' && report.includes('/clean')],
    ['--verbose prints every page and the report path', verbose.code === 0 && /^OK {3}\/clean admin 390$/m.test(verbose.stdout) && verbose.stdout.includes('report: ') && verbose.stdout.includes('walk: 1 pages, 0 failed')],
    ['a walk that cannot start says why in one line and exits 2', unready.code === 2 && unready.stdout === '' && unready.stderr.trim().split('\n').length === 1 && unready.stderr.startsWith('ui_walk: ')],
  ];
  for (const [name, ok] of cases) console.log(`${ok ? 'PASS' : 'FAIL'} ${name}`);
  return cases.every(([, ok]) => ok) ? 0 : 1;
}

if (args.includes('--help') || args.includes('-h')) {
  console.log('usage: node scripts/agents/ui_walk.mjs --routes /a /b [--as admin,member] [--widths 1440,390] [--states] [--origin URL] [--roles-env FILE] [--out DIR] [--verbose] | --self-test');
  process.exit(0);
}
const testing = args.includes('--self-test');
const code = testing ? await selfTest() : await walk().catch((e) => (console.error(`ui_walk: ${e.message}`), 2));
// The harness lists the browser's own notes (page errors, refused calls) on any non-zero exit; each is already in a
// FAIL line, so a quiet walk drops them to keep to the failing pages and the summary.
if (!testing && !verbose) process.removeAllListeners('exit');
process.exit(code);
