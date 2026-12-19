// What a take draws over the console: the caption bar and the outline around the thing it is talking about.
import { existsSync, readFileSync } from 'node:fs';
import { dirname, extname, resolve } from 'node:path';

export const PAD = 6;
// An element inside a row or card is framed as the whole row: a viewer reads "this item", not the text inside it.
const ROW = 'li, tr, [role="listitem"], [role="row"], [data-slot="card"]';

const CSS = `
#__story-caption{position:fixed;left:50%;bottom:36px;transform:translateX(-50%);z-index:2147483647;max-width:880px;
 padding:14px 22px;border-radius:12px;background:rgba(17,24,39,.92);color:#fff;font:500 19px/1.4 system-ui,-apple-system,sans-serif;
 box-shadow:0 10px 30px rgba(0,0,0,.3);pointer-events:none;text-align:center;opacity:0;transition:opacity .25s ease-out}
#__story-caption.on{opacity:1}
#__story-caption small{display:block;font-size:13px;opacity:.7;margin-bottom:2px;letter-spacing:.04em;text-transform:uppercase}
#__story-hl{position:fixed;z-index:2147483646;border:3px solid #f59e0b;border-radius:8px;box-shadow:0 0 0 6px rgba(245,158,11,.25);
 pointer-events:none;transition:all .2s ease-out}`;

/**
 * The rectangle to outline for an element's `box` in a window, padded by `pad` and kept inside the window; or the
 * reason it cannot be framed whole: the element is wider or taller than the window, or still cut off by an edge.
 */
export function planFrame(box, viewport, pad = PAD) {
  if (!box) return { ok: false, reason: 'the element has no box' };
  if (box.width > viewport.width || box.height > viewport.height) {
    return { ok: false, reason: `${Math.round(box.width)}x${Math.round(box.height)} does not fit a ${viewport.width}x${viewport.height} window` };
  }
  if (box.x < 0 || box.y < 0 || box.x + box.width > viewport.width || box.y + box.height > viewport.height) {
    return { ok: false, reason: 'still cut off by the window edge after scrolling' };
  }
  const x = Math.max(0, box.x - pad);
  const y = Math.max(0, box.y - pad);
  const right = Math.min(viewport.width, box.x + box.width + pad);
  const bottom = Math.min(viewport.height, box.y + box.height + pad);
  return { ok: true, rect: { x, y, width: right - x, height: bottom - y } };
}

// ---- brand -----------------------------------------------------------------------------------------------------
// A brand file recolours the caption and outline and puts a logo and the names on screen. With none loaded nothing below
// runs and the page gets exactly CSS above.
const LOGO_TYPES = { '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif' };
const HEX = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i;
let brand = null;

/** Reads and checks a brand file; every refusal reads `FAIL brand <file>: <why>`. A relative `logo` is read from beside the file. */
export function loadBrand(file) {
  const refuse = (why) => {
    throw new Error(`FAIL brand ${file}: ${why}`);
  };
  if (!existsSync(file)) refuse('no such file');
  let raw;
  try {
    raw = JSON.parse(readFileSync(file, 'utf8'));
  } catch (e) {
    refuse(`not readable JSON (${String(e?.message ?? e).split('\n')[0]})`);
  }
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) refuse('expected a JSON object');
  for (const key of ['productName', 'companyName']) {
    if (typeof raw[key] !== 'string' || !raw[key].trim()) refuse(`${key} must be a non-empty string`);
  }
  for (const key of ['primary', 'accent']) {
    if (typeof raw[key] !== 'string' || !HEX.test(raw[key])) refuse(`${key} must be a hex colour such as #1a2b3c`);
  }
  let logoUrl = null;
  if (raw.logo != null) {
    if (typeof raw.logo !== 'string') refuse('logo must be a path');
    const logo = resolve(dirname(file), raw.logo);
    if (!existsSync(logo)) refuse(`logo ${logo} does not exist`);
    const type = LOGO_TYPES[extname(logo).toLowerCase()];
    if (!type) refuse(`logo ${logo} is not one of ${Object.keys(LOGO_TYPES).join(', ')}`);
    // Embedded, so the page needs no server for it.
    logoUrl = `data:${type};base64,${readFileSync(logo).toString('base64')}`;
  }
  if (raw.appName != null && (typeof raw.appName !== 'string' || !raw.appName.trim())) refuse('appName must be a non-empty string');
  return { file, productName: raw.productName.trim(), companyName: raw.companyName.trim(), appName: raw.appName?.trim() ?? null, primary: raw.primary, accent: raw.accent, logoUrl };
}

/** The brand every caption, outline and corner logo after this call is drawn in; null draws as before. */
export function useBrand(next) {
  brand = next;
}

// A plain take draws nothing over the console: no caption, outline or corner logo. Steps still scroll and wait.
let plain = false;
export function usePlain(next) {
  plain = Boolean(next);
}

