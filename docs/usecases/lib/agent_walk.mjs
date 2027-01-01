// Shared steps for walks of an agent's page. A walk fails on what a person sees go wrong, not only on a missing
// element: a reply that stops part-way or is refused, a reply that never finishes, a Gone tool, a 4xx or 5xx from the
// console's host (any port), a page error, or a sideways scroll at phone width.
// WALK_HEADED=1 opens a visible browser and WALK_SLOW_MS slows each action, so a person can watch the walk.
import { chromium } from '@ops-ai/usecase-runner/harness';

export const launch = () => chromium.launch({ headless: process.env.WALK_HEADED !== '1', slowMo: Number(process.env.WALK_SLOW_MS ?? 0) });

const LOOPBACK = new Set(['127.0.0.1', 'localhost', '[::1]']);

/**
 * Records failed responses from the console's host and page errors; `take()` returns and clears them. The host is
 * matched on any port: on a local stack each service answers on its own port, so matching the console's origin
 * alone misses every API failure. On a loopback console every loopback name counts.
 */
export function watch(page, origin) {
  const home = new URL(origin).hostname;
  const ours = (url) => {
    const { hostname } = new URL(url);
    return hostname === home || (LOOPBACK.has(home) && LOOPBACK.has(hostname));
  };
  let bad = [];
  let errors = [];
  page.on('response', (r) => {
    if (r.status() >= 400 && ours(r.url())) bad.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).host}${new URL(r.url()).pathname.slice(0, 100)}`);
  });
  page.on('pageerror', (e) => errors.push(e.message.slice(0, 160)));
  return {
    take() {
      const got = { bad: [...new Set(bad)], errors: [...new Set(errors)] };
      bad = [];
      errors = [];
      return got;
    },
  };
}

/** Opens one tab of the agent's page and waits for its trigger to show it selected. */
export async function openTab(page, consoleUrl, agentId, tab) {
  await page.goto(`${consoleUrl}/build/agents/${encodeURIComponent(agentId)}/${tab}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  const trigger = page.getByTestId(`agent-${tab}-tab-trigger`);
  await trigger.waitFor({ timeout: 60_000 });
  await page.waitForLoadState('networkidle', { timeout: 15_000 }).catch(() => undefined);
  // The address is the proof the tab opened: a redirect to another tab or to sign-in fails here.
  return new URL(page.url()).pathname.endsWith(`/${tab}`);
}

// What a stopped, refused or failed reply puts on the screen (message-view.tsx and the composer).
const STOPPED = [
  ['reply-error', (p) => p.getByTestId('reply-error')],
  ['send-failed', (p) => p.getByTestId('send-failed')],
  ['stopped part-way', (p) => p.getByText(/The answer stopped part-way|No answer came/)],
  ['stopped by hand', (p) => p.getByText(/^\s*Stopped\.( The answer above is what arrived before you stopped it\.)?\s*$/)],
];

const copies = (panel) => panel.getByRole('button', { name: 'Copy', exact: true }).count();

/**
 * Waits for the newest reply to settle, then returns its stopped, refused or failed markers, the error code line, and
 * how long settling took. A reply has settled when it shows a marker or a new Copy action (message-view.tsx draws
 * both only once `settled`); the Stop button goes away before that, so it is not the signal. `copiesBefore` is the
 * Copy count before the question was sent.
 */
export async function replyProblems(panel, copiesBefore, ms = 30_000) {
  const start = Date.now();
  let markers = [];
  let settled = false;
  while (!settled && Date.now() - start < ms) {
    markers = [];
    for (const [name, find] of STOPPED) if (await find(panel).count()) markers.push(name);
    settled = markers.length > 0 || (await copies(panel)) > copiesBefore;
    if (!settled) await panel.page().waitForTimeout(250);
  }
  const settleMs = Date.now() - start;
  const line = panel.getByTestId('reply-error-code').first();
  const code = (await line.count()) ? await line.innerText() : '';
  return { markers, code, settled, settleMs };
}

