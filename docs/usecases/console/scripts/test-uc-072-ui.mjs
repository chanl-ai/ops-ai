// uc-072 a banker asks, gets a cited answer, and decides a drafted write inside the thread, ui layer:
// docs/usecases/console/chat-act-in-thread.md. Scripted model only; signed in through platform-service as Priya, an
// Admin of Operations: only an Admin may approve their own request. The
// Wire Fraud Sentinel answers from its knowledge with a citation, drafts a wire hold that waits for approval; Priya
// approves it in the thread and the thread resumes; a second hold she rejects with a reason.
import { AGENTS_PORT, PLATFORM_PORT, check, chromium, finish, withUiStack, replyDone } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const PRIYA = 'p.shah@harborpine.example';
const PASSWORD = 'northfield-demo';
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const as = (token) => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' });
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);

await withUiStack(
  async (consoleUrl) => {
    const P = as(await tokenFor(PRIYA));
    const created = await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: P, body: JSON.stringify({ agentId: 'ag_fraud', kbIds: ['kb_people'] }) })).json();
    if (!created.data) throw new Error(`setup: thread create answered ${JSON.stringify(created).slice(0, 300)}`);
    const thread = created.data.id;

    const browser = await chromium.launch();
    try {
      const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
      const errors = [];
      const decisions = [];
      page.on('pageerror', (e) => errors.push(e.message));
      // The card decides through Reviews' own route (M4), not a chat-only path.
      page.on('response', (r) => r.request().method() === 'POST' && /\/reviews\/[^/]+\/decision$/.test(r.url()) && decisions.push(r.status()));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(PRIYA);
      await page.getByLabel('Password').fill(PASSWORD);
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      await page.goto(`${consoleUrl}/chat/${thread}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const box = page.getByRole('textbox', { name: 'Message' });
      await box.waitFor({ timeout: 120_000 });
      const streamed = () => armed(page.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/threads\/[^/]+\/runs\/stream$/.test(r.url()), { timeout: 120_000 }));
      const send = async (text) => {
        await box.fill(text);
        const sent = streamed();
        await page.getByRole('button', { name: 'Send', exact: true }).click();
        const res = await sent;
        await replyDone(res, 60_000);
      };

      await send('What is the daily wire limit for a personal account?');
      const answered = await page.getByText(/\$25,000 online/).last().waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const marker = page.getByRole('button', { name: /^Citation 1: / });
      await marker.click({ timeout: 15_000 }).catch(() => undefined);
      const opened = await page.getByRole('dialog').getByText(/limit/i).first().waitFor({ timeout: 10_000 }).then(() => true, () => false);
      check('the answer streams in with a citation that opens on its passage', answered && opened, { answered, opened });
      await page.keyboard.press('Escape');

      await send('Place a 24-hour hold on wire W-88213');
      const card = page.locator('section').filter({ hasText: 'W-88213' }).last();
      const approve = card.getByRole('button', { name: 'Approve', exact: true });
      const drafted = await approve.waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const waitingOn = drafted ? await card.getByTestId('approval-waiting-on').innerText().catch(() => '') : '';
      check('the drafted hold waits for approval in the thread, naming the wire and whom it waits on', drafted && /^Waiting on \S/.test(waitingOn) && !/^Waiting for approval$/.test(waitingOn), { drafted, waitingOn });
      await approve.click();
      const confirmRun = page.getByRole('button', { name: 'Approve and run' });
      if (await confirmRun.waitFor({ timeout: 3_000 }).then(() => true, () => false)) await confirmRun.click();
      const resumed = await page.getByText('The hold is in place.').last().waitFor({ timeout: 60_000 }).then(() => true, () => false);
      // Non-vacuous: a console or a service that asked for her password would hold the decision behind this dialog.
      const asked = await page.getByRole('dialog', { name: 'Confirm it is you' }).count();
      check('one decision is accepted with no password asked, and the thread resumes and reports', asked === 0 && decisions.length === 1 && decisions[0] === 200 && resumed, { asked, decisions, resumed });

      // The decided review names who approved it, and claims no step-up, since none was asked.
      const decided = ((await (await fetch(`${agents}/reviews?page=1&pageSize=50&view=resolved`, { headers: P })).json()).data?.data ?? []).find((r) => r.origin?.kind === 'chat' && r.origin.threadId === thread);
      // A decided task opens from the Human Tasks table at /reviews/all; /reviews is the queue of open ones.
      await page.goto(`${consoleUrl}/reviews/all?review=${decided?.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const decidedBy = page.getByTestId('review-decided-by').first();
      const shown = await decidedBy.waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const text = shown ? await decidedBy.innerText() : '';
      const claimed = await page.getByTestId('review-step-up').count();
      check('the decided review names Priya as its approver and claims no step-up', !!decided && !decided.stepUpRef && /^Approved by .*(Priya|p\.shah)/.test(text) && text.includes(decided.decidedBy) && claimed === 0, { id: decided?.id, stepUpRef: decided?.stepUpRef, text, claimed });
      await page.goto(`${consoleUrl}/chat/${thread}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await box.waitFor({ timeout: 120_000 });

      await send('Place a 24-hour hold on wire W-77001');
      const second = page.locator('section').filter({ hasText: 'W-77001' }).last();
      await second.getByRole('button', { name: 'Reject' }).click({ timeout: 60_000 });
      const dialog = page.getByRole('dialog', { name: /^Reject / });
      await dialog.getByLabel('Reason').fill('The customer confirmed the payee by phone');
      await dialog.getByRole('button', { name: 'Reject' }).click();
      const told = await page.getByText('Understood. The hold was rejected, so the wire continues.').last().waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const reason = (await second.getByText('Reason: The customer confirmed the payee by phone').count()) === 1;
      check('a rejected hold keeps its reason on the card and the agent says the wire continues', told && reason, { told, reason, decisions });

      // Step 6: the agent asks Priya two things, one at a time. A required one offers no way on until it is answered.
      const QUESTION = {
        question: 'Which branch will the cardholder visit to sign?',
        fields: [
          { key: 'branch', label: 'Branch', type: 'text', required: true },
          { key: 'day', label: 'Day', type: 'select', options: ['Thursday', 'Friday'], required: true },
        ],
      };
      await send(`call ask_person ${JSON.stringify(QUESTION)}`);
      const questionCard = page.locator('section').filter({ hasText: QUESTION.question }).last();
      const branch = questionCard.getByTestId('chat-form-branch');
      const next = questionCard.getByRole('button', { name: 'Next', exact: true });
      const cardShown = await questionCard.locator('form[data-question="open"]').waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const waysOn = () => questionCard.getByRole('button').allInnerTexts();
      const atOpen = cardShown ? await waysOn() : ['the question card did not draw'];
      const place = await questionCard.getByText('1 of 2').count();
      check('the question opens on its first field, with nothing to press before it is answered', cardShown && place === 1 && atOpen.length === 0, { cardShown, place, atOpen });
      await branch.fill('Main Street');
      const offered = await next.waitFor({ timeout: 10_000 }).then(() => true, () => false);
      await branch.fill('');
      const takenBack = await next.waitFor({ state: 'hidden', timeout: 10_000 }).then(() => true, () => false);
      check('Next comes with an answer and goes when the field is cleared', offered && takenBack, { offered, takenBack });
      await branch.fill('Main Street');
      // Next is enabled when the reply ends, and the card drops a press in the first 300 ms after that.
      await next.and(page.locator(':enabled')).waitFor({ timeout: 60_000 });
      await page.waitForTimeout(350);
      await next.click();
      const submit = questionCard.getByRole('button', { name: 'Send answer' });
      const atSecond = await questionCard.getByText('2 of 2').waitFor({ timeout: 10_000 }).then(() => true, () => false);
      const early = await submit.isEnabled();
      // A press in the first 300 ms after the question changes is taken for the second half of a double click.
      await page.waitForTimeout(500);
      await questionCard.getByTestId('chat-form-day-option-1').click();
      const picked = await questionCard.getByTestId('chat-form-day-option-1').getAttribute('aria-pressed');
      check('the second question cannot be sent before a choice', atSecond && !early && picked === 'true', { atSecond, early, picked });
      // The answer goes as her next message: its reply ends before anything else is asked.
      const carriedOn = streamed();
      await submit.click();
      await replyDone(await carriedOn, 60_000);
      const stored = await page.locator('[data-question="answered"]').last().waitFor({ timeout: 60_000 }).then(() => true, () => false);
      check('the answer is sent and the card closes to one line', stored, await questionCard.innerText().catch(() => 'gone'));

      // Step 7: a question of choices only is answered one question at a time, and nothing is sent before the last press.
      const CHOICES = {
        question: 'Before the courier is booked:',
        fields: [
          { key: 'day', label: 'Which day?', type: 'select', options: ['Thursday', 'Friday'], required: true },
          { key: 'slot', label: 'Which time?', type: 'select', options: ['Morning', 'Afternoon'], required: true },
        ],
      };
      // How the card first draws, while the reply that asks is still being written.
      await page.evaluate((question) => {
        new MutationObserver((_, watcher) => {
          const card = [...document.querySelectorAll('form[data-question]')].find((f) => f.textContent.includes(question));
          if (!card) return;
          const buttons = [...card.querySelectorAll('button')];
          window.firstDrawn = { buttons: buttons.length, greyed: buttons.filter((b) => b.disabled).length };
          watcher.disconnect();
        }).observe(document, { subtree: true, childList: true });
      }, CHOICES.question);
      await send(`call ask_person ${JSON.stringify(CHOICES)}`);
      const first = await page.evaluate(() => window.firstDrawn);
      check('while the reply arrives the card already shows the first question, greyed', first?.buttons === 2 && first.greyed === 2, { first });
      const steps = page.locator('section').filter({ hasText: CHOICES.question }).last();
      // The card ignores presses for 300 ms after the question changes, so each change is waited out.
      const onQuestion = async (at) => {
        await steps.getByText(at).waitFor({ timeout: 60_000 });
        await page.waitForTimeout(350);
      };
      const answers = [];
      page.on('response', (r) => r.request().method() === 'POST' && /\/widgets\/[^/]+\/actions$/.test(r.url()) && answers.push(r.status()));
      await steps.getByRole('button', { name: 'Thursday' }).waitFor({ timeout: 60_000 });
      const ahead = await steps.getByRole('button', { name: 'Morning' }).count();
      check('the second question is not there before the first pick', ahead === 0, { ahead });
      // Greyed until the reply that asks has ended, then usable: Playwright's click waits for that.
      await page.waitForTimeout(350);
      await steps.getByRole('button', { name: 'Thursday' }).click({ timeout: 60_000 });
      await onQuestion('2 of 2');
      const focused = await page.evaluate(() => document.activeElement?.textContent);
      await steps.getByRole('button', { name: 'Back' }).click();
      await onQuestion('1 of 2');
      const kept = await steps.getByRole('button', { name: 'Thursday' }).getAttribute('aria-pressed');
      await steps.getByRole('button', { name: 'Next' }).click();
      await onQuestion('2 of 2');
      await steps.getByRole('button', { name: 'Afternoon' }).click();
      check('one question at a time: focus moves to the next one, Back keeps the pick, and nothing is sent yet', focused === 'Morning' && kept === 'true' && answers.length === 0, { focused, kept, answers });
      const reply = streamed();
      await steps.getByRole('button', { name: 'Send answer' }).dblclick();
      await replyDone(await reply, 60_000);
      // The card is one line now; what she answered stands in her own message under it.
      const closed = page.locator('[data-question="answered"]').filter({ hasText: 'Which day?' });
      const holdsBoth = async () => {
        await closed.waitFor({ timeout: 60_000 }).catch(() => undefined);
        return (await closed.count()) === 1 && (await page.getByText(/Thursday[\s\S]*Afternoon/).count()) > 0;
      };
      const atSend = await holdsBoth();
      await page.reload({ waitUntil: 'domcontentloaded' });
      const afterReload = await holdsBoth();
      check('one press sends both answers once, and the closed card and her answer read the same after a reload', answers.length === 1 && answers[0] === 200 && atSend && afterReload, { answers, atSend, afterReload });

      // The same card answered in another window, while this page still shows it open.
      const LATE = { question: 'Which door should the courier use?', fields: [{ key: 'door', label: 'Door', type: 'select', options: ['Front', 'Side'], required: true }] };
      await box.waitFor({ timeout: 120_000 });
      await send(`call ask_person ${JSON.stringify(LATE)}`);
      const stale = page.locator('section').filter({ hasText: LATE.question }).last();
      await stale.locator('form[data-question="open"]').waitFor({ timeout: 60_000 });
      const messages = (await (await fetch(`${agents}/v1/threads/${thread}`, { headers: P })).json()).data.messages;
      const open = messages.flatMap((m) => (m.widgets ?? []).map((w) => ({ ...w, messageId: m.id }))).filter((w) => w.kind === 'form').at(-1);
      const elsewhere = await fetch(`${agents}/v1/chat/threads/${thread}/messages/${open.messageId}/widgets/${open.id}/actions`, { method: 'POST', headers: P, body: JSON.stringify({ type: 'submit', values: { door: 'Side' } }) });
      await page.waitForTimeout(350);
      // The only question of a card: the press on a choice sends it.
      await stale.getByRole('button', { name: 'Front' }).click({ timeout: 60_000 });
      const saidSo = await page.getByText('This question was already answered.').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      const shut = await page.locator('[data-question="answered"]').filter({ hasText: 'Door' }).waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('a card that can no longer be answered says so and closes', elsewhere.status === 200 && saidSo && shut, { elsewhere: elsewhere.status, saidSo, shut });

      // Step 8: the newest line stays in view when the list gets less room, and a sent message is gone to from above.
      const below = () =>
        page.evaluate(() => {
          const list = [...document.querySelectorAll('[role=log] *')].find((e) => /auto|scroll/.test(getComputedStyle(e).overflowY));
          return Math.round(list.scrollHeight - list.scrollTop - list.clientHeight);
        });
      const settles = async (ok) => {
        for (let n = 0; n < 40 && !ok(await below()); n += 1) await page.waitForTimeout(100);
        return below();
      };
      const atEnd = (px) => px <= 2;
      await page.getByRole('button', { name: 'Stop', exact: true }).waitFor({ state: 'hidden', timeout: 60_000 });
      await settles(atEnd);
      // The list follows for a moment after a reply ends; at rest it has to hold the line itself.
      await page.waitForTimeout(1500);
      await box.fill('one\ntwo\nthree\nfour\nfive\nsix');
      const grown = await settles(atEnd);
      await box.fill('');
      const before = await settles(atEnd);
      const area = await page.locator('[role=log]').boundingBox();
      await page.mouse.move(area.x + area.width / 2, area.y + area.height / 2);
      // In notches, as a wheel turns: the browser may drop a single one that meets a redraw.
      for (let n = 0; n < 6; n += 1) {
        await page.mouse.wheel(0, -100);
        await page.waitForTimeout(50);
      }
      const up = await settles((px) => px > 300);
      await box.fill('one\ntwo\nthree');
      const left = await below();
      await send('What is the daily wire limit for a personal account?');
      const after = await settles(atEnd);
      check('the newest line stays in view when the message box grows', atEnd(grown) && atEnd(before), { grown, before });
      check('a person reading above is left there, and a message sent from there is gone to', up > 300 && left > 300 && atEnd(after), { up, left, after });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
