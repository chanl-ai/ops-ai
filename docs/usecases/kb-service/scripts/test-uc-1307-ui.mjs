// uc-1307 try a search with other options before saving them, ui layer: docs/usecases/knowledge/try-a-search-with-other-options.md,
// steps 1 to 6, 9 and 11. James, a builder, opens Test on a base with three pages in two collections, narrows a run, raises a
// floor, adds an agent's answer and saves the raised floor; Ravi, a viewer, tries options and is offered no save.
import { AGENTS_PORT, KB_PORT, PLATFORM_PORT, check, chromium, consoleSignIn, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';
import { saveAgent } from '../../lib/agent_save.mjs';
import { openResult } from '../../lib/test_panel.mjs';

const kb = `http://127.0.0.1:${KB_PORT}`;
const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const PASSWORD = 'northfield-demo';
const JAMES = 'j.richardson@harborpine.example';
const RAVI = 'r.menon@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const QUESTION = 'what does a wire cost';
// Three of its four counted words are on the fees page: enough for the saved floor, not for the highest one.
const LOOSER = 'what does an outgoing wire cost today';
// Words of the fees page and of the limits page, so both collections have a passage for it.
const BOTH = 'does a wire above 10,000 dollars cost more';
const PAGES = {
  Pricing: [['fees', 'Fees', '## Wires\n\nAn outgoing wire has a cost of 25 dollars. An incoming wire has no cost.']],
  Limits: [
    ['limits', 'Limits', '## Wires\n\nA wire above 10,000 dollars needs a second approver.'],
    ['travel', 'Travel', '## Travel notices\n\nA customer tells the branch before using a card abroad.'],
  ],
};
const armed = (p) => (p.catch(() => undefined), p);
const drawn = (locator, timeout = 30_000) => locator.first().waitFor({ timeout }).then(() => true, () => false);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const J = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const send = async (url, method, path, body) => (await (await fetch(`${url}${path}`, { method, headers: J, body: body ? JSON.stringify(body) : undefined })).json()).data;
      const fees = await send(kb, 'POST', '/v1/knowledge-bases', { name: `Fees ${TAG}`, owner: JAMES });
      const empty = await send(kb, 'POST', '/v1/knowledge-bases', { name: `Empty ${TAG}`, owner: JAMES });
      for (const [collection, pages] of Object.entries(PAGES)) {
        const source = await send(kb, 'POST', '/v1/sources', { type: 'text', name: `${collection} ${TAG}`, collection, kbIds: [fees.id] });
        for (const [name, title, text] of pages) await send(kb, 'POST', `/v1/sources/${source.id}/items`, { name, title, text });
      }
      for (let i = 0; i < 90; i++) {
        const rows = (await send(kb, 'GET', `/v1/knowledge-bases/${fees.id}/documents?pageSize=50`))?.data ?? [];
        if (rows.length === 3 && rows.every((r) => r.status === 'indexed')) break;
        await new Promise((r) => setTimeout(r, 2000));
      }
      const agent = await send(agents, 'POST', '/v1/agents', { name: `Fees desk ${TAG}`, role: 'Answers the branch about fees' });
      await saveAgent(agents, J, agent.id, { collections: [fees.id] });
      const before = (await send(kb, 'GET', `/v1/knowledge-bases/${fees.id}`)).retrieval;

      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      await page.setViewportSize({ width: 1440, height: 900 });
      const agentCalls = [];
      page.on('request', (r) => r.method() === 'POST' && r.url().startsWith(agents) && agentCalls.push(r.url()));
      const openTest = async (p, id) => {
        await p.goto(`${consoleUrl}/data/knowledge/${id}?tab=playground`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await p.getByTestId('kb-playground').waitFor({ timeout: 120_000 });
      };
      // One run: the question, Run, and the query's own request body and the summary line it ends with.
      const run = async (p, question) => {
        await p.locator('#pg-question').fill(question);
        const asked = armed(p.waitForResponse((r) => r.request().method() === 'POST' && /\/query$/.test(r.url()), { timeout: 60_000 }));
        await p.getByTestId('pg-ask').click();
        const res = await asked;
        await openResult(p).catch(() => {});
        return {
          body: res ? JSON.parse(res.request().postData() ?? '{}') : {},
          titles: await p.getByTestId('pg-piece-link').allInnerTexts(),
          summary: (await p.getByTestId('pg-summary').innerText().catch(() => '')).replace(/\s+/g, ' '),
        };
      };
      const openMore = async (p) => {
        if (!(await p.locator('#pg-keyword-floor').count())) await p.getByTestId('pg-more').click();
        await p.locator('#pg-keyword-floor').waitFor({ timeout: 30_000 });
      };

      // 1 Search only: the options are closed, no agent is chosen, the fees page is first and no agent is called.
      await openTest(page, fees.id);
      const closed = (await page.locator('#pg-keyword-floor').count()) === 0;
      const hint = await page.getByTestId('pg-more-hint').innerText();
      const first = await run(page, QUESTION);
      check('1a Test opens with the question, Run and the options closed', closed && /Search mode, floors, narrowing, and an agent’s answer/.test(hint), { closed, hint });
      check('1b the run sends the question alone and lists the fees page first', Object.keys(first.body).join() === 'question' && /Fees/.test(first.titles[0] ?? ''), { body: first.body, titles: first.titles });
      check('1c search only: no tab for an agent and no request to the agents service', (await page.getByTestId('pg-tab-agent').count()) === 0 && agentCalls.length === 0, agentCalls);
      check('1d the summary line says what ran, with no floors and no narrowing', /^\d+ chunks? · [\d.]+ seconds · ran with /.test(first.summary) && !/floors|narrowed/.test(first.summary), first.summary);
      await shootBothWidths(page, 'knowledge', 'uc-1307-run', async () => page.waitForTimeout(400));
      await page.setViewportSize({ width: 1440, height: 900 });

      // 2 Narrowed to one collection: nothing of the fees page, and the summary names the collection.
      await openMore(page);
      await page.getByTestId('pg-collection').click();
      await page.getByRole('option', { name: 'Limits', exact: true }).click();
      const line = await page.getByTestId('pg-changed-line').innerText();
      const narrowed = await run(page, BOTH);
      check('2a the run carries the collection, finds passages and none is of the fees page', narrowed.body.collection === 'Limits' && narrowed.titles.length > 0 && narrowed.titles.every((t) => !/Fees/.test(t)), { body: narrowed.body, titles: narrowed.titles });
      check('2b the summary and the line under Run say it was narrowed', /narrowed to collection Limits\.$/.test(narrowed.summary) && /^Narrowed for this test\. Nothing is saved\./.test(line), { summary: narrowed.summary, line });

      // 3 The keyword floor at its highest: fewer passages or none, and the option is marked changed.
      await page.getByTestId('pg-reset').click();
      const loose = await run(page, LOOSER);
      await openMore(page);
      await page.locator('#pg-keyword-floor').fill('1');
      const marked = await drawn(page.getByTestId('pg-changed-threshold'), 5000);
      const high = await run(page, LOOSER);
      check('3a with the keyword floor at its highest there are fewer passages or none', high.body.trial?.threshold === 1 && loose.titles.length > 0 && high.titles.length < loose.titles.length, { before: loose.titles, after: high.titles, body: high.body });
      check('3b the floor is marked changed and the summary names both floors', marked && /floors 100% keywords and \d+% meaning/.test(high.summary), { marked, summary: high.summary });
      // A number is typed through a lower one: 0 on the way to 0.7 stays in the box, and the floor is 0.7 when typing ends.
      const floor = page.locator('#pg-keyword-floor');
      await floor.fill('');
      await floor.pressSequentially('0');
      const onTheWay = await floor.inputValue();
      await floor.pressSequentially('.7');
      const typed = Number(await floor.inputValue());
      check('3c a floor can be typed: 0 stays while typing and 0.7 is kept', onTheWay === '0' && typed === 0.7, { onTheWay, typed });
      // A person who may edit the base tries a floor below the saved one for one run; the base keeps its own.
      await floor.fill('0');
      const low = await run(page, LOOSER);
      const kept = (await send(kb, 'GET', `/v1/knowledge-bases/${fees.id}`)).retrieval;
      check('3d a builder’s run carries a floor below the saved one and the base keeps its floor', before.threshold > 0 && low.body.trial?.threshold === 0 && /floors 0% keywords/.test(low.summary) && kept.threshold === before.threshold, { body: low.body, summary: low.summary, saved: before.threshold, kept: kept.threshold });
      await page.getByTestId('pg-reset').click();

      // 4 An agent chosen: its answer is in the second tab, the passages of the search stay in the first.
      await page.getByTestId('pg-agent').click();
      await page.getByRole('option', { name: `Fees desk ${TAG}` }).click();
      const withAgent = await run(page, QUESTION);
      const searchTab = withAgent.titles.length > 0 && (await page.getByTestId('pg-tab-search').getAttribute('data-state')) === 'active';
      await page.getByTestId('pg-tab-agent').click();
      const answered = await drawn(page.getByTestId('pg-answer'), 90_000);
      check('4 the agent’s answer is in the second tab and the search’s passages stay in the first', searchTab && answered && !('agentId' in withAgent.body) && agentCalls.length > 0, { searchTab, answered, body: withAgent.body });
      // 4b A marker of the agent's answer is a named control; pressed, the document opens over the sheet at the cited passage.
      const marker = page.getByTestId('pg-marker').first();
      const named = /^Citation \d+: open the chunk in /.test((await marker.getAttribute('aria-label').catch(() => '')) ?? '');
      await marker.focus();
      await page.keyboard.press('Enter');
      const openedAt = await drawn(page.getByTestId('cited-piece').or(page.getByTestId('cited-page-chunk')), 60_000);
      check('4b a citation marker is a named control that opens the cited passage over the Test sheet', named && openedAt && (await page.getByTestId('kb-test-sheet').count()) === 1 && /\/data\/knowledge\/[^/]+$/.test(new URL(page.url()).pathname), { named, openedAt, url: page.url() });
      await shootBothWidths(page, 'knowledge', 'uc-1307-cited-passage', async () => page.waitForTimeout(400));
      await page.keyboard.press('Escape');
      await shootBothWidths(page, 'knowledge', 'uc-1307-agent-tab', async () => page.waitForTimeout(400));
      await page.setViewportSize({ width: 1440, height: 900 });

      // 5 A base with nothing indexed says so, with a link to its Documents tab; the question and Run are off.
      await openTest(page, empty.id);
      const said = await drawn(page.getByTestId('pg-nothing-indexed').getByText('Nothing to search yet'));
      const link = await page.getByTestId('pg-nothing-indexed').getByRole('link', { name: 'Open Documents' }).getAttribute('href').catch(() => null);
      const off = (await page.locator('#pg-question').isDisabled()) && (await page.getByTestId('pg-ask').isDisabled());
      check('5 an empty base says nothing can be searched yet, links to Documents and takes no question', said && /tab=documents/.test(link ?? '') && off, { said, link, off });
      await shootBothWidths(page, 'knowledge', 'uc-1307-nothing-indexed', async () => page.waitForTimeout(400));
      await page.setViewportSize({ width: 1440, height: 900 });

      // 6 Save as this base's settings: asked once, the raised floor alone is sent, the collection is not saved.
      await openTest(page, fees.id);
      await openMore(page);
      await page.getByTestId('pg-collection').click();
      await page.getByRole('option', { name: 'Limits', exact: true }).click();
      const raised = Math.min(1, Math.round(((before.meaningThreshold ?? 0) + 0.1) * 100) / 100);
      await page.locator('#pg-meaning-floor').fill(String(raised));
      await page.getByTestId('pg-save').click();
      const dialog = page.getByRole('dialog', { name: /Save as .* settings\?/ });
      const askedOnce = (await drawn(dialog)) && /Meaning floor/.test(await dialog.innerText()) && /collection Limits\) is not saved/.test(await dialog.innerText());
      const saving = armed(page.waitForResponse((r) => r.request().method() === 'PATCH' && r.url().endsWith(`/v1/knowledge-bases/${fees.id}`), { timeout: 60_000 }));
      await dialog.getByRole('button', { name: 'Save settings' }).click();
      const savedRes = await saving;
      const sent = savedRes ? JSON.parse(savedRes.request().postData() ?? '{}') : {};
      const after = (await send(kb, 'GET', `/v1/knowledge-bases/${fees.id}`)).retrieval;
      check('6a the save asks once and names the floor and the narrowing it leaves out', askedOnce, await dialog.innerText().catch(() => ''));
      check('6b only the raised meaning floor is sent', savedRes?.status() === 200 && JSON.stringify(sent) === JSON.stringify({ retrieval: { meaningThreshold: raised } }), sent);
      check('6c the base keeps the new floor, its keyword floor and its collections', after.meaningThreshold === raised && after.threshold === before.threshold && JSON.stringify(after.scopeCollections ?? []) === JSON.stringify(before.scopeCollections ?? []), after);
      await openTest(page, fees.id);
      await openMore(page);
      const reopened = { floor: Number(await page.locator('#pg-meaning-floor').inputValue()), collection: (await page.getByTestId('pg-collection').innerText()).trim(), line: await page.getByTestId('pg-changed-line').count() };
      check('6d opened again, the panel starts on the new floor with every collection and nothing changed', reopened.floor === raised && reopened.collection === 'All collections' && reopened.line === 0, reopened);

      // The same panel at phone width.
      await page.setViewportSize({ width: 390, height: 844 });
      await openTest(page, fees.id);
      const phone = await run(page, QUESTION);
      const box = await page.getByTestId('pg-summary').boundingBox();
      check('at 390 wide a run lists its passages and the summary line stays inside the screen', phone.titles.length > 0 && !!box && box.x >= 0 && box.x + box.width <= 390, box);

      // 11 A viewer tries every option of the search and is offered no save and no agent.
      const ravi = await consoleSignIn(browser, consoleUrl, RAVI, PASSWORD, errors);
      await ravi.setViewportSize({ width: 1440, height: 900 });
      await openTest(ravi, fees.id);
      await openMore(ravi);
      await ravi.locator('#pg-keyword-floor').fill('1');
      const theirs = await run(ravi, LOOSER);
      const offered = { save: await ravi.getByTestId('pg-save').count(), agent: await ravi.getByTestId('pg-agent').count(), reset: await ravi.getByTestId('pg-reset').count() };
      check('11 a viewer runs with a raised floor and has no way to save', theirs.body.threshold === 1 && /floors 100% keywords/.test(theirs.summary) && offered.save === 0 && offered.agent === 0 && offered.reset === 1, { body: theirs.body, summary: theirs.summary, offered });
      // A viewer may only raise a floor: one left below the saved one says so, and goes back to it when focus leaves the field.
      const theirFloor = ravi.locator('#pg-keyword-floor');
      await theirFloor.fill('0');
      const says = await drawn(ravi.getByText(/A test can only raise this floor\. This run uses the saved \d+%\./), 5000);
      await ravi.locator('#pg-question').focus();
      const settled = Number(await theirFloor.inputValue());
      check('11a a viewer’s floor below the saved one says the run uses the saved one, and settles to it on leaving the field', says && settled === after.threshold, { says, settled, saved: after.threshold });
      const stays = (await send(kb, 'GET', `/v1/knowledge-bases/${fees.id}`)).retrieval;
      check('11b the base’s settings are as the builder left them', stays.threshold === after.threshold && stays.meaningThreshold === after.meaningThreshold, stays);

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true },
);

finish();
