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
      const send = async (text) => {
        await box.fill(text);
        const sent = armed(page.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/threads\/[^/]+\/runs\/stream$/.test(r.url()), { timeout: 120_000 }));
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

      // Step 6: the agent asks Priya a question. The card opens with nothing named as missing; a required field is named
      // only once she has left it empty. The button's hint says what is missing until then.
      const QUESTION = {
        question: 'Which branch will the cardholder visit to sign?',
        fields: [
          { key: 'branch', label: 'Branch', type: 'text', required: true },
          { key: 'day', label: 'Day', type: 'select', options: ['Thursday', 'Friday'], required: true },
        ],
      };
      await send(`call ask_person ${JSON.stringify(QUESTION)}`);
      const questionCard = page.locator('section').filter({ hasText: QUESTION.question }).last();
      const branch = questionCard.getByLabel('Branch', { exact: true });
      const hint = questionCard.getByText('Fill in the required fields to continue.');
      const named = () => questionCard.getByText(/ is required\.$/).allInnerTexts();
      const cardShown = await hint.waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const atOpen = cardShown ? await named() : ['the question card did not draw'];
      // The ask_person tool takes no prefilled values, so the field is typed in and cleared. fill() leaves the cursor in
      // the field, and the hint draws in the same pass as an error would, so waiting for it makes the absence check fair.
      await branch.fill('Main Street');
      await branch.fill('');
      await hint.waitFor({ timeout: 15_000 }).catch(() => undefined);
      const beforeLeaving = await named();
      check('the question opens with no field named as missing, and none is named while the cursor is still in a cleared field', cardShown && atOpen.length === 0 && beforeLeaving.length === 0, { cardShown, atOpen, beforeLeaving });
      await page.keyboard.press('Tab');
      const textNamed = await questionCard.getByText('Branch is required.').waitFor({ timeout: 10_000 }).then(() => true, () => false);
      check('leaving a required text field empty names it', textNamed, await named());
      await questionCard.getByRole('combobox').click();
      await page.keyboard.press('Escape');
      const choiceNamed = await questionCard.getByText('Day is required.').waitFor({ timeout: 10_000 }).then(() => true, () => false);
      check('closing a required choice without picking one names it', choiceNamed, await named());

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
          const card = [...document.querySelectorAll('section[aria-label]')].find((s) => s.textContent.includes(question));
          if (!card) return;
          const buttons = [...card.querySelectorAll('button')];
          window.firstDrawn = { buttons: buttons.length, greyed: buttons.filter((b) => b.disabled).length };
          watcher.disconnect();
        }).observe(document, { subtree: true, childList: true });
      }, CHOICES.question);
      await send(`call ask_person ${JSON.stringify(CHOICES)}`);
      const first = await page.evaluate(() => window.firstDrawn);
      check('while the reply arrives the card already shows the first question, greyed', first?.buttons === 3 && first.greyed === 3, { first });
      const steps = page.locator('section').filter({ hasText: CHOICES.question }).last();
      // The card ignores presses for 300 ms after the question changes, so each change is waited out.
      const onQuestion = async (place) => {
        await steps.getByText(place).waitFor({ timeout: 60_000 });
        await page.waitForTimeout(350);
      };
      const answers = [];
      page.on('response', (r) => r.request().method() === 'POST' && /\/widgets\/[^/]+\/actions$/.test(r.url()) && answers.push(r.status()));
      await steps.getByRole('button', { name: 'Thursday' }).waitFor({ timeout: 60_000 });
      const early = await steps.getByRole('button', { name: 'Morning' }).count();
      check('the second question is not there before the first pick', early === 0, { early });
      // Greyed until the reply that asks has ended, then usable: Playwright's click waits for that.
      await steps.getByRole('button', { name: 'Thursday' }).click({ timeout: 60_000 });
      await onQuestion('2 of 2');
      const focused = await page.evaluate(() => document.activeElement?.textContent);
      await steps.getByRole('button', { name: 'Something else' }).click();
      await steps.getByLabel('Your own answer').fill('After four');
      await steps.getByRole('button', { name: 'Back' }).click();
      await onQuestion('1 of 2');
      const kept = await steps.getByRole('button', { name: 'Thursday' }).getAttribute('aria-pressed');
      await steps.getByRole('button', { name: 'Next' }).click();
      await onQuestion('2 of 2');
      const typed = await steps.getByLabel('Your own answer').inputValue();
      check('one question at a time: focus moves to the next one, and Back keeps the pick and the typed words', focused === 'Morning' && kept === 'true' && typed === 'After four' && answers.length === 0, { focused, kept, typed, answers });
      // The answer is then sent as her next message: its reply ends before anything else is asked.
      const reply = armed(page.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/threads\/[^/]+\/runs\/stream$/.test(r.url()), { timeout: 120_000 }));
      await steps.getByRole('button', { name: 'Send answer' }).dblclick();
      await replyDone(await reply, 60_000);
      const listed = () => steps.locator('dd').allInnerTexts();
      await steps.getByText(/Answered by /).waitFor({ timeout: 60_000 }).catch(() => undefined);
      const atSend = await listed();
      await page.reload({ waitUntil: 'domcontentloaded' });
      await steps.getByText(/Answered by /).waitFor({ timeout: 60_000 }).catch(() => undefined);
      const afterReload = await listed();
      const both = JSON.stringify(['Thursday', 'After four']);
      check('one press sends all the answers once, and the answered card reads the same after a reload', answers.length === 1 && answers[0] === 200 && JSON.stringify(atSend) === both && JSON.stringify(afterReload) === both, { answers, atSend, afterReload });

      // The same card answered in another window, while this page still shows it open.
      const LATE = { question: 'Which door should the courier use?', fields: [{ key: 'door', label: 'Door', type: 'select', options: ['Front', 'Side'], required: true }] };
      await box.waitFor({ timeout: 120_000 });
      await send(`call ask_person ${JSON.stringify(LATE)}`);
      const stale = page.locator('section').filter({ hasText: LATE.question }).last();
      await stale.getByRole('button', { name: 'Front' }).click({ timeout: 60_000 });
      const messages = (await (await fetch(`${agents}/v1/threads/${thread}`, { headers: P })).json()).data.messages;
      const open = messages.flatMap((m) => (m.widgets ?? []).map((w) => ({ ...w, messageId: m.id }))).filter((w) => w.kind === 'form').at(-1);
      await fetch(`${agents}/v1/chat/threads/${thread}/messages/${open.messageId}/widgets/${open.id}/actions`, { method: 'POST', headers: P, body: JSON.stringify({ type: 'submit', values: { door: 'Side' } }) });
      await stale.getByRole('button', { name: 'Send answer' }).click();
      const saidSo = await page.getByText('This question was already answered.').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      await stale.getByText(/Answered by /).waitFor({ timeout: 30_000 }).catch(() => undefined);
      const stored = await stale.locator('dd').allInnerTexts();
      const sendLeft = await stale.getByRole('button', { name: 'Send answer' }).count();
      check('a card that can no longer be answered says so and shows the answer that was kept', saidSo && JSON.stringify(stored) === JSON.stringify(['Side']) && sendLeft === 0, { saidSo, stored, sendLeft });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
