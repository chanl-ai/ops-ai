// uc-018 create, publish an agent and chat with it, ui layer: docs/usecases/agents-service/agent-create-publish-chat.md.
// Headless Chromium against a console whose Agents, Workflows and Cases call the agents service on the scripted model;
// chatting with the agent is a conversation in Chat (agents are not offered by Workflows' Start run).
import { AGENTS_PORT, check, chromium, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { chooseMatchedTool, openToolsPicker, searchMatchedTool } from '../../lib/tools_picker.mjs';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const TEAM = { 'X-Team-Id': 'team_ops' };
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);
const NAME = `Payee Checker ${Math.random().toString(36).slice(2, 6)}`;

await withUiStack(async (consoleUrl) => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    // The dev console works in team_platform until a team is picked; this script's rows are in team_ops.
    await page.addInitScript(() => sessionStorage.setItem('ops-team', 'team_ops'));
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    // The console chats on the documented thread routes only; a call to a private /chat path is a regression.
    const privateChat = [];
    page.on('request', (r) => {
      const u = new URL(r.url());
      if (u.port === String(AGENTS_PORT) && /^(\/v1)?\/chat(\/|$)/.test(u.pathname)) privateChat.push(`${r.method()} ${u.pathname}`);
    });

    // New agent opens the chat builder; Start blank creates a draft from a name and a role.
    await page.goto(`${consoleUrl}/build/agents/describe`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByTestId('builder-blank').click({ timeout: 120_000 });
    await page.getByLabel('Name').fill(NAME);
    await page.getByLabel('Role').fill('Checks new payees');
    const created = page.waitForResponse((r) => r.request().method() === 'POST' && r.url() === `${agents}/v1/agents`, { timeout: 60_000 });
    await page.getByTestId('blank-create').click();
    const createRes = await created;
    const agent = (await createRes.json()).data;
    // A new agent belongs to the team the person works as: the server takes it from the caller's token and team,
    // never from the body, and the console names it from the person's teams list.
    const ownTeam = (await page.getByRole('button', { name: /^Team: .+\. Switch team$/ }).first().getAttribute('aria-label'))?.replace(/^Team: (.+)\. Switch team$/, '$1');
    const sent = JSON.parse(createRes.request().postData() ?? '{}');
    const actingTeam = createRes.request().headers()['x-team-id'];
    check('the new agent is owned by the current team, and the request names no owner', !!ownTeam && !('owner' in sent) && !!actingTeam && agent?.teamId === actingTeam, { teamId: agent?.teamId, actingTeam, sent, ownTeam });
    check('Start blank creates a draft in the registry (201, not published)', createRes.status() === 201 && agent?.availability === 'not_published', { status: createRes.status(), availability: agent?.availability });
    const opened = await page.waitForURL(new RegExp(`/agents/${agent?.id}(/[a-z-]+)?([?#]|$)`), { timeout: 60_000 }).then(() => true, () => false);
    const header = await page.getByText(/ · used in \d+ workflow/).first().innerText({ timeout: 30_000 }).catch(() => '');
    check('the agent page names its team from the teams list', !!ownTeam && header.startsWith(`${ownTeam} · used in`), { header, ownTeam });
    // A builder's agent page shows its name as an editable title.
    const title = await page.getByTestId('page-title-input').first().inputValue({ timeout: 30_000 }).catch(() => '');
    check('the agent page opens on the new record', opened && title === NAME, { opened, title });
    // This stack has no model gateway, so the brief's Draft reaches spec/draft and is told no model answers for it.
    await page.getByTestId('agent-brief-draft').click({ timeout: 30_000 });
    await page.getByTestId('draft-brief-description').fill('Checks new payees before a first payment.');
    const drafted = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url() === `${agents}/v1/agents/spec/draft`, { timeout: 60_000 }));
    await page.getByTestId('draft-brief-submit').click();
    const draftRes = await drafted;
    const unavailable = await page.getByTestId('draft-brief-unavailable').waitFor({ timeout: 30_000 }).then(() => true, () => false);
    check('Draft on the brief asks spec/draft and says plainly when no model answers', draftRes?.status() === 503 && unavailable, { status: draftRes?.status() });
    await page.keyboard.press('Escape');
    const draftClosed = await page.getByTestId('draft-brief-description').waitFor({ state: 'hidden', timeout: 10_000 }).then(() => true, () => false);
    check('Escape closes the Draft dialog and leaves the page as it was', draftClosed);

    // Non-vacuous pair with the run below: before the publish the agent has no graph, so a thread on it is refused.
    const early = await fetch(`${agents}/v1/threads`, { method: 'POST', headers: { ...TEAM, 'Content-Type': 'application/json' }, body: JSON.stringify({ graph: `agent:${agent?.id}` }) });
    check('a thread on the draft agent is refused', early.status >= 400, early.status);

    // Grant lookup_account from the runtime's catalogue: the picker lists GET /v1/tools and nothing else.
    const catalogue = (await (await fetch(`${agents}/v1/tools?pageSize=200`, { headers: TEAM })).json()).data.data.map((t) => t.id).sort();
    // Add tools lists the apps the agent may be granted tools from; a search names the matching tools under their app.
    const appsRead = armed(page.waitForResponse((r) => r.request().method() === 'GET' && new URL(r.url()).pathname === `/v1/agents/${agent?.id}/tool-apps` && !new URL(r.url()).searchParams.get('search') && !new URL(r.url()).searchParams.has('granted'), { timeout: 60_000 }));
    // The Tools tab lists the agent's own apps (granted=true) as it opens; the picker's read is the unfiltered one.
    // Start blank opens Instructions; tools are granted on the agent's Tools tab.
    await page.goto(`${consoleUrl}/build/agents/${agent?.id}/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await openToolsPicker(page);
    const served = (await (await appsRead)?.json())?.data?.data ?? [];
    await page.getByTestId('tools-picker-search').waitFor({ timeout: 30_000 });
    const cards = await Promise.all(served.map((a) => page.getByTestId(`tools-app-${a.id}`).first().waitFor({ timeout: 15_000 }).then(() => true, () => false)));
    check('the tool picker shows a card for each app the server lists', served.length > 0 && cards.every(Boolean), { served: served.map((a) => a.id) });
    // Published workflows an agent can start are offered as their own app.
    check('published workflows are offered as an app', served.some((a) => a.kind === 'workflows'), { kinds: served.map((a) => a.kind) });
    const searched = armed(page.waitForResponse((r) => r.request().method() === 'GET' && new URL(r.url()).searchParams.get('search') === 'lookup_account' && new URL(r.url()).pathname === `/v1/agents/${agent?.id}/tool-apps`, { timeout: 60_000 }));
    const match = await searchMatchedTool(page, 'lookup_account', 'lookup_account');
    const hits = (await (await searched)?.json())?.data?.data ?? [];
    check('searching the tool finds it under its app, a tool of the runtime catalogue', hits.some((a) => a.matches.some((m) => m.id === 'lookup_account')) && catalogue.includes('lookup_account'), { hits: hits.map((a) => [a.id, a.matches.map((m) => m.id)]) });
    // The draft saves itself a second after the change: no Save dialog, no note, and the same version.
    const patched = armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${agent?.id}/spec`, { timeout: 60_000 }));
    await chooseMatchedTool(page, match);
    const patchRes = await patched;
    const saved = patchRes ? (await patchRes.json()).data : undefined;
    const status = await page.locator('[data-testid="save-state"][data-state="saved"]').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
    const dialogs = await page.getByRole('dialog').count();
    check('the grant autosaves into the one draft, v1, with no save dialog', patchRes?.status() === 200 && saved?.version === 1 && JSON.stringify(saved?.spec?.toolIds) === '["lookup_account"]' && status && dialogs === 0, { status: patchRes?.status(), version: saved?.version, toolIds: saved?.spec?.toolIds, shown: status, dialogs });

    await page.getByTestId('request-agent-publish').click();
    const publish = page.getByRole('dialog', { name: /^(Request publish of|Publish) v/ });
    await publish.getByLabel('What changed').fill('First publish');
    const requested = page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/agents/${agent?.id}/publish-requests`), { timeout: 60_000 });
    await publish.getByRole('button', { name: /^(Request publish|Publish)$/ }).click();
    const pubRes = await requested;
    const review = (await pubRes.json()).data;
    check('Request publish opens an approved agent_publish review (dev auto-approve)', pubRes.status() === 201 && review?.kind === 'agent_publish' && review?.status === 'approved', { status: pubRes.status(), kind: review?.kind, state: review?.status });

    await page.reload({ waitUntil: 'networkidle' });
    check('after the publish the header no longer offers Request publish', (await page.getByTestId('request-agent-publish').count()) === 0);
    // An edit after publish opens v2 as the draft; the history lists the draft and the published v1 only.
    const reopened = armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${agent?.id}/spec`, { timeout: 60_000 }));
    // The name is the header's editable title; any saved field opens the draft.
    await page.getByTestId('page-title-input').fill(`${NAME} (checks new payees twice)`);
    const after = reopened ? (await (await reopened)?.json())?.data : undefined;
    const history = (await (await fetch(`${agents}/v1/agents/${agent?.id}/versions`, { headers: TEAM })).json()).data ?? [];
    check('an edit after publish opens draft v2 and history lists v2 and v1', after?.version === 2 && after?.status === 'draft' && JSON.stringify(history.map((v) => [v.version, v.state])) === '[[2,"draft"],[1,"published"]]', { version: after?.version, status: after?.status, history: history.map((v) => [v.version, v.state]) });
    const graphs = (await (await fetch(`${agents}/v1/graphs`, { headers: TEAM })).json()).data.map((g) => g.name);
    check('its wrapper graph is listed by the runtime', graphs.includes(`agent:${agent?.id}`), graphs);

    // A published agent is talked to in Chat; Workflows' Start run lists workflows only (owner decision, 2026-10-18).
    await page.goto(`${consoleUrl}/chat?agent=${agent?.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    const box = page.getByLabel('Message');
    await box.waitFor({ timeout: 120_000 });
    await box.fill('Look up account CHQ-2219');
    const messaged = page.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/threads\/[^/]+\/runs\/stream$/.test(r.url()), { timeout: 120_000 });
    await page.getByRole('button', { name: 'Send' }).click();
    const chatRes = await messaged;
    check('the message reaches a conversation with the published agent', chatRes.status() < 300, chatRes.status());
    // The scripted model answers "Here is what I found." only after lookup_account returns; without the grant it answers
    // "I could not find that.", so the reply on the page shows the granted tool ran.
    const answered = await page.getByText('Here is what I found.').first().waitFor({ timeout: 120_000 }).then(() => true, () => false);
    check('the agent read the account with its granted tool and answered in the conversation', answered && (await page.getByText('I could not find that.').count()) === 0);

    // Rename, pin and rate the conversation; each survives a reload because the server stored it.
    const threadId = new URL(page.url()).pathname.split('/').at(-1);
    const RENAMED = `Payee check ${Math.random().toString(36).slice(2, 6)}`;
    await page.locator('[data-testid="chat-bar"] button:has([data-text])').first().click();
    const titleBox = page.getByLabel('Chat title');
    await titleBox.fill(RENAMED);
    const renamed = armed(page.waitForResponse((r) => r.request().method() === 'PATCH' && r.url() === `${agents}/v1/threads/${threadId}`, { timeout: 30_000 }));
    await titleBox.press('Enter');
    const pinned = armed(page.waitForResponse((r) => r.request().method() === 'PATCH' && r.url() === `${agents}/v1/threads/${threadId}`, { timeout: 30_000 }));
    await (await renamed);
    await page.getByRole('button', { name: 'Chat actions' }).click();
    await page.getByRole('menuitem', { name: 'Pin' }).click();
    const pinRes = await pinned;
    const rated = armed(page.waitForResponse((r) => r.request().method() === 'PATCH' && new URL(r.url()).pathname.startsWith(`/v1/threads/${threadId}/messages/`), { timeout: 30_000 }));
    await page.getByRole('button', { name: 'Good answer' }).last().click();
    const rateRes = await rated;
    check('rename, pin and rate each write the thread routes', pinRes?.status() === 200 && rateRes?.status() === 204, { pin: pinRes?.status(), rate: rateRes?.status() });
    await page.reload({ waitUntil: 'domcontentloaded' });
    const shownTitle = await page.locator('[data-testid="chat-bar"] button:has([data-text])').first().innerText({ timeout: 60_000 }).catch(() => '');
    const stored = (await (await fetch(`${agents}/v1/threads/${threadId}`, { headers: TEAM })).json()).data ?? {};
    const rating = (stored.messages ?? []).filter((m) => m.role === 'assistant').at(-1)?.feedback?.rating;
    check('after a reload the conversation keeps its new title, its pin and its rating', shownTitle === RENAMED && stored.title === RENAMED && stored.pinned === true && rating === 'up', { shownTitle, title: stored.title, pinned: stored.pinned, rating });
    // A second way in: the chat builder's Upload spec takes the file the command line applies, then the same page edits,
    // tests and publishes it.
    const UPLOADED = `Payee Desk ${Math.random().toString(36).slice(2, 6)}`;
    const SPEC = { name: 'payee-desk.yaml', mimeType: 'application/yaml', buffer: Buffer.from(`apiVersion: ops.ai/v2\nname: ${UPLOADED}\nrole: Checks new payees\ninstructions: Look up the account before you answer.\ntoolIds:\n  - lookup_account\n`) };
    await page.goto(`${consoleUrl}/build/agents`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByTestId('create-agent-button').click({ timeout: 120_000 });
    await page.getByTestId('builder-upload').click({ timeout: 120_000 });
    await page.getByTestId('upload-spec').waitFor({ timeout: 30_000 });
    await page.getByTestId('upload-input').setInputFiles(SPEC);
    const ready = await page.getByTestId('upload-file').getByText('Ready to create').waitFor({ timeout: 30_000 }).then(() => true, () => false);
    check('the spec file is checked and ready to create', ready, ready ? undefined : await page.getByTestId('upload-spec').innerText().catch(() => ''));
    const posted = page.waitForResponse((r) => r.request().method() === 'POST' && r.url() === `${agents}/v1/agents`, { timeout: 60_000 });
    await page.getByTestId('upload-create').click();
    const upRes = await posted;
    const up = (await upRes.json()).data;
    await page.waitForURL(/\/build\/agents\/[^/]+\/instructions/, { timeout: 60_000 });
    check('Upload spec creates the agent from the file, a draft that holds its tool', upRes.status() === 201 && up?.name === UPLOADED && up?.availability === 'not_published' && JSON.stringify(up?.toolIds) === '["lookup_account"]', { status: upRes.status(), name: up?.name, toolIds: up?.toolIds });

    // Edit the spec: the page saves the change by itself into the same draft.
    const brief = page.getByTestId('agent-brief');
    await brief.waitFor({ timeout: 120_000 });
    await brief.getByText('Look up the account before you answer.').click({ timeout: 60_000 });
    await page.keyboard.press('End');
    const edited = armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${up?.id}/spec`, { timeout: 60_000 }));
    await page.keyboard.type(' Say which payee you checked.', { delay: 25 });
    const editRes = await edited;
    check('editing the spec saves the brief into the draft with no dialog', editRes?.status() === 200 && (editRes.request().postData() ?? '').includes('Say which payee you checked.') && (await page.getByRole('dialog').count()) === 0, { status: editRes?.status() });

    // Test chat in the editor: the panel beside the brief answers on the draft, and the reply shows the tool ran.
    const panel = page.getByTestId('agent-test-panel');
    await panel.waitFor({ timeout: 60_000 });
    await panel.getByRole('textbox').first().fill('Look up account CHQ-2219');
    await panel.getByRole('button', { name: 'Send', exact: true }).click();
    const tested = await panel.getByText('Here is what I found.').first().waitFor({ timeout: 120_000 }).then(() => true, () => false);
    check('the test chat beside the editor answers on the draft after its tool ran', tested && (await panel.getByText('I could not find that.').count()) === 0);

    // Publish: the product may open a review for another publisher, so what it opened is recorded and asserted by kind.
    await page.getByTestId('request-agent-publish').click({ timeout: 60_000 });
    const dialog = page.getByRole('dialog', { name: /^(Request publish of|Publish) v/ });
    await dialog.getByLabel('What changed').fill('Uploaded from a spec');
    const asked = page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith(`/v1/agents/${up?.id}/publish-requests`), { timeout: 60_000 });
    await dialog.getByRole('button', { name: /^(Request publish|Publish)$/ }).click();
    const askRes = await asked;
    const ask = (await askRes.json()).data;
    check('publishing the uploaded agent opens an agent_publish review', askRes.status() === 201 && ask?.kind === 'agent_publish' && ['approved', 'pending'].includes(ask?.status), { status: askRes.status(), kind: ask?.kind, state: ask?.status });

    // The editor at phone width: the brief and the test panel are reachable and the page does not scroll sideways.
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${consoleUrl}/build/agents/${up?.id}`, { waitUntil: 'networkidle', timeout: 120_000 });
    // The editor puts its text in after the page is drawn, so the network going quiet does not mean it is there.
    const phone = page.getByTestId('agent-brief');
    await phone.waitFor({ timeout: 60_000 });
    const drawn = Date.now();
    const came = await phone.getByText('Say which payee you checked.').waitFor({ timeout: 30_000 }).then(() => true, () => false);
    console.log(`the brief's text ${came ? 'came' : 'did not come'} ${Date.now() - drawn} ms after the brief was drawn`);
    const phoneBrief = await phone.innerText();
    const sideways = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
    const held = came ? undefined : (await (await fetch(`${agents}/v1/agents/${up?.id}`, { headers: TEAM })).json()).data?.brief?.howToAnswer;
    check('at 390 the uploaded agent shows its edited brief and the page does not scroll sideways', came && !sideways, { sideways, brief: phoneBrief, howToAnswer: held });
    check('the console called no private /chat route', privateChat.length === 0, privateChat);
    check('no page errors', errors.length === 0, errors);
  } finally {
    await browser.close();
  }
});

finish();
