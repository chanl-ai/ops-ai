#!/usr/bin/env node
// UI sweep of the console as admin: every static console route plus one sample record per dynamic route, at 1440 and
// 390, light and dark. One headless browser per variant, one page each, no clicks and no typing except the sign-in
// form. Prints only what failed and one summary line; screenshots go to <out>/shots, every result to <out>/results.json.
//
//   node apps/console/scripts/ui-sweep.mjs [--origin URL] [--out DIR] [--routes /a /b] [--variants 1440:light,390:light]
//                                           [--check] [--only card-gap,raw-id] [--write-baseline]
//
// The install under test needs the risk_area and sample_settings flags on (OPS_FLAGS=risk_area,sample_settings), or
// the pages behind them answer "not found" and are skipped: a flag-gated page that is not found is a finding only
// when the flags are on (--flags-on). `--check` exits 1 for any finding of a gated kind (see GATED); the other kinds
// are printed as information.
import { mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = fileURLToPath(new URL('.', import.meta.url));
const ROOT = resolve(here, '../../..');
const { chromium } = createRequire(join(ROOT, 'packages/usecase-runner/package.json'))('playwright');

const args = process.argv.slice(2);
const flag = (n, d) => {
  const i = args.indexOf(`--${n}`);
  return i < 0 ? d : args[i + 1];
};
const list = (n) => {
  const i = args.indexOf(`--${n}`);
  if (i < 0) return null;
  const v = [];
  for (let j = i + 1; j < args.length && !args[j].startsWith('--'); j++) v.push(args[j]);
  return v;
};
const OUT = flag('out', join(ROOT, '.logs/ui-sweep'));
const ORIGIN = flag('origin', 'http://localhost:3016');
const CHECK = args.includes('--check');
const FLAGS_ON = args.includes('--flags-on');
const ONLY = (flag('only', '') || '').split(',').filter(Boolean);
const VARIANTS = flag('variants', '1440:light,1440:dark,390:light,390:dark')
  .split(',')
  .map((v) => ({ width: Number(v.split(':')[0]), theme: v.split(':')[1] }));
// Kinds that fail --check: each is a defect class with a shared fix, so none is allowed back.
const GATED = new Set(['card-gap', 'tabs-clipped', 'not-found', 'raw-value']);
const SHOTS = join(OUT, 'shots');
mkdirSync(SHOTS, { recursive: true });

const APP = join(ROOT, 'apps/console/src/app');

// Routes, from the page files: static pages as they are, dynamic ones as patterns that harvested links fill in.
function pageFiles(dir) {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) return pageFiles(p);
    return name === 'page.tsx' ? [p] : [];
  });
}
function routeTable() {
  const rel = pageFiles(APP)
    .map((f) => '/' + relative(APP, f).replace(/(^|\/)page\.tsx$/, ''))
    .map((r) => r.replace(/\/\([^)]+\)/g, '').replace(/\/$/, '') || '/');
  const skip = (r) => r.startsWith('/dev') || /^\/(signup|sso|forgot-password|login|oauth|mfa|invite|reset-password)/.test(r) || r.startsWith('/forms/') || r.startsWith('/connections/sign-in');
  const stat = rel.filter((r) => !r.includes('[') && !skip(r));
  const dyn = rel.filter((r) => r.includes('[') && !skip(r));
  return { stat: [...new Set(stat)].sort(), dyn: [...new Set(dyn)].sort() };
}
const { stat: STATIC, dyn: DYNAMIC } = routeTable();
const dynRegex = (p) => new RegExp('^' + p.replace(/\[[^\]]+\]/g, '[^/]+') + '$');
const DYN = DYNAMIC.map((p) => ({ pattern: p, re: dynRegex(p), sample: null }));
// A static page that a dynamic pattern's regex would also match (/build/agents/describe vs /build/agents/[id]) is not a sample.
const isStatic = (path) => STATIC.includes(path);