/**
 * CSS that puts `appName` just before the header search. CSS only, so React never finds a node it did not render.
 * The team avatar's logo comes from the console's own NEXT_PUBLIC_BRAND_LOGO setting, not from here.
 */
export function appBrandCss(b) {
  if (!b?.appName) return '';
  const rules = [];
  if (b.appName) {
    rules.push(
      `[data-testid="header-search"]{position:relative;overflow:visible}`,
      `[data-testid="header-search"]::before{content:${JSON.stringify(b.appName)};position:absolute;right:calc(100% + 16px);top:50%;transform:translateY(-50%);white-space:nowrap;font-size:14px;font-weight:600;color:var(--foreground);pointer-events:none}`,
    );
  }
  return rules.join('\n');
}

/** Runs in the page before any script: adds the console brand CSS once the head exists. */
export function installAppBrand(css) {
  const add = () => {
    if (document.getElementById('__app-brand')) return;
    const s = document.createElement('style');
    s.id = '__app-brand';
    s.textContent = css;
    (document.head ?? document.documentElement).appendChild(s);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', add);
  else add();
}

const channels = (hex) => {
  const h = hex.slice(1);
  const full = h.length === 3 ? [...h].map((c) => c + c).join('') : h;
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16));
};

function styles() {
  if (!brand) return CSS;
  const [r, g, b] = channels(brand.primary);
  const [ar, ag, ab] = channels(brand.accent);
  const pale = 0.299 * r + 0.587 * g + 0.114 * b > 160;
  return `${CSS}
#__story-caption{background:rgba(${r},${g},${b},.92);color:${pale ? '#111827' : '#fff'}}
#__story-caption small{color:${brand.accent};opacity:1}
#__story-caption .brand{display:block;margin-top:6px;font-size:13px;opacity:.8;letter-spacing:.04em}
#__story-hl{border-color:${brand.accent};box-shadow:0 0 0 6px rgba(${ar},${ag},${ab},.25)}
#__story-logo{position:fixed;top:16px;right:16px;height:40px;max-width:160px;object-fit:contain;z-index:2147483647;pointer-events:none}`;
}

async function addStyle(page) {
  await page.evaluate(({ css, logo }) => {
    if (!document.getElementById('__story-style')) {
      const s = document.createElement('style');
      s.id = '__story-style';
      s.textContent = css;
      document.head.appendChild(s);
    }
    if (logo && !document.getElementById('__story-logo')) {
      const img = document.createElement('img');
      img.id = '__story-logo';
      img.alt = '';
      img.src = logo;
      document.body.appendChild(img);
    }
  }, { css: styles(), logo: plain ? null : brand?.logoUrl ?? null });
}

/** Puts the brand's logo back after a page load; a page that was just opened has none of the overlay until the next caption. */
export async function brandPage(page) {
  if (brand && !plain) await addStyle(page);
}

/**
 * Scrolls the element (or the row or card around it) to the middle of the window and draws the outline there. Throws
 * `FAIL frame <locator>: <reason>` when the element cannot be framed whole, so the take fails instead of filming half a
 * box. Returns the outlined rectangle.
 */
export async function frameOf(page, locator) {
  const box = await locator.evaluate(async (el, row) => {
    const target = el.closest(row) ?? el;
    target.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const r = target.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height };
  }, ROW);
  const viewport = page.viewportSize();
  const plan = planFrame(box, viewport);
  if (!plan.ok) throw new Error(`FAIL frame ${String(locator)}: ${plan.reason}`);
  if (plain) return plan.rect;
  await addStyle(page);
  await page.evaluate((rect) => {
    document.getElementById('__story-hl')?.remove();
    const el = document.createElement('div');
    el.id = '__story-hl';
    Object.assign(el.style, { left: `${rect.x}px`, top: `${rect.y}px`, width: `${rect.width}px`, height: `${rect.height}px` });
    document.body.appendChild(el);
  }, plan.rect);
  return plan.rect;
}

export async function unframe(page) {
  await page.evaluate(() => document.getElementById('__story-hl')?.remove()).catch(() => {});
}

export async function showCaption(page, text, kicker) {
  if (plain) return;
  await addStyle(page);
  const tag = brand ? `${brand.productName} · ${brand.companyName}` : null;
  await page.evaluate(({ text, kicker, tag }) => {
    let el = document.getElementById('__story-caption');
    if (!el) {
      el = document.createElement('div');
      el.id = '__story-caption';
      document.body.appendChild(el);
    }
    el.replaceChildren();
    if (kicker) {
      const k = document.createElement('small');
      k.textContent = kicker;
      el.appendChild(k);
    }
    el.appendChild(document.createTextNode(text));
    if (tag) {
      const t = document.createElement('span');
      t.className = 'brand';
      t.textContent = tag;
      el.appendChild(t);
    }
    requestAnimationFrame(() => el.classList.add('on'));
  }, { text, kicker, tag });
}

export async function hideCaption(page) {
  await page.evaluate(() => document.getElementById('__story-caption')?.remove()).catch(() => {});
}
