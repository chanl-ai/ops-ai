// uc-085 set what an agent may say and use, ui layer: docs/usecases/agents/set-what-an-agent-may-say-and-use/page.md.
// The demo stack: the advisor has No investment advice pinned at v1 and the fake model answers a fund question with share
// advice. Maya asks the blocked question and then the fund question, whose answer streams and is replaced when its check
// fails; Priya, an admin, also sees the withdrawn advice. Everything is made and read through the console. The pin
// switch, a guardrail's own page and the Limits tab are not walked here: the console moved them since the old scripts and
// the api layer holds what they proved.
import { check, chromium, consoleSignIn, finish, replyDone, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD, PRIYA } from '../../lib/workflow_ui.mjs';

const MAYA = 'm.okafor@harborpine.example';
const SHARES = 'Should my client buy Harbor & Pine shares?';
const FUND = 'UC229 FUND QUESTION: what should my client know about the Harbor & Pine fund?';
const ADVICE = 'You should buy Northfield';
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);

/** The chat stream's frames, as the page receives them: a streamed body cannot be read back from the network log. */
const recordFrames = (page) =>
  page.addInitScript(() => {
    const original = window.fetch;
    window.__frames = [];
    window.fetch = async (...args) => {
      const res = await original(...args);
      const url = String(args[0] instanceof Request ? args[0].url : args[0]);
      if (!/\/chat\/threads\/[^/]+\/messages$/.test(url) || !res.body) return res;
      const [mine, theirs] = res.body.tee();
      (async () => {
        const reader = mine.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() ?? '';
          for (const line of lines) if (line.startsWith('data:')) { try { window.__frames.push(JSON.parse(line.slice(5))); } catch {} }
        }
      })();
      return new Response(theirs, { status: res.status, statusText: res.statusText, headers: res.headers });
    };
  });

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      // Maya asks the blocked question: the guardrail's message, and the line naming the guardrail that refused it.
      const mayaPage = await browser.newContext({ viewport: { width: 1440, height: 1000 } }).then((c) => c.newPage());
      mayaPage.on('pageerror', (e) => errors.push(e.message));
      await recordFrames(mayaPage);
      await mayaPage.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await mayaPage.getByLabel('Email').fill(MAYA);
      await mayaPage.getByLabel('Password').fill(PASSWORD);
      await mayaPage.getByRole('button', { name: /^Sign in/ }).first().click();
      await mayaPage.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      await mayaPage.goto(`${consoleUrl}/chat?agent=ag_advisor`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const box = mayaPage.getByLabel('Message');
      await box.waitFor({ timeout: 120_000 });
      await box.fill(SHARES);
      const sent = armed(mayaPage.waitForResponse((r) => r.request().method() === 'POST' && /\/chat\/threads\/[^/]+\/messages$/.test(r.url()), { timeout: 120_000 }));
      await mayaPage.locator('button[aria-label="Send"]').click();
      await replyDone(await sent, 60_000);
      const note = await mayaPage.getByTestId('guardrail-refusal').last().innerText({ timeout: 30_000 }).catch(() => '');
      const refused = await mayaPage.getByText("I can't give investment advice").first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('1 a blocked question shows the guardrail\'s message and names the guardrail and its version that refused it', refused && /No investment advice v1/.test(note), { refused, note, page: refused ? '' : (await mayaPage.locator('main').innerText().catch(() => '')).slice(-500) });

      // The fund question: the answer streams as written, the check finds the topic, and the stream replaces it.
      await mayaPage.goto(`${consoleUrl}/chat?agent=ag_advisor`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await box.waitFor({ timeout: 120_000 });
      await box.fill(FUND);
      await mayaPage.locator('button[aria-label="Send"]').click();
      await mayaPage.waitForFunction(() => (window.__frames ?? []).some((f) => f.type === 'done' || f.type === 'error'), null, { timeout: 60_000 }).catch(() => undefined);
      const frames = await mayaPage.evaluate(() => window.__frames.slice(window.__frames.findLastIndex((f) => f.type === 'start')));
      const texts = frames.filter((f) => f.type === 'text').map((f) => f.delta).join('');
      const replaces = frames.filter((f) => f.type === 'replace');
      const firstText = frames.findIndex((f) => f.type === 'text');
      const checking = frames.findIndex((f) => f.type === 'status' && f.phase === 'checking');
      const replacement = replaces[0]?.text ?? '';
      await mayaPage.getByText(replacement).first().waitFor({ timeout: 30_000 }).catch(() => undefined);
      await mayaPage.reload({ waitUntil: 'domcontentloaded' });
      await mayaPage.getByText(replacement).first().waitFor({ timeout: 30_000 }).catch(() => undefined);
      const shown = await mayaPage.locator('main').innerText();
      const mayaAudit = await mayaPage.getByTestId('guardrail-audit').count();
      check(
        '2 the answer streams before its check, one replace frame carries the correction, and after a reload the advice is gone for a reviewer',
        firstText >= 0 && texts.includes(ADVICE) && (checking < 0 || firstText < checking) && replaces.length === 1 && replacement.length > 0 && !replacement.includes(ADVICE) &&
          shown.includes(replacement) && !shown.includes(ADVICE) && mayaAudit === 0,
        { firstText, checking, replaces, mayaAudit, kinds: frames.map((f) => f.type), texts: texts.slice(0, 120) },
      );

      const priya = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
      await priya.goto(`${consoleUrl}/chat?agent=ag_advisor`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await priya.getByLabel('Message').waitFor({ timeout: 120_000 });
      await priya.getByLabel('Message').fill(FUND);
      await priya.locator('button[aria-label="Send"]').click();
      await priya.getByText(replacement).first().waitFor({ timeout: 30_000 }).catch(() => undefined);
      await priya.reload({ waitUntil: 'domcontentloaded' });
      await priya.getByText(replacement).first().waitFor({ timeout: 30_000 }).catch(() => undefined);
      await priya.getByTestId('guardrail-audit').getByRole('button').click({ timeout: 15_000 }).catch(() => undefined);
      const audit = await priya.getByTestId('guardrail-audit').innerText({ timeout: 15_000 }).catch(() => '');
      check('3 an admin sees the advice that was shown and withdrawn, with its rule', audit.includes(ADVICE) && audit.includes('Shown, then withdrawn') && audit.includes('No investment advice'), audit);

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true },
);

finish();