/** Runs in the page. Returns every finding of the sweep's six checks plus the facts the cross-page checks compare. */
function pageChecks(opts) {
  const out = [];
  const add = (kind, detail, extra = {}) => out.push({ kind, detail: String(detail).slice(0, 260), ...extra });
  const rect = (el) => el.getBoundingClientRect();
  const visible = (el) => {
    const r = rect(el);
    if (r.width <= 0 || r.height <= 0) return false;
    const cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0';
  };
  const hasClass = (el, re) => re.test(typeof el.className === 'string' ? el.className : '');
  const label = (el) => {
    const t = el.getAttribute('data-testid');
    const cls = typeof el.className === 'string' ? el.className.split(/\s+/).filter(Boolean).slice(0, 3).join('.') : '';
    const txt = (el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 28);
    return `${el.tagName.toLowerCase()}${t ? `[${t}]` : ''}${cls ? '.' + cls : ''}${txt ? ` "${txt}"` : ''}`;
  };
  const main = document.querySelector('main') ?? document.body;
  const inShell = (el) => !!el.closest('[data-sidebar="sidebar"], [data-sidebar="rail"], [role="dialog"], [data-radix-popper-content-wrapper], [data-sonner-toaster], nextjs-portal');
  const pathname = location.pathname;
  const fullShell = pathname === '/chat' || pathname.startsWith('/chat/') || /^\/build\/workflows\/(?!definitions(\/|$))[^/]+$/.test(pathname);

  // Scroll container of the page: the main element clips (overflow hidden); the content scrolls in a descendant.
  const clipAncestors = (el) => {
    const list = [];
    for (let p = el.parentElement; p && p !== document.documentElement; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (cs.overflowX !== 'visible') list.push(p);
    }
    return list;
  };

  // 1. Horizontal scroll and content cut by a clipping parent.
  const root = document.scrollingElement ?? document.documentElement;
  const scrollers = [main, ...main.querySelectorAll('*')].filter((e) => {
    const cs = getComputedStyle(e);
    return /(auto|scroll)/.test(cs.overflowX) && e.scrollWidth > e.clientWidth + 1 && e.clientWidth > 200 && !e.querySelector('table') && !e.closest('table, [data-slot="tabs-list"], pre, code, [data-testid="page-tabs-row"], .page-tabs-row, .scroll-edge-x');
  });
  if (root.scrollWidth > innerWidth + 1) add('hscroll', `page scrolls sideways: scrollWidth ${root.scrollWidth} > viewport ${innerWidth}`);
  for (const s of scrollers) add('hscroll', `scroll container scrolls sideways: ${label(s)} sw=${s.scrollWidth} cw=${s.clientWidth}`);
  const clipBox = (() => {
    const m = rect(main);
    return { l: m.left, r: m.right };
  })();
  if (!fullShell) {
    const off = [...main.querySelectorAll('*')].filter((el) => {
      if (!visible(el) || inShell(el)) return false;
      const cs = getComputedStyle(el);
      if (cs.position === 'fixed') return false;
      const r = rect(el);
      if (r.right <= clipBox.r + 1) return false;
      // Inside its own scrolling or clipping container that ends before the edge: not a finding.
      const clip = clipAncestors(el).find((a) => a !== main && !/^(visible)$/.test(getComputedStyle(a).overflowX) && rect(a).right <= clipBox.r + 1);
      if (clip) return false;
      return !el.closest('svg') || el.tagName === 'svg';
    });
    const outer = off.filter((el) => !off.includes(el.parentElement));
    for (const el of outer.slice(0, 4)) add('hscroll', `content runs past the right edge (cut by the page frame): ${label(el)} right=${Math.round(rect(el).right)} edge=${Math.round(clipBox.r)}`);
  }

  // 2. Sibling cards with no gap.
  const cardSel = '[data-slot="card"], section.rounded-lg.border, div.rounded-lg.border.bg-card, div.rounded-xl.border.bg-card, section.rounded-xl.border, [data-testid$="-card"], [data-testid^="card-"]';
  const cards = [...document.querySelectorAll(cardSel)].filter((el) => visible(el) && !inShell(el) && rect(el).width >= 120 && rect(el).height >= 28);
  const outerCards = cards.filter((el) => !cards.some((o) => o !== el && o.contains(el)));
  let gapFinds = 0;
  for (let i = 0; i < outerCards.length && gapFinds < 6; i++) {
    for (let j = i + 1; j < outerCards.length && gapFinds < 6; j++) {
      const a = rect(outerCards[i]);
      const b = rect(outerCards[j]);
      const hOverlap = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const vOverlap = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      const [up, down] = a.top <= b.top ? [a, b] : [b, a];
      const vgap = down.top - up.bottom;
      const [lf, rt] = a.left <= b.left ? [a, b] : [b, a];
      const hgap = rt.left - lf.right;
      const wide = hOverlap > 0.5 * Math.min(a.width, b.width);
      const tall = vOverlap > 0.5 * Math.min(a.height, b.height);
      if (wide && vgap < 4 && vgap > -Math.min(a.height, b.height) * 0.5) {
        add('card-gap', `cards touch or overlap vertically (gap ${Math.round(vgap)}px): ${label(outerCards[i])} / ${label(outerCards[j])}`, { gap: Math.round(vgap), axis: 'v' });
        gapFinds++;
      } else if (tall && hgap < 4 && hgap > -Math.min(a.width, b.width) * 0.5) {
        add('card-gap', `cards touch or overlap sideways (gap ${Math.round(hgap)}px): ${label(outerCards[i])} / ${label(outerCards[j])}`, { gap: Math.round(hgap), axis: 'h' });
        gapFinds++;
      }
    }
  }

  // 2b. Stacked sections of the page's content slot that touch: any two neighbours with a box of their own.
  let stackGaps = [];
  const slot = document.querySelector('[data-testid="page-content"]');
  if (slot) {
    const boxed = (el) => {
      const cs = getComputedStyle(el);
      const bordered = ['Top', 'Right', 'Bottom', 'Left'].some((side) => parseFloat(cs[`border${side}Width`]) > 0);
      const filled = cs.backgroundColor !== 'rgba(0, 0, 0, 0)' && cs.backgroundColor !== 'transparent';
      return bordered || filled;
    };
    const kids = [...slot.children].filter((k) => visible(k) && rect(k).height >= 24 && rect(k).width >= 120);
    stackGaps = kids.slice(1).map((k, i) => Math.round(rect(k).top - rect(kids[i]).bottom));
    for (let i = 0; i < kids.length - 1; i++) {
      const up = rect(kids[i]);
      const down = rect(kids[i + 1]);
      const vgap = down.top - up.bottom;
      if (vgap < 4 && vgap > -up.height * 0.5 && (boxed(kids[i]) || boxed(kids[i + 1])) && Math.min(up.right, down.right) - Math.max(up.left, down.left) > 0.5 * Math.min(up.width, down.width)) {
        add('card-gap', `stacked sections touch (gap ${Math.round(vgap)}px): ${label(kids[i])} / ${label(kids[i + 1])}`, { gap: Math.round(vgap), axis: 'v', sub: 'stack' });
      }
    }
  }

  // 2c. A tab strip that scrolls sideways with no fade over its edge, so nothing says more tabs sit past it.
  for (const strip of main.querySelectorAll('[role="tablist"], .page-tabs-row')) {
    if (!visible(strip) || inShell(strip) || strip.scrollWidth <= strip.clientWidth + 1) continue;
    const host = strip.closest('.relative') ?? strip.parentElement;
    const faded = strip.closest('.scroll-edge-x, .page-tabs-row') || [...(host?.querySelectorAll('[data-testid$="edge-fade"], [aria-hidden="true"].pointer-events-none') ?? [])].some((f) => parseFloat(getComputedStyle(f).opacity) > 0.5);
    if (!faded) add('tabs-clipped', `tab strip runs past its edge with no fade: ${label(strip)} sw=${strip.scrollWidth} cw=${strip.clientWidth}`);
  }

  // 3. Text overflowing its box, and text cut off.
  let textFinds = 0;
  const boxOf = (el) => {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const cs = getComputedStyle(p);
      const bg = cs.backgroundColor;
      const filled = bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent';
      const bordered = ['Top', 'Right', 'Bottom', 'Left'].some((s) => parseFloat(cs[`border${s}Width`]) > 0);
      if (cs.overflowX !== 'visible' || filled || bordered) return p;
    }
    return null;
  };
  for (const el of main.querySelectorAll('*')) {
    if (textFinds >= 8) break;
    if (!visible(el) || inShell(el) || el.closest('svg, pre, code, table, [data-slot="tabs-list"], .scroll-edge-x, [data-testid="page-tabs-row"]')) continue;
    const own = [...el.childNodes].filter((n) => n.nodeType === 3 && n.textContent.trim().length > 0);
    if (!own.length) continue;
    const cs = getComputedStyle(el);
    if (el.closest('.sr-only, [hidden], [aria-hidden="true"]') || el.clientWidth === 1) continue;
    const ellipsis = cs.textOverflow === 'ellipsis';
    const clamp = cs.webkitLineClamp && cs.webkitLineClamp !== 'none';
    const hiddenX = cs.overflowX === 'hidden' || cs.overflowX === 'clip';
    if (!ellipsis && !clamp && hiddenX && el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1) {
      add('text-overflow', `text cut off at the box edge (overflow hidden, no ellipsis): ${label(el)} sw=${el.scrollWidth} cw=${el.clientWidth}`, { sub: 'cut' });
      textFinds++;
      continue;
    }
    if (!clamp && cs.overflowY === 'hidden' && el.clientHeight > 0 && el.scrollHeight > el.clientHeight + 2 && !ellipsis) {
      add('text-overflow', `text cut off at the bottom: ${label(el)} sh=${el.scrollHeight} ch=${el.clientHeight}`, { sub: 'cut' });
      textFinds++;
      continue;
    }
    if (ellipsis || clamp) continue;
    // Spilling past its own box or past the box that contains it.
    const range = document.createRange();
    let maxRight = -Infinity;
    for (const n of own) {
      range.selectNodeContents(n);
      for (const rr of range.getClientRects()) maxRight = Math.max(maxRight, rr.right);
    }
    const box = boxOf(el);
    const er = rect(el);
    if (cs.display !== 'inline' && el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1 && cs.overflowX === 'visible') {
      add('text-overflow', `text spills out of its element: ${label(el)} sw=${el.scrollWidth} cw=${el.clientWidth}`, { sub: 'spill' });
      textFinds++;
    } else if (box && maxRight > rect(box).right + 1 && !clipAncestors(el).some((a) => a === box && /(auto|scroll)/.test(getComputedStyle(a).overflowX))) {
      add('text-overflow', `text runs past its container's edge: ${label(el)} text right=${Math.round(maxRight)} container=${Math.round(rect(box).right)} (${label(box)})`, { sub: 'spill' });
      textFinds++;
    } else if (maxRight > innerWidth + 1 && !fullShell) {
      add('text-overflow', `text runs past the viewport: ${label(el)} right=${Math.round(maxRight)}`, { sub: 'spill' });
      textFinds++;
    } else if (er.right > innerWidth + 1 && el.clientWidth === 0) {
      continue;
    }
  }

  // 4. Raw ids and uuids as text.
  const idRes = [
    ['uuid', /\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/i],
    ['hex id', /\b[0-9a-f]{24,64}\b/i],
    ['prefixed id', /\b(?:[a-z]{2,8})_[0-9A-Za-z]{14,}\b/],
    ['ulid', /\b[0-9A-HJKMNP-TV-Z]{26}\b/],
    ['json path', /(^|\s)\$\.[A-Za-z_][\w.[\]]*/],
    ['raw value', /(\[object Object\]|\bundefined\b|\bNaN\b|\bnull\b(?!\w))/],
    ['template', /\{\{[^}]+\}\}|\$\{[^}]+\}/],
  ];
  const seenId = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let idFinds = 0;
  for (let n = walker.nextNode(); n && idFinds < 10; n = walker.nextNode()) {
    const text = n.textContent;
    if (!text || text.trim().length < 3) continue;
    const el = n.parentElement;
    if (!el || el.closest('script, style, noscript, textarea, input, nextjs-portal, [data-sidebar="sidebar"]') || !visible(el)) continue;
    for (const [name, re] of idRes) {
      const m = text.match(re);
      if (!m) continue;
      const key = `${name}:${m[0].trim()}`;
      if (seenId.has(key)) continue;
      seenId.add(key);
      const code = !!el.closest('code, pre, kbd, samp, [class*="font-mono"]');
      add(name === 'raw value' ? 'raw-value' : 'raw-id', `${name} shown as text: "${m[0].trim().slice(0, 60)}" in ${label(el)}${code ? ' (mono/code)' : ''}`, { sub: name, mono: code });
      idFinds++;
    }
  }

  // 5. Empty states with no message.
  const rowsBody = [...document.querySelectorAll('tbody')].filter((tb) => visible(tb) && !inShell(tb));
  for (const tb of rowsBody) {
    const rows = [...tb.querySelectorAll('tr')];
    const text = (tb.textContent || '').trim();
    if (!rows.length) add('empty-state', `empty table body with no row or message: ${label(tb.closest('table') ?? tb)}`);
    else if (!text.length) add('empty-state', `table rows with no text at all: ${label(tb.closest('table') ?? tb)} (${rows.length} rows)`);
  }
  for (const el of document.querySelectorAll('[data-testid*="empty"]')) {
    if (!visible(el) || inShell(el)) continue;
    if ((el.textContent || '').trim().length < 4) add('empty-state', `empty-state element with no text: ${label(el)}`);
  }
  for (const c of outerCards) {
    const hasMedia = c.querySelector('img, svg, canvas, input, button, select, textarea, a, video, iframe, [role]');
    if (!(c.textContent || '').trim().length && !hasMedia) add('empty-state', `card with nothing in it: ${label(c)} ${Math.round(rect(c).width)}x${Math.round(rect(c).height)}`);
  }
  for (const ul of document.querySelectorAll('main ul, main ol, main [role="list"]')) {
    if (visible(ul) && !inShell(ul) && !ul.children.length && ul.getClientRects().length && rect(ul).height > 0) add('empty-state', `list with no items and no message: ${label(ul)}`);
  }
  if (!fullShell) {
    const header = document.querySelector('[data-testid="page-header"]');
    const clone = main.cloneNode(true);
    clone.querySelectorAll('[data-testid="page-header"], [data-testid="page-tabs-row"], .page-tabs-row, [aria-hidden="true"], script, style').forEach((e) => e.remove());
    const bodyText = (clone.textContent || '').replace(/\s+/g, ' ').trim();
    const controls = main.querySelectorAll('input, button, textarea, select, a[href], table, canvas, svg:not([aria-hidden="true"])').length;
    if (bodyText.length < 12 && !(header && controls > 6)) add('empty-state', `page body below the header has no text (${bodyText.length} chars, ${controls} controls)`, { sub: 'blank-body' });
  }

  // 6. Misaligned headers and controls.
  const ph = document.querySelector('[data-testid="page-header"]');
  let header = null;
  if (ph) {
    const h1 = ph.querySelector('[data-testid="page-title"]') ?? ph.querySelector('h1');
    const desc = ph.querySelector('[data-testid="page-description"]');
    const actions = ph.querySelector('[data-testid="page-actions"]');
    const iconBox = ph.querySelector('[data-testid="page-back-icon"]') ?? ph.querySelector('div.h-14.w-14');
    const mr = rect(main);
    const r = (el) => (el ? rect(el) : null);
    const hr = rect(ph);
    const h1r = r(h1);
    const dr = r(desc);
    const ar = r(actions);
    const ir = r(iconBox);
    const aVisible = actions && ar && ar.width > 0 && ar.height > 0 && actions.children.length > 0 && [...actions.querySelectorAll('button, a')].some(visible);
    header = {
      left: Math.round(hr.left - mr.left),
      top: Math.round(hr.top - mr.top),
      titleLeft: h1r ? Math.round(h1r.left - mr.left) : null,
      titleTop: h1r ? Math.round(h1r.top - hr.top) : null,
      descLeft: dr ? Math.round(dr.left - mr.left) : null,
      iconLeft: ir ? Math.round(ir.left - mr.left) : null,
      iconTop: ir ? Math.round(ir.top - hr.top) : null,
      iconH: ir ? Math.round(ir.height) : null,
      height: Math.round(hr.height),
      actionsTop: aVisible ? Math.round(ar.top - hr.top) : null,
      actionsBottom: aVisible ? Math.round(ar.bottom - hr.top) : null,
      actionsLeft: aVisible ? Math.round(ar.left - mr.left) : null,
      actionsRightGap: aVisible ? Math.round(mr.right - ar.right) : null,
      headerRightGap: Math.round(mr.right - hr.right),
      h1Size: h1 ? getComputedStyle(h1).fontSize : null,
    };
    if (h1r && dr && Math.abs(h1r.left - dr.left) > 1) add('header-align', `title left edge ${Math.round(h1r.left)} differs from description left edge ${Math.round(dr.left)}`);
    if (ir && h1r && Math.abs(ir.top - h1r.top) > 10) add('header-align', `icon top ${Math.round(ir.top - hr.top)} is not on the title line (title top ${Math.round(h1r.top - hr.top)})`);
    if (aVisible && h1r && innerWidth >= 640 && ar.top > hr.top + 2 && ar.bottom < hr.bottom - 2 && Math.abs((ar.top + ar.bottom) / 2 - (hr.top + hr.bottom) / 2) > 8) add('header-align', `actions are not centred on the header row (actions mid ${Math.round((ar.top + ar.bottom) / 2 - hr.top)} vs header mid ${Math.round(hr.height / 2)})`);
    const hs = [...ph.querySelectorAll('h1')].filter(visible);
    if (hs.length !== 1) add('header-align', `${hs.length} h1 headings in the header, want one`);
  } else if (!fullShell && !/not found|something went wrong/i.test(document.title)) {
    add('header-align', 'no PageLayout header on the page', { sub: 'no-header' });
  }
  // Controls that share a row but not a line.
  const ctlSel = 'button, a[role="button"], input:not([type=hidden]):not([type=checkbox]):not([type=radio]), select, [role="combobox"], [data-slot="select-trigger"]';
  let ctlFinds = 0;
  for (const row of main.querySelectorAll('div, header, nav, form, fieldset')) {
    if (ctlFinds >= 6) break;
    if (!visible(row) || inShell(row)) continue;
    const cs = getComputedStyle(row);
    if (!/flex|grid/.test(cs.display) || (cs.display.includes('flex') && /column/.test(cs.flexDirection))) continue;
    if (row.closest('[data-slot="input-group"]') || row.querySelector('input.bg-transparent')) continue;
    const kids = [...row.children].filter((k) => visible(k) && (k.matches(ctlSel) || (k.children.length <= 2 && k.querySelector(ctlSel) && k.querySelectorAll(ctlSel).length === 1))).map((k) => (k.matches(ctlSel) ? k : k.querySelector(ctlSel)));
    if (kids.length < 2) continue;
    const rs = kids.map((k) => rect(k));
    for (let i = 0; i < rs.length - 1 && ctlFinds < 6; i++) {
      const a = rs[i];
      const b = rs[i + 1];
      const overlap = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (overlap < 0.4 * Math.min(a.height, b.height)) continue;
      const dc = Math.abs((a.top + a.bottom) / 2 - (b.top + b.bottom) / 2);
      const dh = Math.abs(a.height - b.height);
      if (dc > 2.5 || dh > 8) {
        add('control-align', `controls on one row are not on one line (centres ${dc.toFixed(1)}px apart, heights ${Math.round(a.height)} vs ${Math.round(b.height)}): ${label(kids[i])} | ${label(kids[i + 1])}`, { dc: +dc.toFixed(1), dh: Math.round(dh) });
        ctlFinds++;
        break;
      }
    }
  }

  // Facts and error text.
  const bodyText = (main.innerText || '').replace(/\s+/g, ' ');
  const errorText = bodyText.match(/(something went wrong|failed to load|could not load|unexpected error|404|this page could not be found)/i)?.[0] ?? '';
  return {
    findings: out,
    stackGaps,
    header,
    errorText,
    title: document.title,
    dark: document.documentElement.classList.contains('dark'),
    h1: document.querySelectorAll('h1').length,
    mainLeft: Math.round(rect(main).left),
    docWidth: root.scrollWidth,
    links: [...new Set([...document.querySelectorAll('a[href^="/"]')].map((a) => new URL(a.href).pathname))],
  };
}

