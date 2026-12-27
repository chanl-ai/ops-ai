// What a take draws over the console: the caption bar and the outline around the thing it is talking about.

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

async function addStyle(page) {
  await page.evaluate((css) => {
    if (document.getElementById('__story-style')) return;
    const s = document.createElement('style');
    s.id = '__story-style';
    s.textContent = css;
    document.head.appendChild(s);
  }, CSS);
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
  await addStyle(page);
  await page.evaluate(({ text, kicker }) => {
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
    requestAnimationFrame(() => el.classList.add('on'));
  }, { text, kicker });
}

export async function hideCaption(page) {
  await page.evaluate(() => document.getElementById('__story-caption')?.remove()).catch(() => {});
}
