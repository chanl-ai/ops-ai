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


/**
 * The checks every walk runs on every screen it loads, in the page: layout, loading, the member pass and the phone
 * pass. A card adds a check here instead of a UI use case (R-WALK-16). Read-only: nothing is clicked or typed.
 * Each finding is { check, uc, detail }; `uc` names the retired use case whose script the check replaced.
 * `opts.member` is true for a role that must not be offered a write; `opts.narrow` for a phone-width page.
 * Self-contained: page.evaluate serialises it, so it uses nothing from this module.
 */
export function sharedChecks(opts) {
  const found = [];
  const add = (check, uc, detail) => found.push({ check, uc, detail: String(detail).slice(0, 200) });
  const path = location.pathname;
  const visible = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const nameOf = (el) => (el.getAttribute('aria-label') || el.textContent || '').trim().replace(/\s+/g, ' ');
  // Full-height shells keep their own frame: the chat workspace and a workflow's own editor.
  const shell = path === '/chat' || path.startsWith('/chat/') || /^\/build\/workflows\/(?!definitions(\/|$))[^/]+$/.test(path);
  const isError = /(404|not found|something went wrong)/i.test(document.title);

  // Layout: the shared header, one h1 (uc-264, uc-781).
  if (!shell && !isError && !path.startsWith('/login')) {
    const headers = document.querySelectorAll('[data-testid="page-header"]').length;
    const h1 = [...document.querySelectorAll('h1')].filter(visible).length;
    if (!headers) add('header', 'uc-264', 'no page-header on the page');
    else if (h1 !== 1) add('header', 'uc-781', `${h1} h1 headings, want one`);
  }
  // Layout: a table cell keeps its content inside its column; counts sit right (uc-780, uc-257).
  const spilled = [...document.querySelectorAll('tbody td')].filter((td) => {
    if (td.scrollWidth <= td.clientWidth + 1) return false;
    const trimmed = [td, ...td.querySelectorAll('*')].some((e) => getComputedStyle(e).textOverflow === 'ellipsis' || getComputedStyle(e).overflow === 'hidden' || getComputedStyle(e).overflowX === 'auto' || /line-clamp/.test(e.className?.toString() ?? ''));
    return !trimmed;
  });
  // A spilled cell is often icons only, so it is named by its column header; a cell with no header text says which
  // column it is by number.
  const columnOf = (td) => {
    const th = td.closest('table')?.querySelectorAll('thead th')[td.cellIndex];
    const head = th ? nameOf(th) : '';
    return head ? `column "${head.slice(0, 24)}"` : `column ${td.cellIndex + 1}`;
  };
  if (spilled.length) {
    const cols = [...new Set(spilled.map(columnOf))].slice(0, 3).join(', ');
    const text = nameOf(spilled[0]).slice(0, 30);
    add('cell-overflow', 'uc-780', `${spilled.length} cells spill their column: ${cols}${text ? ` (first: ${text})` : ''}`);
  }
  for (const table of document.querySelectorAll('table')) {
    const heads = [...table.querySelectorAll('thead th')];
    heads.forEach((th, i) => {
      if (!/\b(count|runs|calls|total|tokens|cost|steps|rows|files|versions|members)\b/i.test(th.textContent ?? '')) return;
      const cells = [...table.querySelectorAll(`tbody tr td:nth-child(${i + 1})`)].filter((td) => /^[\d,.]+%?$/.test(td.textContent.trim()));
      const left = cells.filter((td) => !['right', 'end'].includes(getComputedStyle(td).textAlign));
      if (left.length) add('number-align', 'uc-257', `${th.textContent.trim()} column: ${left.length} counts not right-aligned`);
    });
  }
  // Layout: a field is lighter than the page behind it (uc-127). Transparent fields draw the page, so are not judged.
  const px = (css) => {
    const c = document.createElement('canvas');
    c.width = c.height = 1;
    const g = c.getContext('2d');
    g.fillStyle = css;
    g.fillRect(0, 0, 1, 1);
    const [r, gg, b, a] = g.getImageData(0, 0, 1, 1).data;
    return { l: 0.2126 * r + 0.7152 * gg + 0.0722 * b, a };
  };
  const bg = px(getComputedStyle(document.body).backgroundColor).l;
  const dark = [...document.querySelectorAll('main input:not([type=hidden]):not([type=checkbox]):not([type=radio]), main textarea, main select')].filter(visible).filter((el) => {
    const f = px(getComputedStyle(el).backgroundColor);
    return f.a > 0 && f.l <= bg;
  });
  if (dark.length) add('field-contrast', 'uc-127', `${dark.length} fields are not lighter than the page: ${nameOf(dark[0]).slice(0, 30) || dark[0].tagName}`);
  // Layout: a list row is not a tab stop and holds at most three (uc-106).
  const stops = 'a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';
  const rowStops = [...document.querySelectorAll('tbody tr')].filter((tr) => tr.matches('[tabindex]:not([tabindex="-1"])'));
  const crowded = [...document.querySelectorAll('tbody tr')].filter((tr) => tr.querySelectorAll(stops).length > 3);
  if (rowStops.length) add('row-tab-stops', 'uc-106', `${rowStops.length} table rows are tab stops themselves`);
  if (crowded.length) add('row-tab-stops', 'uc-106', `${crowded.length} rows hold more than three tab stops`);
  // Layout: a paged list says where it is (uc-098).
  const pager = document.querySelector('[data-testid="table-pager"]');
  if (pager && !/Page \d+ of \d+/.test(pager.textContent ?? '')) add('pager', 'uc-098', 'a pager with no "Page n of m"');
  // Layout: a single-line field sits in a form so Enter saves it (uc-097); search and filter boxes, pickers and the composer
  // are exempt. A textarea is not one: Enter adds a line there, and must not send what is being written.
  if (!shell) {
    // A dialog portals to the body, outside main, so both roots are searched.
    const fields = ['input[type=text]', 'input:not([type])', 'input[type=email]', 'input[type=password]'];
    const loose = [...document.querySelectorAll(['main', '[role=dialog]'].flatMap((root) => fields.map((f) => `${root} ${f}`)).join(', '))].filter(visible).filter((el) => {
      const named = `${el.getAttribute('aria-label') ?? ''} ${el.getAttribute('placeholder') ?? ''} ${el.getAttribute('type') ?? ''}`;
      return !el.closest('form') && !el.readOnly && !el.disabled && !/search|filter|find/i.test(named) && !el.closest('[role=combobox], [role=listbox], [cmdk-root], [data-slot=select-content]') && !el.hasAttribute('role');
    });
    if (loose.length) add('form-enter', 'uc-097', `${loose.length} text fields outside a form: ${nameOf(loose[0]).slice(0, 30) || loose[0].name || loose[0].id}`);
  }
  // Layout: a sample-data section says so and offers nothing to change (uc-125, uc-232).
  for (const gate of document.querySelectorAll('[data-testid="sample-data-gate"]')) {
    if (!document.querySelector('[data-testid="sample-data-notice"], [data-testid="preview-reason"]')) add('sample-data', 'uc-125', 'a sample-data section with no notice');
    const live = [...gate.querySelectorAll('button, input, select, textarea')].filter((el) => visible(el) && el.matches(':enabled'));
    if (live.length) add('sample-data', 'uc-125', `${live.length} enabled controls inside a sample-data section`);
  }
  // Loading: nothing is still a skeleton once the page has settled (uc-560, uc-505, uc-723).
  if (!opts.loading) {
    const waiting = [...document.querySelectorAll('[data-slot="skeleton"], [aria-busy="true"]')].filter(visible);
    if (waiting.length) add('stuck-loading', 'uc-560', `${waiting.length} loading placeholders after the page settled`);
  }
  // Sidebar: the row for this page is lit when the sidebar lists it (uc-723).
  const rows = [...document.querySelectorAll('[data-sidebar="sidebar"] a[href^="/"]')];
  const owns = rows.filter((a) => {
    const h = new URL(a.href).pathname;
    return h === '/' ? path === '/' : path === h || path.startsWith(`${h}/`);
  });
  if (owns.length && !owns.some((a) => a.closest('[data-sidebar="menu-button"], [data-sidebar="menu-sub-button"]')?.getAttribute('data-active') === 'true' || a.getAttribute('data-active') === 'true' || a.getAttribute('aria-current') === 'page')) {
    add('sidebar-lit', 'uc-723', `the sidebar lists ${owns[0].getAttribute('href')} but lights no row for ${path}`);
  }
  // Spacing and raw values (--layout): sections stacked in the page's content slot do not touch, and no
  // "[object Object]", "undefined", "NaN" or "null" prints as text. Off by default: a page not yet fixed would fail every walk.
  if (opts.layout && !shell && !isError) {
    const slot = document.querySelector('[data-testid="page-content"]');
    const rect = (el) => el.getBoundingClientRect();
    const label = (el) => `${el.tagName.toLowerCase()}${el.getAttribute('data-testid') ? `[${el.getAttribute('data-testid')}]` : ''} "${nameOf(el).slice(0, 24)}"`;
    const boxed = (el) => {
      const cs = getComputedStyle(el);
      const bordered = ['Top', 'Right', 'Bottom', 'Left'].some((side) => parseFloat(cs[`border${side}Width`]) > 0);
      return bordered || (cs.backgroundColor !== 'rgba(0, 0, 0, 0)' && cs.backgroundColor !== 'transparent');
    };
    const kids = slot ? [...slot.children].filter((k) => visible(k) && rect(k).height >= 24 && rect(k).width >= 120) : [];
    for (let i = 0; i < kids.length - 1; i++) {
      const up = rect(kids[i]);
      const down = rect(kids[i + 1]);
      const gap = down.top - up.bottom;
      const sideBySide = Math.min(up.right, down.right) - Math.max(up.left, down.left) > 0.5 * Math.min(up.width, down.width);
      if (gap < 4 && gap > -up.height * 0.5 && sideBySide && (boxed(kids[i]) || boxed(kids[i + 1]))) {
        add('card-gap', '', `stacked sections touch (gap ${Math.round(gap)}px): ${label(kids[i])} / ${label(kids[i + 1])}`);
      }
    }
    // A tab strip that scrolls sideways shows a fade over its edge, so a cut label ("Dra") says more tabs sit past it.
    for (const strip of document.querySelectorAll('[role="tablist"], .page-tabs-row')) {
      if (!visible(strip) || strip.scrollWidth <= strip.clientWidth + 1) continue;
      const host = strip.closest('.relative') ?? strip.parentElement;
      const faded = strip.closest('.scroll-edge-x, .page-tabs-row') || [...(host?.querySelectorAll('[data-testid$="edge-fade"], [aria-hidden="true"].pointer-events-none') ?? [])].some((f) => parseFloat(getComputedStyle(f).opacity) > 0.5);
      if (!faded) add('tabs-clipped', '', `tab strip runs past its edge with no fade: ${label(strip)}`);
    }
    const raw = /(\[object Object\]|\bundefined\b|\bNaN\b|\bnull\b(?!\w))/;
    const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const seen = new Set();
    for (let n = texts.nextNode(); n && seen.size < 5; n = texts.nextNode()) {
      const el = n.parentElement;
      const m = n.textContent && n.textContent.match(raw);
      if (!m || !el || el.closest('script, style, noscript, textarea, input, pre, code, nextjs-portal, [data-sidebar="sidebar"]') || !visible(el) || seen.has(m[0])) continue;
      seen.add(m[0]);
      add('raw-value', '', `"${m[0]}" shown as text in ${label(el)}`);
    }
  }
  // The member pass: a person who may not write is offered no create, delete, publish or invite (uc-099, uc-123).
  // A tab trigger (role=tab) only switches what is shown, so a tab named "Publish checks" is not an offered write. A
  // button that is itself a list row (the Item primitive) opens its record and is named by the record's title, so it is
  // none either; a button inside a row is still judged. A plain Retry also reloads a page that failed to load, so only
  // "Retry failed" counts as a write.
  // Decision D51 (docs/architecture/roles-and-permissions.md): whoever holds `files.create` changes document types, the
  // walk's member included, so the edit page offers them its writes.
  const memberWrites = /^\/data\/document-types\/[^/]+\/edit$/.test(location.pathname);
  if (opts.member && !shell && !memberWrites) {
    const write = /^(new|create|add|delete|remove|publish|invite|import|run|start run|save|sync now|full resync|resume|activate|refresh index|retry failed)\b/i;
    const isTab = (el) => el.matches('[role=tab]');
    const isRow = (el) => el.matches('[data-slot="item"]');
    const offered = [...document.querySelectorAll('main button, main a[role=button], [data-testid="page-header"] button, [data-testid="page-header"] a[role=button]')].filter((el) => visible(el) && el.matches(':enabled') && !isTab(el) && !isRow(el) && write.test(nameOf(el)));
    if (offered.length) add('member-write', 'uc-099', `offered ${[...new Set(offered.map((el) => nameOf(el).slice(0, 24)))].slice(0, 4).join(', ')}`);
  }
  // The phone pass: tab labels stay in their tabs and the strip scrolls, and a list drops its Id column (uc-562, uc-127, uc-781).
  if (opts.narrow) {
    for (const list of document.querySelectorAll('[data-slot="tabs-list"]')) {
      const tabs = [...list.querySelectorAll('[data-slot="tabs-trigger"], li > a')];
      const clipped = tabs.filter((t) => t.scrollWidth > t.clientWidth + 1);
      if (clipped.length) add('phone-tabs', 'uc-562', `${clipped.length} tab labels spill their tabs`);
      if (list.scrollWidth > list.clientWidth + 1 && !['auto', 'scroll'].includes(getComputedStyle(list).overflowX)) add('phone-tabs', 'uc-562', 'a tab strip wider than the screen that cannot scroll');
    }
    const idColumn = [...document.querySelectorAll('thead th')].filter((th) => visible(th) && th.textContent.trim() === 'Id');
    if (idColumn.length) add('phone-list', 'uc-562', 'a list shows its Id column on a phone');
  }
  return found;
}