/**
 * The text of the newest finished reply: the message that holds the panel's last Copy action. Only that message is read,
 * because the rest of the panel changes size for reasons that are not the reply (the empty-chat prompt is replaced by
 * the thread, an earlier reply stays above it).
 */
export async function newestReply(panel) {
  const copy = panel.getByRole('button', { name: 'Copy', exact: true }).last();
  if (!(await copy.count())) return '';
  // message-view.tsx draws one block with the `group` class per reply, and the Copy action sits inside it.
  const message = copy.locator('xpath=ancestor::div[contains(concat(" ", normalize-space(@class), " "), " group ")][1]');
  // The block also holds the action buttons' labels (Copy, Regenerate), the Run trace link and the folded-calls line;
  // they are not what the agent said, and left in they would make every settled reply read as non-empty.
  return message
    .evaluate((el) => {
      const only = el.cloneNode(true);
      only.querySelectorAll('button, [role="tooltip"], .sr-only, [data-testid="run-trace"], [data-testid="folded-calls"], [data-testid="reply-agent"]').forEach((n) => n.remove());
      return (only.textContent ?? '').replace(/\s+/g, ' ').trim();
    })
    .catch(() => '');
}

/**
 * Asks in the agent's test panel and waits for the reply to finish. Passes only on a newest reply that has settled with a
 * new Copy action, no stopped, refused or failed marker and some text; a reply that never starts or never ends within
 * `ms` fails. `text` is the newest reply's text, the whole of what the walk can say about what the agent answered.
 */
export async function ask(page, question, ms = 120_000) {
  const panel = page.getByTestId('agent-test-panel');
  await panel.waitFor({ timeout: 30_000 });
  const copiesBefore = await copies(panel);
  const box = panel.getByRole('textbox').first();
  await box.fill(question);
  await box.press('Enter');
  const answering = panel.locator('button[aria-label="Stop"]').first();
  const started = await answering.waitFor({ timeout: 30_000 }).then(() => true, () => false);
  const ended = await answering.waitFor({ state: 'detached', timeout: ms }).then(() => true, () => false);
  const { markers, code, settled, settleMs } = await replyProblems(panel, copiesBefore, 60_000);
  const text = (await copies(panel)) > copiesBefore ? await newestReply(panel) : '';
  // A reply that ends but takes over 5 s to settle leaves the person looking at a spinner with no Stop button.
  const slow = settleMs > 5_000;
  const ok = ended && settled && !slow && !markers.length && text.length > 0;
  const why = !started && !settled ? 'no reply started' : !ended ? 'reply never finished' : markers.length ? `${markers.join(', ')}${code ? ` (${code})` : ''}` : !settled ? 'reply never settled' : slow ? `reply settled ${(settleMs / 1000).toFixed(1)} s after it ended` : !text ? 'empty reply' : '';
  // A failed or refused reply draws no Copy, so `text` is empty exactly then; the panel's tail is what the person saw.
  const tail = ok ? '' : (await panel.innerText().catch(() => '')).replace(/\s+/g, ' ').slice(-200);
  return { ok, why, text, tail };
}

/** The tools on the page marked Gone: a tool the agent lists that its team can no longer use. */
export async function goneTools(page) {
  const gone = page.locator('main').getByText('Gone', { exact: true });
  const n = await gone.count();
  const names = [];
  for (let i = 0; i < Math.min(n, 5); i++) names.push((await gone.nth(i).locator('xpath=ancestor::*[self::li or self::tr or @role="row"][1]').innerText().catch(() => '')).split('\n')[0]);
  return names;
}

/** True when the page has no sideways scroll at 390 wide; restores 1440 after. */
export async function fitsPhone(page) {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(400);
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  await page.setViewportSize({ width: 1440, height: 900 });
  return { ok: over <= 1, over };
}
