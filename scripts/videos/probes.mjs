// What a viewer could trip on in one frame of a take, read from the page the way a person sees it. The recorder runs
// `pageFindings` after every filmed step and `feedbackVisible` while a step runs longer than SLOW_MS; findings.py turns
// what they collect into <n>-<name>.findings.md. Nothing here changes the page.

export const SLOW_MS = 5000;

// A record id such as ag_58057dc53f31 or usr_0123456789ab, and the placeholder a redaction leaves in a reply.
const RAW_ID = '\\b(?:usr|ag|th|team|kb|mod|cred|doc|file|rev|ws|prm|case|run|pub)_[0-9a-f]{8,}\\b';
const TOKEN = '\\[(?:phone|email|account|name|person|ssn|card|address|number|date)\\]';
const ERROR_WORDS = "\\b(error|failed|could not|couldn't|unable to|denied|invalid|went wrong|not allowed)\\b";

/**
 * Findings on the page now, as {kind, severity, what}. Elements the overlay draws (`#__story-*`) are skipped, and the
 * recorder reports each `kind` and `what` once per take.
 */
export async function pageFindings(page) {
  return page
    .evaluate(
      ({ rawId, token, errorWords }) => {
        const out = [];
        const add = (kind, severity, what) => out.push({ kind, severity, what });
        const overlay = (el) => Boolean(el.closest('#__story-caption, #__story-hl, #__story-logo'));
        const shown = (el) => {
          const r = el.getBoundingClientRect();
          const s = getComputedStyle(el);
          return r.width >= 4 && r.height >= 4 && s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) > 0;
        };
        const clip = (t) => t.replace(/\s+/g, ' ').trim().slice(0, 70);
        // A scroller or clipping box that sits on screen hides what runs past its edge on purpose.
        const clippedByAncestor = (el) => {
          for (let a = el.parentElement; a && a !== document.body && a !== document.documentElement; a = a.parentElement) {
            if (getComputedStyle(a).overflowX === 'visible') continue;
            const b = a.getBoundingClientRect();
            if (b.left >= -1 && b.right <= innerWidth + 1) return true;
          }
          return false;
        };
        // The canvas turns any colour the page uses (oklch, color-mix, hsl) into sRGB bytes.
        const canvas = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
        const isRed = (color) => {
          canvas.clearRect(0, 0, 1, 1);
          canvas.fillStyle = '#000';
          canvas.fillStyle = color;
          canvas.fillRect(0, 0, 1, 1);
          const [r, g, b, a] = canvas.getImageData(0, 0, 1, 1).data;
          return a > 200 && r > 170 && g < 100 && b < 100;
        };

        const body = (document.body?.innerText ?? '').replace(/\s+/g, ' ');
        const caption = (document.getElementById('__story-caption')?.innerText ?? '').replace(/\s+/g, ' ');
        const text = caption ? body.replace(caption, '') : body;
        for (const m of new Set(text.match(new RegExp(rawId, 'gi')) ?? [])) add('privacy', 'medium', `a raw record id is on screen: ${m}`);
        for (const m of new Set(text.match(new RegExp(token, 'gi')) ?? [])) add('privacy', 'medium', `a redaction placeholder is on screen: ${m}`);

        const errorRe = new RegExp(errorWords, 'i');
        for (const el of document.querySelectorAll('body *')) {
          if (overlay(el) || !shown(el)) continue;
          const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
          const r = el.getBoundingClientRect();
          const s = getComputedStyle(el);
          if (own) {
            if ((r.right > innerWidth + 1 || r.left < -1) && !clippedByAncestor(el)) add('UX', 'medium', `text runs off the screen edge: ${clip(own)}`);
            else if (el.scrollWidth > el.clientWidth + 1 && /hidden|clip/.test(s.overflowX)) {
              if (s.textOverflow === 'ellipsis') add('UX', 'low', `text is cut off with an ellipsis: ${clip(own)}`);
              else add('UX', 'medium', `text is clipped with no ellipsis: ${clip(own)}`);
            }
            if (errorRe.test(own) && isRed(s.color)) add('bug', 'high', `a red error is on screen: ${clip(own)}`);
          }
          // An alert box also carries plain notices, so it counts only when it says something went wrong.
          const isToast = el.matches('[data-sonner-toast][data-type="error"]');
          if (isToast || (el.matches('[role="alert"]') && errorRe.test(el.innerText ?? ''))) add('bug', 'high', `an alert is on screen: ${clip(el.innerText ?? '')}`);
        }
        if (document.documentElement.scrollWidth > innerWidth + 1) add('UX', 'medium', 'the page scrolls sideways');
        return out;
      },
      { rawId: RAW_ID, token: TOKEN, errorWords: ERROR_WORDS },
    )
    .catch(() => []);
}

/** True when something on the page says it is working: a spinner, a progress bar, a busy region or "Thinking...". */
export async function feedbackVisible(page) {
  return page
    .evaluate(() => {
      const shown = (el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
      };
      const marks = document.querySelectorAll(
        '[role="progressbar"], [aria-busy="true"], .animate-spin, .animate-pulse, [data-testid*="loading"], [data-testid*="spinner"], [data-testid*="skeleton"], [data-streaming="true"]',
      );
      if ([...marks].some(shown)) return true;
      // A chat that is replying offers Stop, and labels the reply and each tool call while they run.
      const stop = [...document.querySelectorAll('button')].some((b) => shown(b) && /^stop( generating)?$/i.test((b.getAttribute('aria-label') ?? b.innerText ?? '').trim()));
      if (stop) return true;
      const text = document.body?.innerText ?? '';
      return /\b(replying|running)\b/i.test(text) || /\b(loading|thinking|working|searching|generating|saving|reading)\b[^.\n]{0,24}(…|\.\.\.)/i.test(text);
    })
    .catch(() => false);
}