async function signIn(page) {
  await page.goto(`${ORIGIN}/login`, { waitUntil: 'domcontentloaded', timeout: 60_000 });
  await page.getByLabel('Email').waitFor({ state: 'visible', timeout: 60_000 });
  await page.getByLabel('Email').fill('p.shah@harborpine.example');
  await page.getByLabel('Password').fill('northfield-demo');
  await page.getByRole('button', { name: /^Sign in/ }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
}

const slugOf = (route) => (route.replace(/^\//, '').replace(/[^a-z0-9]+/gi, '-').replace(/^-|-$/g, '') || 'home');

// The page scrolls inside main (which clips); a screenshot of the whole page needs the window as tall as the content.
async function contentHeight(page) {
  return page.evaluate(() => {
    const main = document.querySelector('main');
    let best = 0;
    if (!main) return innerHeight;
    for (const e of [main, ...main.querySelectorAll('*')]) {
      const cs = getComputedStyle(e);
      if (/(auto|scroll)/.test(cs.overflowY) && e.scrollHeight > e.clientHeight + 4 && e.clientHeight > 150) best = Math.max(best, e.scrollHeight - e.clientHeight);
    }
    return innerHeight + best;
  });
}

// Waits for the network to go quiet, the address to stop changing (client-side redirects) and the skeletons to go.
async function settle(page) {
  // The dev server keeps a socket open, so the network never goes fully idle: a short cap, then the skeleton and address checks decide.
  await page.waitForLoadState('networkidle', { timeout: 2_500 }).catch(() => {});
  let last = page.url();
  let stableSince = Date.now();
  const end = Date.now() + 9_000;
  while (Date.now() < end) {
    await page.waitForTimeout(250);
    if (page.url() !== last) {
      last = page.url();
      stableSince = Date.now();
      await page.waitForLoadState('networkidle', { timeout: 2_500 }).catch(() => {});
      continue;
    }
    const waiting = await page.evaluate(() => [...document.querySelectorAll('[data-slot="skeleton"], [aria-busy="true"]')].filter((e) => e.getClientRects().length).length).catch(() => 1);
    if (!waiting && Date.now() - stableSince >= 700) return;
  }
}

async function visit(page, ctxInfo, route, label, results) {
  const { width, theme } = ctxInfo;
  const url = ORIGIN + route;
  let status = 0;
  const failed = [];
  const onResp = (r) => r.status() >= 400 && failed.push(`${r.status()} ${new URL(r.url()).pathname}`);
  page.on('response', onResp);
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const res = await page.goto(url, { waitUntil: 'load', timeout: 60_000 });
      status = res?.status() ?? 0;
      await settle(page);
      break;
    } catch (e) {
      if (attempt) failed.push(`goto ${String(e.message).slice(0, 80)}`);
      await page.waitForTimeout(1500);
    }
  }
  page.off('response', onResp);
  const finalPath = new URL(page.url()).pathname + new URL(page.url()).search;
  const stuck = await page.evaluate(() => [...document.querySelectorAll('[data-slot="skeleton"], [aria-busy="true"]')].filter((e) => e.getClientRects().length).length).catch(() => 0);
  let facts;
  for (let attempt = 0; attempt < 3 && !facts; attempt++) {
    facts = await page.evaluate(pageChecks, {}).catch(async () => {
      await settle(page);
      return undefined;
    });
  }
  facts ??= { findings: [{ kind: 'script', detail: 'evaluate failed three times (page kept navigating)' }], header: null, errorText: '', title: '', dark: false, h1: 0, links: [] };
  if (stuck) facts.findings.push({ kind: 'loading', detail: `${stuck} loading placeholders still showing after 12s` });
  if (FLAGS_ON && /could not be found|not found/i.test(`${facts.title} ${facts.errorText}`) && status !== 0) facts.findings.push({ kind: 'not-found', detail: `${route} answers not found with the flags on` });
  const redirected = finalPath.split('?')[0] !== route.split('?')[0];
  const shot = `${slugOf(label)}-${width}-${theme}.png`;
  let shotTaken = false;
  if (!redirected || !results.shotsFor.has(`${finalPath}|${width}|${theme}`)) {
    const h = await contentHeight(page).catch(() => 1000);
    const target = Math.min(Math.max(h, 1000), 6000);
    if (target !== 1000) await page.setViewportSize({ width, height: target });
    await page.waitForTimeout(150);
    await page.screenshot({ path: join(SHOTS, shot) }).catch(() => {});
    if (target !== 1000) await page.setViewportSize({ width, height: 1000 });
    shotTaken = true;
    results.shotsFor.add(`${finalPath}|${width}|${theme}`);
  }
  return { route, label, finalPath, redirected, status, width, theme, themeApplied: facts.dark === (theme === 'dark'), failed: [...new Set(failed)].slice(0, 4), shot: shotTaken ? shot : null, ...facts };
}

async function main_() {
  const browser = await chromium.launch();
  const all = []; // every page result
  const shotsFor = new Set();
  let routeList = [];
  const only = list('routes');
  try {
    const open = async (v) => {
      const ctx = await browser.newContext({ viewport: { width: v.width, height: 1000 }, reducedMotion: 'reduce', deviceScaleFactor: 1, colorScheme: v.theme });
      await ctx.addInitScript((t) => {
        try {
          localStorage.setItem('theme', t);
        } catch {}
      }, v.theme);
      const page = await ctx.newPage();
      await signIn(page);
      return { ctx, page };
    };
    const kinds = new Map();
    // The first variant discovers the routes; the others then walk that list side by side, one page each, in the same browser.
    {
      const v = VARIANTS[0];
      const { ctx, page } = await open(v);
      const vi = 0;
      if (vi === 0) {
        // Discovery pass at the first variant: static routes first, each page's links fill the dynamic patterns, then the samples (whose links fill nested ones).
        const queue = only ? [...only] : [...STATIC];
        const visited = new Set();
        const harvest = (links) => {
          for (const l of links) {
            if (isStatic(l)) continue;
            for (const d of DYN) if (!d.sample && d.re.test(l)) d.sample = l;
          }
        };
        let guard = 0;
        while (queue.length && guard++ < 400) {
          const route = queue.shift();
          if (visited.has(route)) continue;
          visited.add(route);
          const r = await visit(page, v, route, route, { shotsFor });
          r.kind = DYN.some((d) => d.sample === route) ? 'record' : 'page';
          all.push(r);
          routeList.push(route);
          harvest(r.links ?? []);
          if (!queue.length && !only) {
            for (const d of DYN) if (d.sample && !visited.has(d.sample) && !queue.includes(d.sample)) queue.push(d.sample);
          }
          if (all.length % 10 === 0) console.log(`variant ${v.width} ${v.theme}: ${all.length} pages`);
        }
        const missing = DYN.filter((d) => !d.sample).map((d) => d.pattern);
        writeFileSync(join(OUT, 'dynamic-samples.json'), JSON.stringify({ samples: DYN.filter((d) => d.sample).map((d) => ({ pattern: d.pattern, sample: d.sample })), missing }, null, 1));
      }
      await ctx.close();
      writeFileSync(join(OUT, 'results.json'), JSON.stringify(all, null, 1));
      console.log(`done variant ${v.width} ${v.theme}: ${all.length} results so far`);
    }
    await Promise.all(
      VARIANTS.slice(1).map(async (v) => {
        const { ctx, page } = await open(v);
        for (const route of routeList) {
          const r = await visit(page, v, route, route, { shotsFor });
          r.kind = all.find((x) => x.route === route)?.kind ?? 'page';
          all.push(r);
          if (all.length % 40 === 0) console.log(`${all.length} page loads`);
        }
        await ctx.close();
        writeFileSync(join(OUT, 'results.json'), JSON.stringify(all, null, 1));
        console.log(`done variant ${v.width} ${v.theme}: ${all.length} results so far`);
      }),
    );
  } finally {
    await browser.close();
  }
  writeFileSync(join(OUT, 'results.json'), JSON.stringify(all, null, 1));
  const seen = (r) => r.findings.filter((f) => !ONLY.length || ONLY.includes(f.kind));
  const byKind = new Map();
  for (const r of all) {
    for (const f of seen(r)) {
      const row = byKind.get(f.kind) ?? { count: 0, routes: new Set() };
      row.count++;
      row.routes.add(r.route);
      byKind.set(f.kind, row);
      if (GATED.has(f.kind) || ONLY.length) console.log(`FAIL ${f.kind} ${r.route} ${r.width}/${r.theme}: ${f.detail}`);
    }
  }
  const gated = [...byKind].filter(([k]) => GATED.has(k));
  console.log(`sweep: ${routeList.length} routes, ${all.length} page loads; ` + ([...byKind].map(([k, v]) => `${k} ${v.count} on ${v.routes.size} routes`).join(', ') || 'no findings'));
  if (CHECK && gated.length) process.exit(1);
}

main_().catch((e) => {
  console.error('sweep failed:', e);
  process.exit(2);
});