/** Opens one route on `page` and returns what a reviewer needs to know about it. */
export async function inspect(page, url, { settleMs = 800, member = false, narrow = false, loading = false, layout = false } = {}) {
  const errors = [];
  const consoleErrors = [];
  const failed = [];
  // React's development build times each component with performance.measure, which throws when a redirect unmounts
  // the component before its start mark (seen on /settings at 390). A production build makes no such call, so it is
  // no finding about the page.
  const devTiming = /Failed to execute 'measure' on 'Performance'.*negative time stamp/;
  const onErr = (e) => devTiming.test(e.message) || errors.push(e.message.slice(0, 160));
  // React logs its warnings as a format string with %s placeholders; the values (a duplicate key, a component name)
  // are the later arguments, so they are filled in here or the finding cannot name what to fix.
  const onConsole = (m) => {
    if (m.type() !== 'error') return;
    const at = consoleErrors.push(m.text().slice(0, 160)) - 1;
    const [, ...args] = m.args();
    if (!/%[sdoO]/.test(m.text()) || !args.length) return;
    pending.push(
      Promise.all(args.map((a) => a.jsonValue().catch(() => '?'))).then((vals) => {
        let i = 0;
        consoleErrors[at] = m.text().replace(/%[sdoO]/g, () => String(vals[i++] ?? '')).slice(0, 240);
      }),
    );
  };
  const pending = [];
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
      // Every element past the right edge, each with its own edges and its row (the parent's children), so one failing
      // run shows the whole problem; a list cut short sent builders back to the box for the rest.
      const name = (el) => `${el.tagName.toLowerCase()}${el.id ? '#' + el.id : ''}${el.className && typeof el.className === 'string' ? '.' + el.className.split(/\s+/).slice(0, 2).join('.') : ''}`;
      const edges = (el) => {
        const b = el.getBoundingClientRect();
        return `${name(el)}[${Math.round(b.left)}..${Math.round(b.right)} w${Math.round(b.width)}]`;
      };
      const overflowing = [...document.querySelectorAll('body *')]
        .filter((el) => {
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.right > innerWidth + 1 && getComputedStyle(el).position !== 'fixed';
        })
        .map((el) => `${edges(el)} of viewport ${innerWidth} (page ${root.scrollWidth}); row: ${[...(el.parentElement?.children ?? [])].map(edges).join(', ')}`);
      // A not-found state (data-not-found names the API path it expects to answer 404) says "not found" on purpose.
      const notFound = [...document.querySelectorAll('[data-not-found]')].filter((el) => el.getClientRects().length);
      let text = (document.querySelector('main') ?? document.body).innerText;
      for (const el of notFound) text = text.replace(el.innerText, ' ');
      text = text.replace(/\s+/g, ' ');
      // A not-found screen can arrive with a 200 (a client render or a fallback page). Its title or Next's error heading
      // fails the page unless a data-not-found state says the missing record is expected; page text alone does not,
      // since a chat reply or document may say "could not be found".
      const screen = !notFound.length && (/(\b404\b|not found|could not be found)/i.test(document.title) || document.querySelector('h1.next-error-h1'));
      const screenTitle = screen ? `not-found screen: ${document.title}` : '';
      const errorText = text.match(/(something went wrong|failed to load|could not load|try again|unexpected error|not found)/i)?.[0] ?? screenTitle;
      const unnamed = [...document.querySelectorAll('button, a[href], input, select, textarea, [role=button]')].filter((el) => {
        const name = el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || el.getAttribute('title') || (el.labels && el.labels.length) || el.textContent.trim() || el.getAttribute('placeholder');
        return !name && el.getClientRects().length;
      }).length;
      return { scrollsSideways: root.scrollWidth > innerWidth + 1, overflowing, errorText, headings: document.querySelectorAll('h1').length, unnamedControls: unnamed, title: document.title, notFound: notFound.map((el) => el.getAttribute('data-not-found')) };
    })
    .catch((e) => ({ scrollsSideways: false, overflowing: [], errorText: `evaluate: ${e.message}`, headings: 0, unnamedControls: 0, title: '', notFound: [] }));
  const shared = await page.evaluate(sharedChecks, { member, narrow, loading, layout }).catch((e) => [{ check: 'shared', uc: '', detail: `evaluate: ${e.message}` }]);
  page.off('pageerror', onErr);
  page.off('console', onConsole);
  page.off('response', onResp);
  page.off('requestfailed', onReqFailed);
  await Promise.all(pending);
  const renewed = (entry) => {
    const m = /^401 (.+)$/.exec(entry);
    return m && seen.some((s) => s.path === m[1] && s.status < 400);
  };
  // A 404 on the path a shown not-found state names is that state's answer, and the browser's console line for it is too.
  const expected = (entry) => {
    const m = /^404 (.+)$/.exec(entry);
    return m && facts.notFound.some((p) => p && m[1].endsWith(p));
  };
  const real = [...new Set(failed)].filter((f) => !renewed(f) && !expected(f));
  const consoleReal = consoleErrors.filter((e) => !(/status of 401/.test(e) && real.every((f) => !f.startsWith('401'))) && !(/status of 404/.test(e) && failed.some(expected) && real.every((f) => !f.startsWith('404'))));
  const ok = status < 400 && !errors.length && !consoleReal.length && !real.length && !facts.scrollsSideways && !facts.errorText && !shared.length;
  return { url, status, ok, shared, errors, consoleErrors: consoleReal, failed: real, ...facts };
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
    ...(r.shared ?? []).map((f) => `${f.check}: ${f.detail}`),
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
        const theme = flag('theme') === 'dark' ? 'dark' : 'light';
        const ctx = await browser.newContext({ viewport: { width, height: 1000 }, reducedMotion: 'reduce', deviceScaleFactor: 1, colorScheme: theme });
        // The console reads its theme from localStorage before it follows the browser's setting.
        await ctx.addInitScript((t) => {
          try {
            localStorage.setItem('theme', t);
          } catch {}
        }, theme);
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
          const r = { url: `${s.origin}${s.loginPath}`, status: 0, ok: false, errors: [`sign in as ${role.role}: ${String(e.message).split('\n')[0].slice(0, 120)}`], shared: [], consoleErrors: [], failed: signInFailed.slice(0, 5), scrollsSideways: false, overflowing: [], errorText: '', role: role.role, width, route: s.loginPath, state: '', screenshot: `${name}.png` };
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
            const r = await inspect(page, url, { settleMs: state === 'slow' ? 300 : 800, member: ['member', 'viewer', 'chat_user'].includes(role.role), narrow: width <= 430, loading: state === 'slow', layout: Boolean(flag('layout')) });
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
  <div id="row" style="display:flex"><span id="c1" style="width:200px;flex:none">a</span><span id="c2" style="width:200px;flex:none">b</span><span id="c3" style="width:200px;flex:none">c</span></div>
  <button aria-label="Close">x</button><button></button>
  <script>fetch('/missing');setTimeout(()=>{throw new Error('probe error')},10);setTimeout(()=>{throw new Error("Failed to execute 'measure' on 'Performance': 'x' cannot have a negative time stamp.")},20);</script></main></body></html>`;
  // /broken breaks one rule per shared check; /clean follows every rule. The member and phone passes are switched on.
  const broken = `<!doctype html><html><head><title>broken</title><style>body{background:#fff}input{background:#111;color:#fff}.tabs{width:120px;overflow:visible}.tab{display:inline-block;width:40px;overflow:hidden}</style></head><body>
  <nav data-sidebar="sidebar"><a href="/broken">Broken</a></nav>
  <main><h1>One</h1><h1>Two</h1>
  <table><thead><tr><th>Name</th><th>Runs</th><th>Id</th></tr></thead><tbody><tr tabindex="0"><td style="width:30px;display:block">a-very-long-value-with-no-trim-at-all</td><td style="text-align:left">12</td><td>x</td></tr></tbody></table>
  <input type="text" aria-label="Name"><button>Create agent</button><div data-testid="table-pager">3 rows</div>
  <div data-slot="skeleton" style="height:10px;width:10px"></div>
  <div data-slot="tabs-list" style="width:120px;overflow:visible"><span data-slot="tabs-trigger" style="display:inline-block;width:40px;overflow:hidden;white-space:nowrap">Long tab label here</span></div>
  <fieldset data-testid="sample-data-gate"><button>Save</button></fieldset></main></body></html>`;
  // --layout: two boxed sections touch in the content slot and a raw object prints as text; /spaced keeps 16px between its sections.
  const strip = (fade) => `<div class="relative"><div role="tablist" style="width:120px;overflow-x:auto;white-space:nowrap"><span style="display:inline-block;width:400px">Draft tab</span></div>${fade ? '<div data-testid="tabs-edge-fade" aria-hidden="true" style="opacity:1"></div>' : ''}</div>`;
  const layoutPage = (gap) => `<!doctype html><title>layout</title><nav data-sidebar="sidebar"><a href="/layout" data-active="true">Layout</a></nav><main><div data-testid="page-header"><h1>Layout</h1></div>${strip(gap > 0)}<div data-testid="page-content"><section style="border:1px solid #888;height:60px;width:300px">One</section><section style="border:1px solid #888;height:60px;width:300px;margin-top:${gap}px">Default: ${gap ? 'Not set' : '[object Object]'}</section></div></main>`;
  const clean = '<!doctype html><title>clean</title><nav data-sidebar="sidebar"><a href="/clean" data-active="true">Clean</a></nav><main><div data-testid="page-header"><h1>Clean</h1></div><button>Details</button></main>';
  // A viewer page with a tab named like a write and a real write button in a tab strip: only the button is offered.
  const tabs = '<!doctype html><title>tabs</title><nav data-sidebar="sidebar"><a href="/tabs" data-active="true">Tabs</a></nav><main><div data-testid="page-header"><h1>Agent</h1></div><div role="tablist"><button role="tab" aria-selected="true">Overview</button><button role="tab">Publish checks <span>3</span></button></div><div role="tablist"><button>Run now</button></div></main>';
  // A queue of records: each row is a button that opens one (its title may start with a write word), a row may hold a
  // write button of its own, and a many-line field stands outside a form because Enter adds a line in it.
  const rowsPage = '<!doctype html><title>rows</title><nav data-sidebar="sidebar"><a href="/rows" data-active="true">Rows</a></nav><main><div data-testid="page-header"><h1>Queue</h1></div><div role="list"><div role="listitem"><button data-slot="item"><div data-slot="item-title">Run plan for March</div></button></div><div role="listitem"><div data-slot="item"><span>Draft</span><button>Delete draft</button></div></div></div><div role="tablist"><button>Run now</button></div><button>Sync now</button><button>Retry</button><textarea aria-label="Reason"></textarea></main>';
  // A dialog portals outside main: its loose text field is the only breach on this page.
  const dialog = '<!doctype html><title>dialog</title><nav data-sidebar="sidebar"><a href="/dialog" data-active="true">Dialog</a></nav><main><div data-testid="page-header"><h1>Dialog</h1></div></main><div role="dialog" aria-label="New agent"><input type="text" aria-label="Name"><button>Create agent</button></div>';
  // A not-found state names the fetch it expects to 404; /gone fetches only that, /gone-extra also a second 404.
  const gone = (extra) => `<!doctype html><title>gone</title><nav data-sidebar="sidebar"><a href="/gone" data-active="true">Gone</a></nav><main><div data-testid="page-header"><h1>Document</h1></div><p role="alert" data-not-found="/v1/items/x">This document was not found.</p><script>fetch('/v1/items/x');${extra ? "fetch('/v1/items/x/text');" : ''}</script></main>`;
  // Next's default not-found screen, served with status 200: no <main>, no data-not-found marker.
  const lostHtml = '<!doctype html><html><head><title>404: This page could not be found.</title></head><body><div><h1>404</h1><div><h2>This page could not be found.</h2></div></div></body></html>';
  // A normal page whose own text says "could not be found" (a chat reply, a document line): not a not-found screen.
  const replyHtml = '<!doctype html><title>reply</title><nav data-sidebar="sidebar"><a href="/reply" data-active="true">Reply</a></nav><main><div data-testid="page-header"><h1>Chat</h1></div><p>The refund you asked about could not be found in last month\'s statement.</p></main>';
  const server = createServer((req, res) => {
    if (req.url === '/reply') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(replyHtml);
      return;
    }
    if (req.url === '/lost') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(lostHtml);
      return;
    }
    if (req.url === '/layout' || req.url === '/spaced') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(layoutPage(req.url === '/spaced' ? 16 : 0));
      return;
    }
    if (req.url === '/rows') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(rowsPage);
      return;
    }
    if (req.url === '/dialog') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(dialog);
      return;
    }
    if (req.url === '/tabs') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(tabs);
      return;
    }
    if (req.url === '/gone' || req.url === '/gone-extra') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(gone(req.url === '/gone-extra'));
      return;
    }
    if (req.url.startsWith('/v1/items/x')) {
      res.writeHead(404);
      res.end('no');
      return;
    }
    if (req.url === '/broken') {
      res.writeHead(200, { 'content-type': 'text/html' });
      res.end(broken);
      return;
    }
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
    res.end(req.url === '/clean' ? clean : html);
  });
  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const { chromium } = await import('@ops-ai/usecase-runner/harness');
  const browser = await chromium.launch();
  const page = await (await browser.newContext({ viewport: { width: 390, height: 800 } })).newPage();
  const bad = await inspect(page, `${origin}/`, { settleMs: 300 });
  const good = await inspect(page, `${origin}/clean`, { settleMs: 100 });
  const ruled = await inspect(page, `${origin}/broken`, { settleMs: 100, member: true, narrow: true });
  const tidy = await inspect(page, `${origin}/clean`, { settleMs: 100, member: true, narrow: true });
  const dialogRuled = await inspect(page, `${origin}/dialog`, { settleMs: 100, member: true, narrow: true });
  const layoutRuled = await inspect(page, `${origin}/layout`, { settleMs: 100, layout: true });
  const layoutOff = await inspect(page, `${origin}/layout`, { settleMs: 100 });
  const spaced = await inspect(page, `${origin}/spaced`, { settleMs: 100, layout: true });
  const tabbed = await inspect(page, `${origin}/tabs`, { settleMs: 100, member: true });
  const queued = await inspect(page, `${origin}/rows`, { settleMs: 100, member: true });
  const notFound = await inspect(page, `${origin}/gone`, { settleMs: 300 });
  const notFoundExtra = await inspect(page, `${origin}/gone-extra`, { settleMs: 300 });
  const lost = await inspect(page, `${origin}/lost`, { settleMs: 100 });
  const reply = await inspect(page, `${origin}/reply`, { settleMs: 100 });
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
  const hit = (check) => (ruled.shared ?? []).some((f) => f.check === check);
  const quietLines = quiet.stdout.trim().split('\n');
  const cases = [
    ['a thrown error on the page is reported', bad.errors.some((e) => e.includes('probe error'))],
    ['a request that fails is reported with its status and path', bad.failed.includes('404 /missing')],
    ['an element wider than the viewport is reported as sideways scroll', bad.scrollsSideways && bad.overflowing.some((o) => o.includes('#wide'))],
    ['every overflowing element of a row is listed with its edges and its whole row', ['#c2', '#c3'].every((id) => bad.overflowing.some((o) => o.startsWith('span' + id + '[') && ['span#c1[', 'span#c2[', 'span#c3['].every((m) => o.split('row:')[1].includes(m)) && /\.\.\d+ w200\]/.test(o)))],
    ['a control with no accessible name is counted', bad.unnamedControls === 1],
    ['a clean page is OK with nothing listed', good.ok && !good.errors.length && !good.failed.length && !good.scrollsSideways],
    ...['header', 'cell-overflow', 'number-align', 'field-contrast', 'row-tab-stops', 'pager', 'form-enter', 'sample-data', 'stuck-loading', 'sidebar-lit', 'member-write', 'phone-tabs', 'phone-list'].map((c) => [`the shared ${c} check names a page that breaks it`, hit(c)]),
    ['--layout names two boxed sections that touch in the content slot', (layoutRuled.shared ?? []).some((f) => f.check === 'card-gap')],
    ['--layout names a tab strip that scrolls with no fade over its edge', (layoutRuled.shared ?? []).some((f) => f.check === 'tabs-clipped')],
    ['--layout names a raw object printed as text', (layoutRuled.shared ?? []).some((f) => f.check === 'raw-value' && f.detail.includes('[object Object]'))],
    ['without --layout neither spacing nor raw values are checked', !(layoutOff.shared ?? []).some((f) => ['card-gap', 'raw-value', 'tabs-clipped'].includes(f.check))],
    ['--layout finds nothing on sections 16px apart', !(spaced.shared ?? []).some((f) => ['card-gap', 'raw-value', 'tabs-clipped'].includes(f.check))],
    ['form-enter names a text field that sits in a dialog outside main', (dialogRuled.shared ?? []).some((f) => f.check === 'form-enter')],
    ['a page that follows every shared rule has no shared finding at the member and phone passes', tidy.ok && (tidy.shared ?? []).length === 0],
    ['a tab named like a write (Publish checks with a count) is no member-write finding, and a plain Run now button in a tab strip still is', (tabbed.shared ?? []).some((f) => f.check === 'member-write' && f.detail.includes('Run now') && !f.detail.includes('Publish'))],
    ['a many-line field outside a form is no form-enter finding', !(queued.shared ?? []).some((f) => f.check === 'form-enter')],
    ['a row that opens a record is no member-write finding, and a write button inside a row or a tab strip still is', (queued.shared ?? []).some((f) => f.check === 'member-write' && f.detail.includes('Delete draft') && f.detail.includes('Run now') && !f.detail.includes('Run plan'))],
    ['Sync now is a member-write finding, and a plain Retry is none', (queued.shared ?? []).some((f) => f.check === 'member-write' && f.detail.includes('Sync now') && !f.detail.includes('Retry'))],
    ['the origin follows the stack offset on localhost', originOf(undefined, { OPS_PORT_OFFSET: '100' }, 'http://localhost:3016') === 'http://localhost:3116'],
    ['a local 127.0.0.1 origin is walked as localhost', originOf('http://127.0.0.1:3216', {}, 'x') === 'http://localhost:3216'],
    ['a walk prints only the failing page and one summary line, exits 1, and still writes the full report', quiet.code === 1 && quietLines.length === 2 && quietLines[0].startsWith('FAIL / admin 390 | ') && quietLines[1] === 'walk: 2 pages, 1 failed' && report.includes('/clean')],
    ['--verbose prints every page and the report path', verbose.code === 0 && /^OK {3}\/clean admin 390$/m.test(verbose.stdout) && verbose.stdout.includes('report: ') && verbose.stdout.includes('walk: 1 pages, 0 failed')],
    ['a 404 on the fetch a shown not-found state names is no finding', notFound.ok],
    ['a 404 on any other fetch beside a not-found state is still a finding', !notFoundExtra.ok && notFoundExtra.failed.includes('404 /v1/items/x/text')],
    ['a page showing the not-found screen with a 200 status is a finding', !lost.ok],
    ['a real page whose text says "could not be found" is no finding', reply.ok],
    ['a spilled cell is named by its column header', (ruled.shared ?? []).some((f) => f.check === 'cell-overflow' && f.detail.includes('column "Name"'))],
    ["React's development timing error is no finding, and the page's own error still is", bad.errors.length === 1 && bad.errors[0].includes('probe error')],
    ['a walk that cannot start says why in one line and exits 2', unready.code === 2 && unready.stdout === '' && unready.stderr.trim().split('\n').length === 1 && unready.stderr.startsWith('ui_walk: ')],
  ];
  for (const [name, ok] of cases) console.log(`${ok ? 'PASS' : 'FAIL'} ${name}`);
  return cases.every(([, ok]) => ok) ? 0 : 1;
}

if (args.includes('--help') || args.includes('-h')) {
  console.log('usage: node scripts/agents/ui_walk.mjs --routes /a /b [--as admin,member] [--widths 1440,390] [--states] [--layout] [--theme light|dark] [--origin URL] [--roles-env FILE] [--out DIR] [--verbose] | --self-test');
  process.exit(0);
}
const testing = args.includes('--self-test');
const code = testing ? await selfTest() : await walk().catch((e) => (console.error(`ui_walk: ${e.message}`), 2));
// The harness lists the browser's own notes (page errors, refused calls) on any non-zero exit; each is already in a
// FAIL line, so a quiet walk drops them to keep to the failing pages and the summary.
if (!testing && !verbose) process.removeAllListeners('exit');
process.exit(code);
