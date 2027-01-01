// uc-721 step 8, ui layer: with the team switch "Ask before an agent changes anything in an app" on and "Ask the person"
// chosen, a chat's write draws an Allow / Deny card for the person who asked; Allow runs it, Deny stops it, and
// another member reading the thread sees no buttons. With "Ask a reviewer" the asker gets no decision and a reviewer
// approves in Human Tasks. Walked as a member (James) and an admin (Priya) at 1440 and 390; screenshots go to SHOTS.
import { mkdirSync } from 'node:fs';
import { AGENTS_PORT, PLATFORM_PORT, TOOLS_PORT, check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, MAYA, PASSWORD, PRIYA, as, openHeldChatWrite, until } from '../../lib/workflow_ui.mjs';
import { specBody } from '../../lib/agent_save.mjs';

// The full walk runs step 9 as the member at 1440 and the admin at 390, to stay under eight minutes.
// UC721_OLD_CARDS=1: step 9 alone, each of them at both widths. UC721_OLD_CARDS=answer: only the question card whose
// answer the service refuses, as the member at 1440; it holds no approval.
const ONLY_OLD = !!process.env.UC721_OLD_CARDS;
const ONLY_ANSWER = process.env.UC721_OLD_CARDS === 'answer';
const SHOTS = evidenceDir('721', 'screens');
mkdirSync(SHOTS, { recursive: true });
const SAM = 's.adeyemi@harborpine.example';
const NADIA = 'n.petrov@harborpine.example';
// Wanjiru Kamau: admin of every team. Priya's seeded role is Operations-only, so she cannot change a team's policy.
const WANJIRU = 'w.kamau@harborpine.example';
const RUN = Math.random().toString(36).slice(2, 7);
const WRITE = `close_ticket_${RUN}`;
const TITLE = `Close ticket ${RUN} for Closer ${RUN}`;
const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
// Each policy change below raises the permission version, which refuses tokens issued before it (401
// permissions_changed), so a person's headers sign them in again once and retry. Any other refusal throws: a refused
// read must never count as "nothing ran".
const signedIn = async (email, team) => Object.defineProperty(await as(email, team), 'renew', { value: () => as(email, team) });
const call = async (method, url, headers, body) => {
  const send = () => fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  let r = await send();
  if (r.status === 401 && headers.renew) {
    Object.assign(headers, await headers.renew());
    r = await send();
  }
  if (!r.ok) throw new Error(`${method} ${new URL(url).pathname}: ${r.status} ${FLAT(await r.text().catch(() => '')).slice(0, 200)}`);
  return { status: r.status, data: (await r.json().catch(() => ({}))).data };
};
const FLAT = (s) => (s ?? '').replace(/\s+/g, ' ').trim();
const SIZES = [{ name: '1440', width: 1440, height: 1000 }, { name: '390', width: 390, height: 844 }];

await withUiStack(
  async (consoleUrl, stack) => {
    const S = await as(SAM, 'team_security');
    await call('POST', `${tools}/v1/egress/hosts`, S, { value: stack.bank.host, note: 'uc-721' });
    await call('POST', `${tools}/v1/egress/ranges`, S, { value: stack.bank.range, note: 'uc-721' });
    const J = await signedIn(JAMES);
    const P = await signedIn(WANJIRU, 'team_ops');
    const made = await call('POST', `${tools}/v1/tool-modules/blank`, J, { displayName: `Tickets ${RUN}`, name: `tickets-${RUN}`, type: 'http' });
    const moduleId = made.data?.id;
    await call('POST', `${tools}/v1/tool-modules/${moduleId}/operations`, J, { name: WRITE, description: 'Close a ticket', access: 'write', method: 'POST', url: `https://${stack.bank.host}/v1/accounts/{accountId}/holds` });
    await call('POST', `${tools}/v1/tool-modules/${moduleId}/reviews`, J, { note: 'uc-721' });
    await (await import('@ops-ai/usecase-runner/harness')).approveToolReview(moduleId, await as(NADIA, 'team_security'), J);
    await until(async () => ((await call('GET', `${agents}/v1/tools/options?search=${WRITE}`, J)).data?.data ?? []).some((o) => o.id === WRITE), 60);
    const agent = (await call('POST', `${agents}/v1/agents`, J, { name: `Closer ${RUN}`, role: 'Closes tickets' })).data;
    const granted = (await call('PUT', `${agents}/v1/agents/${agent.id}/spec`, J, await specBody(agents, J, agent.id, { toolIds: [WRITE] }))).data;
    await call('POST', `${agents}/v1/agents/${agent.id}/publish-requests`, J, { version: granted.version, note: 'uc-721' });
    const rowsOf = async () => ((await call('GET', `${tools}/v1/executions?tool=${WRITE}`, J)).data?.data ?? []).filter((r) => r.target === WRITE);
    const ran = async () => (await rowsOf()).filter((r) => r.status === 'ok' || r.effect === true);

    // The admin's switch, as Govern > Approvals saves it: on, ask the person, test accounts asked too.
    const put = (value) => call('PUT', `${platform}/v1/policies/appChanges`, P, { value }).then((r) => ({ ok: true, status: r.status }), (e) => ({ ok: false, status: String(e).slice(0, 300) }));
    const saved = await put({ ask: true, answer: 'person', reviewerRole: null, testAccountsNeverAsk: false });
    check('1 the admin turns asking on, with the person chosen', saved.ok, saved.status);
    // agents-service reads the tool directory through a 30-second cache; until it turns over an agent's write is
    // refused at the gateway without a card.
    await new Promise((r) => setTimeout(r, 35_000));

    const browser = await chromium.launch();
    const errors = [];
    const failed = [];
    // Step 9's pages are refused on purpose, and the browser logs each refusal; any other error of theirs still counts.
    const oldErrors = [];
    const watch = (page, who, sink = errors, refused = sink === errors ? failed : []) => {
      page.on('console', (m) => m.type() === 'error' && sink.push(`${who} console: ${m.text().slice(0, 200)}`));
      page.on('response', async (r) => {
        if (r.status() < 400) return;
        refused.push(`${who} ${r.request().method()} ${r.status()} ${new URL(r.url()).pathname} ${FLAT(await r.text().catch(() => '')).slice(0, 240)}`);
      });
    };
    /** Signs `email` in at `size`, sends the write in a new chat, and returns the page and thread once the reply ends. */
    async function ask(email, who, size, content = `call ${WRITE} ${JSON.stringify({ accountId: 'CHQ-2219' })}`, sink = errors, agentId = agent.id) {
      const page = await consoleSignIn(browser, consoleUrl, email, PASSWORD, sink);
      await page.setViewportSize({ width: size.width, height: size.height });
      watch(page, `${who}@${size.name}`, sink);
      await page.goto(`${consoleUrl}/chat?agent=${agentId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const box = page.getByRole('textbox', { name: /Message|Ask/ }).first();
      await box.waitFor({ timeout: 60_000 });
      await box.fill(content);
      await page.locator('button[aria-label="Send"]').first().click();
      await page.waitForURL(/\/chat\/[^/?#]+$/, { timeout: 60_000 }).catch(() => undefined);
      const thread = /\/chat\/([^/?#]+)/.exec(page.url())?.[1];
      return { page, thread };
    }
    const shot = (page, name) => page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: false });

    // Step 9: what another window does while a page keeps showing the card it first drew.
    const post = async (headers, path, body) => {
      const send = () => fetch(`${agents}${path}`, { method: 'POST', headers, body: JSON.stringify(body) });
      let r = await send();
      if (r.status === 401 && headers.renew) {
        Object.assign(headers, await headers.renew());
        r = await send();
      }
      const text = await r.text();
      if (!r.ok) throw new Error(`POST ${path}: ${r.status} ${FLAT(text).slice(0, 200)}`);
      return text;
    };
    let writes = 0;
    const writeCall = () => `call ${WRITE} ${JSON.stringify({ accountId: `CHQ-${3000 + ++writes}` })}`;
    const sendElsewhere = (headers, thread, content) => post(headers, `/v1/threads/${thread}/runs/stream`, { message: { content } });
    const widgetsOf = async (headers, thread) => ((await call('GET', `${agents}/v1/threads/${thread}`, headers)).data?.messages ?? []).flatMap((m) => (m.widgets ?? []).map((w) => ({ ...w, messageId: m.id })));
    const waitingCard = async (headers, thread) => (await widgetsOf(headers, thread)).filter((w) => w.kind === 'approval' && w.state === 'pending').at(-1);
    let expectedRuns = 0;
    const decideElsewhere = async (headers, thread, decision) => {
      // The review's own name of what waits: a reviewer decides it without reading the asker's chat.
      const { approvalId } = (await call('GET', `${agents}/reviews/${thread}`, headers)).data;
      if (!approvalId) throw new Error(`nothing waits on ${thread}`);
      await post(headers, `/reviews/${thread}/decision`, { decision, approvalId, reason: 'decided in another window' });
      if (decision === 'approved') expectedRuns += 1;
    };
    /** A card newer than the one the page held is open. The writes run are counted once, after every pass. */
    const newerWaits = async (headers, thread, before) => {
      const card = await waitingCard(headers, thread);
      return { ok: !!card && card.approvalId !== before, card: card?.approvalId, before };
    };
    const told = async (page, text) => {
      const toast = page.locator('[data-sonner-toast]').filter({ hasText: text }).first();
      const shown = await toast.waitFor({ timeout: 20_000 }).then(() => true, () => false);
      // Its slide in ends before any picture of it.
      if (shown) await page.waitForTimeout(700);
      return { shown, toasts: await page.locator('[data-sonner-toast]').allInnerTexts().then((t) => t.map(FLAT)), toast };
    };
    const toastsGone = (page) => page.locator('[data-sonner-toast]').first().waitFor({ state: 'hidden', timeout: 30_000 }).catch(() => undefined);
    const QUESTION = { question: 'Which branch will sign?', fields: [{ key: 'branch', label: 'Branch', type: 'text', required: true }] };
    const LATER = { ...QUESTION, question: 'Which branch will collect the papers?' };
    const askQuestion = (q) => `call ask_person ${JSON.stringify(q)}`;
    const sendAnswer = async (page, q) => {
      const card = page.locator('section').filter({ hasText: q.question }).last();
      await card.getByTestId('chat-form-branch').fill('Camden');
      await card.getByRole('button', { name: 'Send answer' }).click();
      return card;
    };

    /** The service refuses the answer because nothing waits any more (the browser answers for it), then takes it. */
    async function refusedAnswer(page, H, thread, tag) {
      const actions = /\/widgets\/[^/]+\/actions$|\/reviews\/[^/]+\/decision$/;
      await page.route(actions, (route) => route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ error: { code: 'run_not_waiting', message: 'This run is not waiting for a decision.' } }) }));
      await sendAnswer(page, LATER);
      const said = await told(page, 'This run no longer waits.');
      await shot(page, `no-longer-waits-${tag}`);
      check(`9 ${tag}: a refused answer says in plain words that the run no longer waits`, said.shown, { toasts: said.toasts });
      await page.unroute(actions);
      await toastsGone(page);
      const answered = await sendAnswer(page, LATER).then(() => until(async () => (await widgetsOf(H, thread)).filter((w) => w.kind === 'form').at(-1)?.state === 'submitted', 30));
      check(`9 ${tag}: Send answer on the card that is still open answers the question`, !!answered, { toasts: await page.locator('[data-sonner-toast]').allInnerTexts() });
    }

    /** The service says the decision is already on its way (the browser answers for it); the card stays as it is. */
    async function beingSent(page, press, what) {
      const actions = /\/widgets\/[^/]+\/actions$|\/reviews\/[^/]+\/decision$/;
      const message = 'This decision is already being sent.';
      await page.route(actions, (route) => route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ error: { code: 'run_active', message } }) }));
      await press();
      const said = await told(page, message);
      const plain = said.shown && !said.toasts.some((t) => /Couldn/.test(t));
      check(`9 ${what}: a decision that is already being sent is said in those words`, plain, { toasts: said.toasts });
      await page.unroute(actions);
      await toastsGone(page);
    }

    async function oldAnswer() {
      const { page, thread } = await ask(JAMES, 'member', SIZES[0], askQuestion(LATER), oldErrors);
      await page.locator('section').filter({ hasText: LATER.question }).last().getByRole('button', { name: 'Send answer' }).waitFor({ timeout: 90_000 });
      await refusedAnswer(page, await signedIn(JAMES), thread, 'member-1440');
      await page.context().close();
    }

    async function oldChatCards(email, who, size) {
      const tag = `${who}-${size.name}`;
      const H = await signedIn(email);
      const { page, thread } = await ask(email, who, size, askQuestion(QUESTION), oldErrors);
      await page.locator('section').filter({ hasText: QUESTION.question }).last().getByRole('button', { name: 'Send answer' }).waitFor({ timeout: 90_000 });
      const question = (await widgetsOf(H, thread)).filter((w) => w.kind === 'form').at(-1);
      await post(H, `/v1/chat/threads/${thread}/messages/${question.messageId}/widgets/${question.id}/actions`, { type: 'submit', values: { branch: 'Soho' } });
      await sendElsewhere(H, thread, writeCall());
      let held = (await waitingCard(H, thread))?.approvalId;
      await sendAnswer(page, QUESTION);
      let said = await told(page, 'This question was already answered.');
      let state = await newerWaits(H, thread, question.approvalId);
      check(`9 ${tag}: Send answer on an old question card says it was already answered, and the approval card is open`, said.shown && state.ok, { toasts: said.toasts, ...state });
      // A page that was not told does not read the conversation again: the next press needs the card that waits.
      if (!said.shown) await page.reload({ waitUntil: 'domcontentloaded' });
      await toastsGone(page);

      if (tag === 'member-1440') await beingSent(page, () => page.getByTestId('ask-first-card').last().getByTestId('ask-first-allow').click(), `${tag} chat card`);

      for (const [button, elsewhere, label] of [['ask-first-allow', 'rejected', 'Allow'], ['ask-first-deny', 'approved', 'Deny']]) {
        const card = page.getByTestId('ask-first-card').last();
        await card.getByTestId(button).waitFor({ timeout: 60_000 });
        await decideElsewhere(H, thread, elsewhere);
        await sendElsewhere(H, thread, writeCall());
        await card.getByTestId(button).click();
        said = await told(page, 'This approval was already decided.');
        if (label === 'Allow') await shot(page, `old-card-${tag}`);
        state = await newerWaits(H, thread, held);
        check(`9 ${tag}: ${label} on an old card says it was already decided, and shows the newer one`, said.shown && state.ok, { toasts: said.toasts, ...state });
        held = state.card ?? held;
        if (!said.shown) await page.reload({ waitUntil: 'domcontentloaded' });
        await toastsGone(page);
      }

      // A run that stops waiting between the card being drawn and the press: the browser answers for the service.
      await decideElsewhere(H, thread, 'rejected');
      await sendElsewhere(H, thread, askQuestion(LATER));
      await page.reload({ waitUntil: 'domcontentloaded' });
      await refusedAnswer(page, H, thread, tag);
      await page.context().close();
    }

    async function oldTasks(size) {
      const tag = `reviewer-${size.name}`;
      const H = await signedIn(JAMES);
      const R = await signedIn(MAYA);
      const { page: asker, thread } = await ask(JAMES, 'member', size, writeCall(), oldErrors);
      await asker.getByTestId('approval-waiting-on').last().waitFor({ timeout: 90_000 });
      await asker.context().close();
      const page = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, oldErrors);
      await page.setViewportSize({ width: size.width, height: size.height });
      watch(page, tag, oldErrors);
      let held;
      if (size === SIZES[0]) {
        await page.goto(`${consoleUrl}/work/tasks?review=${encodeURIComponent(thread)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('review-approve').waitFor({ timeout: 60_000 });
        await beingSent(page, () => page.getByTestId('review-approve').click(), `${tag} task`);
      }
      for (const [button, elsewhere, label] of [['review-approve', 'rejected', 'Approve'], ['review-reject', 'approved', 'Reject']]) {
        held = (await waitingCard(H, thread))?.approvalId;
        await page.goto(`${consoleUrl}/work/tasks?review=${encodeURIComponent(thread)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId(button).waitFor({ timeout: 60_000 });
        await decideElsewhere(R, thread, elsewhere);
        await sendElsewhere(H, thread, writeCall());
        await page.getByTestId(button).click();
        if (label === 'Reject') {
          await page.locator('#decision-reason').fill('not this one');
          await page.getByTestId(button).click();
        }
        const said = await told(page, /already decided|decided this task first/);
        const state = await newerWaits(H, thread, held);
        check(`9 ${tag}: ${label} on an old task says it was already decided, and the newer one is open`, said.shown && state.ok, { toasts: said.toasts, ...state });
        await toastsGone(page);
      }
      await page.context().close();
      return thread;
    }

    async function oldList(thread, size) {
      const tag = `reviewer-${size.name}`;
      const H = await signedIn(JAMES);
      const R = await signedIn(MAYA);
      const page = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, oldErrors);
      await page.setViewportSize({ width: size.width, height: size.height });
      watch(page, tag, oldErrors);
        const held = (await waitingCard(H, thread))?.approvalId;
        await page.goto(`${consoleUrl}/govern/reviews`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const row = page.getByRole('row').filter({ hasText: TITLE });
        await row.first().getByRole('checkbox').click({ timeout: 60_000 });
        await page.getByRole('button', { name: /^Approve/ }).last().waitFor({ timeout: 30_000 });
        const offered = (await page.locator('main').getByRole('button').allInnerTexts()).map(FLAT).filter(Boolean);
        check(`9 ${tag}: Reviews filters by risk and type, not workflow, and offers no bulk Reassign`, offered.some((t) => /^Risk/.test(t)) && offered.some((t) => /^Type/.test(t)) && offered.some((t) => /^Reject/.test(t)) && !offered.some((t) => /^(Workflow|Reassign)/.test(t)), offered);
        await decideElsewhere(R, thread, 'approved');
        await sendElsewhere(H, thread, writeCall());
        await page.getByRole('button', { name: /^Reject/ }).last().click();
        const dialog = page.getByRole('dialog');
        await dialog.locator('#bulk-reason').fill('not this one');
        await dialog.getByRole('button', { name: /^Reject/ }).click();
        const said = await told(page, /already decided/);
        const state = await newerWaits(H, thread, held);
        check(`9 ${tag}: a bulk Reject on an old list lists the row as skipped, already decided, and the newer one is open`, said.shown && state.ok, { toasts: said.toasts, ...state });
      await page.context().close();
    }

    try {
      const plan = [
        { size: SIZES[0], email: JAMES, who: 'member', decide: 'allow' },
        { size: SIZES[0], email: PRIYA, who: 'admin', decide: 'deny' },
        { size: SIZES[1], email: JAMES, who: 'member', decide: 'deny' },
        { size: SIZES[1], email: PRIYA, who: 'admin', decide: 'allow' },
      ];
      let expected = 0;
      let observed = false;
      for (const step of ONLY_OLD ? [] : plan) {
        const tag = `${step.who}-${step.size.name}`;
        const { page, thread } = await ask(step.email, step.who, step.size);
        const card = page.getByTestId('ask-first-card').last();
        const shown = await card.waitFor({ timeout: 90_000 }).then(() => true, () => false);
        await page.getByRole('button', { name: 'Stop', exact: true }).waitFor({ state: 'hidden', timeout: 60_000 }).catch(() => undefined);
        await card.getByTestId('ask-first-deny').waitFor({ timeout: 30_000 }).catch(() => undefined);
        await shot(page, `person-card-${tag}`);
        const buttons = shown ? await card.getByRole('button').allInnerTexts() : [];
        check(`2 ${tag}: the asker sees an Allow / Deny card and nothing has run`, shown && (await ran()).length === expected && buttons.some((b) => /^Deny$/.test(b)) && buttons.some((b) => /^Allow$/.test(b)), { shown, buttons, runs: (await ran()).length });
        check(`2 ${tag}: the card offers Allow and Deny and nothing else`, buttons.map(FLAT).sort().join() === 'Allow,Deny', buttons);
        // The plan's step and the tool row wait for the same person as the card.
        const planOf = async (nth) => page.locator('[data-testid="widget"][data-shape="steps"]').nth(nth).locator('li').evaluateAll((steps) => steps.map((li) => `${li.querySelector('svg[aria-label]')?.getAttribute('aria-label') ?? ''} | ${li.textContent.trim()}`)).catch(() => []);
        const waits = await planOf(0);
        const folded = page.getByTestId('folded-calls').last();
        if (await folded.count()) await folded.click();
        const row = page.getByTestId('chat-tool-call').last();
        await row.getByRole('button').first().click().catch(() => undefined);
        const rowText = FLAT(await row.innerText().catch(() => ''));
        await shot(page, `person-step-${tag}`);
        check(`2 ${tag}: the plan step and the tool row say they wait for the asker's approval, and nothing reads failed`, waits.some((s) => /^Waiting \| .*: waiting for your approval$/.test(s)) && !waits.some((s) => s.startsWith('Failed')) && /Waiting for your approval/.test(rowText), { waits, rowText });
        const box = await card.boundingBox();
        check(`2 ${tag}: the card fits the screen`, !!box && box.x >= 0 && box.x + box.width <= step.size.width + 1, box);

        if (!observed && step.who === 'member') {
          observed = true;
          const maya = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
          await maya.setViewportSize({ width: step.size.width, height: step.size.height });
          watch(maya, 'observer');
          await maya.goto(`${consoleUrl}/chat/${thread}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await maya.waitForLoadState('networkidle').catch(() => undefined);
          const seen = await maya.getByTestId('ask-first-card').count();
          const decide = await maya.getByTestId('ask-first-allow').count() + (await maya.getByTestId('ask-first-deny').count());
          await shot(maya, `person-card-other-member-${step.size.name}`);
          check('3 a member who did not ask sees no Allow or Deny', decide === 0, { cardDrawn: seen, buttons: decide, page: FLAT(await maya.locator('main').innerText().catch(() => '')).slice(0, 160) });
          await maya.context().close();
        }

        if (step.decide === 'allow') {
          await card.getByTestId('ask-first-allow').click();
          const rows = await until(async () => ((await ran()).length > expected ? await ran() : undefined), 60);
          if (rows?.length > expected) expected = rows.length;
          await page.getByTestId('approval-waiting-on').last().waitFor({ timeout: 30_000 }).catch(() => undefined);
          await shot(page, `person-allowed-${tag}`);
          await page.reload({ waitUntil: 'domcontentloaded' });
          const went = await until(async () => { const [first, next] = [await planOf(0), await planOf(1)]; return first.some((s) => /^Done \| .*: approved$/.test(s)) && next.length && next.every((s) => s.startsWith('Done')) ? { first, next } : undefined; }, 20);
          check(`4 ${tag}: the step says approved and the next reply's plan goes on`, !!went, went ?? { first: await planOf(0), next: await planOf(1) });
          check(`4 ${tag}: Allow runs the write once, shown in the executions list`, !!rows && rows.length === expected, { runs: rows?.length, all: (await rowsOf()).map((r) => `${r.status}/${r.outcome}/${r.denyReason ?? ''}/${r.effect}`) });
        } else {
          await card.getByTestId('ask-first-deny').click();
          await page.waitForTimeout(8_000);
          await shot(page, `person-denied-${tag}`);
          await page.reload({ waitUntil: 'domcontentloaded' });
          const refused = await until(async () => { const last = await planOf(1); return last.some((s) => /^Failed \| .*: not approved$/.test(s)) ? last : undefined; }, 20);
          check(`5 ${tag}: the step says not approved`, !!refused, refused ?? { first: await planOf(0), next: await planOf(1) });
          check(`5 ${tag}: Deny stops it, nothing more ran`, (await ran()).length === expected, { runs: (await ran()).length });
          check(`5 ${tag}: the card no longer offers Allow / Deny`, (await page.getByTestId('ask-first-allow').count()) === 0, FLAT(await card.innerText().catch(() => '')));
        }
        await page.context().close();
      }

      if (!ONLY_OLD) {
        // Allow on a card that waits runs that change; the next change in the chat asks again.
        const before = (await ran()).length;
        const { page } = await ask(JAMES, 'member', SIZES[0]);
        await page.getByTestId('ask-first-allow').last().click();
        await until(async () => (await ran()).length > before, 60);
        // The answered card keeps no button, so the Allow awaited below is the next card's.
        await page.getByTestId('ask-first-allow').waitFor({ state: 'detached', timeout: 60_000 });
        const box = page.getByRole('textbox', { name: /Message|Ask/ }).first();
        await box.fill(`call ${WRITE} ${JSON.stringify({ accountId: 'CHQ-2219' })}`);
        await page.locator('button[aria-label="Send"]').first().click();
        const asked = await page.getByTestId('ask-first-allow').last().waitFor({ timeout: 90_000 }).then(() => true, () => false);
        await shot(page, 'person-asked-again-member-1440');
        const runs = (await ran()).length - before;
        check('8 member-1440: after Allow the next change asks again, and writes nothing before the yes', asked && runs === 1, { asked, runs });
        expected = (await ran()).length;
        await page.context().close();
      }

      expectedRuns = (await ran()).length;
      // A member and an admin side by side: one width each in the full walk, both widths when step 9 runs alone.
      const PEOPLE = [[JAMES, 'member'], [PRIYA, 'admin']];
      const passes = ONLY_OLD ? SIZES.map((size) => [size, size]) : [SIZES];
      if (ONLY_ANSWER) await oldAnswer();
      else for (const sizes of passes) await Promise.all(PEOPLE.map(([email, who], i) => oldChatCards(email, who, sizes[i])));
      await until(async () => (await ran()).length >= expectedRuns, 60);
      check('9 the writes that ran are those the other window approved, after the old chat cards', (await ran()).length === expectedRuns, { runs: (await ran()).length, expectedRuns });

      if (!ONLY_ANSWER) {
        // Ask a reviewer: the asker gets no decision; the reviewer decides in Human Tasks.
        const roles = (await call('GET', `${platform}/v1/roles`, P)).data;
        const list = Array.isArray(roles) ? roles : roles?.data ?? [];
        const reviewerRole = 'reviewer';
        const sw = await put({ ask: true, answer: 'reviewer', reviewerRole, testAccountsNeverAsk: false });
        check('6 the admin switches to Ask a reviewer', sw.ok, { status: sw.status, reviewerRole, roles: list.map((r) => r.id ?? r.name) });
        await new Promise((r) => setTimeout(r, 35_000));
        expectedRuns = (await ran()).length;
        // The list is walked at 1440 only, while this walk's task is the one it holds.
        await oldList(await oldTasks(SIZES[0]), SIZES[0]);
        if (ONLY_OLD) await oldTasks(SIZES[1]);
        await until(async () => (await ran()).length >= expectedRuns, 60);
        check('9 the writes that ran are those the other window approved, after the old tasks and list', (await ran()).length === expectedRuns, { runs: (await ran()).length, expectedRuns });
        check('9 no page errors on the old pages but the refusals', oldErrors.every((e) => /status of 409/.test(e)), oldErrors.filter((e) => !/status of 409/.test(e)));
        expected = (await ran()).length;
        for (const size of ONLY_OLD ? [] : SIZES) {
          const { page, thread } = await ask(JAMES, 'member', size);
          const waiting = await page.getByTestId('approval-waiting-on').last().waitFor({ timeout: 90_000 }).then(() => true, () => false);
          await shot(page, `reviewer-asker-${size.name}`);
          const step = await page.locator('[data-testid="widget"][data-shape="steps"] li').evaluateAll((steps) => steps.map((li) => li.textContent.trim()));
          check(`7 ${size.name}: with a role chosen the plan step says a reviewer, and the role is not named`, step.some((s) => s.endsWith(': waiting for a reviewer to approve')), step);
          const own = await page.getByTestId('ask-first-card').count();
          const buttons = await page.getByRole('button', { name: /^(Allow|Deny|Approve|Reject)$/ }).count();
          check(`7 ${size.name}: the asker is told it waits and gets no decision`, waiting && own === 0 && buttons === 0 && (await ran()).length === expected, { waiting, ownCard: own, buttons, runs: (await ran()).length });
          if (size.name === '1440') {
            const priya = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
            watch(priya, 'reviewer');
            let form;
            try { form = await openHeldChatWrite(priya, consoleUrl, thread); } catch (e) { check('8 the reviewer opens it in Human Tasks', false, String(e).slice(0, 300)); }
            if (form) {
              await shot(priya, 'reviewer-human-tasks-1440');
              const sent = priya.waitForResponse((r) => r.request().method() === 'POST' && /\/decision$/.test(r.url()), { timeout: 90_000 }).catch(() => undefined);
              await priya.getByTestId('review-approve').click();
              const reauth = priya.getByRole('dialog').filter({ hasText: /Confirm it|password/i });
              if (await reauth.waitFor({ timeout: 10_000 }).then(() => true, () => false)) {
                await reauth.getByLabel(/password/i).first().fill(PASSWORD);
                await reauth.getByRole('button', { name: /confirm|sign in|continue/i }).last().click();
              }
              const res = await sent;
              const rows = await until(async () => ((await ran()).length > expected ? await ran() : undefined), 60);
              if (rows?.length > expected) expected = rows.length;
              check('8 the reviewer approves in Human Tasks and the write runs once', res?.status() === 200 && rows?.length === expected, { status: res?.status(), runs: rows?.length });
            }
            await priya.context().close();
          }
          await page.context().close();
        }
      }
      // A helper agent's change, held in the asking agent's chat: approved in Human Tasks, which then lists it.
      if (!ONLY_OLD) {
        const asker = (await call('POST', `${agents}/v1/agents`, J, { name: `Desk ${RUN}`, role: 'Asks the closer' })).data;
        const held = (await call('PUT', `${agents}/v1/agents/${asker.id}/spec`, J, await specBody(agents, J, asker.id, { toolIds: [`agent:${agent.id}`] }))).data;
        await call('POST', `${agents}/v1/agents/${asker.id}/publish-requests`, J, { version: held.version, note: 'uc-721' });
        const content = `call agent__${agent.id} ${JSON.stringify({ question: writeCall() })}`;
        const { page, thread } = await ask(JAMES, 'member', SIZES[0], content, errors, asker.id);
        await page.getByTestId('approval-waiting-on').last().waitFor({ timeout: 90_000 });
        const before = (await ran()).length;
        const reviewer = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
        watch(reviewer, 'helper-reviewer');
        const form = await openHeldChatWrite(reviewer, consoleUrl, thread);
        const sent = reviewer.waitForResponse((r) => r.request().method() === 'POST' && /\/decision$/.test(r.url()), { timeout: 90_000 });
        await reviewer.getByTestId('review-approve').click();
        const reauth = reviewer.getByRole('dialog').filter({ hasText: /Confirm it|password/i });
        if (await reauth.waitFor({ timeout: 10_000 }).then(() => true, () => false)) {
          await reauth.getByLabel(/password/i).first().fill(PASSWORD);
          await reauth.getByRole('button', { name: /confirm|sign in|continue/i }).last().click();
        }
        const answered = (await sent).status();
        const wrote = await until(async () => (await ran()).length === before + 1, 60);
        check('10 the reviewer approves a helper\'s change in Human Tasks and it is written once', answered === 200 && !!wrote, { answered, runs: (await ran()).length, before });
        await reviewer.goto(`${consoleUrl}/reviews/all`, { waitUntil: 'domcontentloaded' });
        await reviewer.getByRole('tab', { name: /Resolved/ }).click({ timeout: 60_000 });
        const listed = await reviewer.getByTestId(`review-row-${thread}`).first().waitFor({ timeout: 60_000 }).then(() => true, () => false);
        await shot(reviewer, 'helper-approved-human-tasks-1440');
        check('10 Human Tasks opens after it and lists the chat\'s task as resolved', listed, FLAT(await reviewer.locator('main').innerText()).slice(0, 300));
        await reviewer.context().close();
        await page.context().close();
      }
      check('no page errors', errors.length === 0, errors);
      check('no refused requests', failed.length === 0, failed);
    } finally {
      await browser.close();
    }
  },
  { platform: true, tools: { bank: true, gateway: true } },
);
finish();
