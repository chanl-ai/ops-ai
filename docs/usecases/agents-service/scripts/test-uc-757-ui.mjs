// uc-757 ui layer: docs/usecases/agents-service/a-builder-writes-a-skill-with.md, steps 10 and up. A builder opens a skill
// page and an agent page, types @ in the brief, adds a tool the agent lacks from the menu, sees what it adds, the save
// lands, and the test panel shows the step tracker; a reviewer reads both pages read-only. Platform sign-in (James
// builds, Maya reviews), the demo stack's fake model. A tool picked in the middle of a step's sentence is saved as the
// step's tool, and the chat view shows a skill a reviewer's rejection ended. The tracker line draws what the Runtime reports on a reply
// (`skillRun`); the model here does not run a skill, so the thread read is given that field at the network edge and the
// server side of it is proved by the api script.
import { AGENTS_PORT, PLATFORM_PORT, TOOLS_PORT, check, chromium, evidenceDir, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';
import { specBody, saveAgent } from '../../lib/agent_save.mjs';
import { caretAtLineEnd, lineOf as lineOfIn, showView, textBox } from './rich-text.mjs';

// The brief's own headings, which the spec keeps as sections beside the ones a builder adds.
const FIXED_KINDS = ['purpose', 'goal', 'how_to_answer', 'hand_off', 'examples', 'never', 'success'];
const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const PASSWORD = 'northfield-demo';
const JAMES = 'j.richardson@harborpine.example';
const MAYA = 'm.okafor@harborpine.example';
const PRIYA = 'p.shah@harborpine.example';
const RUN = Math.random().toString(36).slice(2, 6);
const AREA = 'agents-service';
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const as = (token) => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' });
const armed = (p) => (p.catch(() => undefined), p);
// The skill page saves itself a second after a change; Save in the header sends it now when the change still waits.
const saveSkill = (p) => p.getByTestId('save-skill-draft').click({ timeout: 2_000 }).catch(() => undefined);

await withUiStack(
  async (consoleUrl) => {
    const J = as(await tokenFor(JAMES));
    const made = async (path, body, method = 'POST') => {
      const res = await fetch(`${agents}${path}`, { method, headers: J, body: JSON.stringify(body) });
      const json = await res.json();
      if (!json.data) throw new Error(`setup ${path}: ${res.status} ${JSON.stringify(json).slice(0, 300)}`);
      return json.data;
    };
    const skill = await made('/v1/skills', {
      name: `Card dispute walk ${RUN}`,
      ownerTeam: 'team_ops',
      useWhen: 'The cardholder disputes a charge.',
      instructions: 'Say what each step found before moving on.',
      steps: [{ do: 'Ask which charge is disputed.' }, { do: 'Look the charge up and say what it shows.' }, { do: 'Tell the cardholder what happens next.' }],
    });
    const agent = await made('/v1/agents', { name: `Dispute desk ${RUN}`, role: 'Helps cardholders with disputes' });
    await made(`/v1/agents/${agent.id}/spec`, await specBody(agents, J, agent.id, { brief: { purpose: 'Help cardholders dispute a charge.', goal: 'Every dispute ends with a clear next step.', howToAnswer: 'Keep answers short.', never: ['Promise a refund before the review'], success: ['The cardholder knows what happens next'] } }), 'PUT');

    const browser = await chromium.launch();
    const errors = [];
    const failed = [];
    // True only while step 16 aborts the agent spec save on purpose; the one request it fails is excused, nothing else.
    let abortingSpecSave = false;
    const abortedOnPurpose = (r) => abortingSpecSave && r.method() === 'PUT' && /\/v1\/agents\/[^/]+\/spec$/.test(r.url()) && r.failure()?.errorText === 'net::ERR_FAILED';
    const watch = (page, who) => {
      page.on('pageerror', (e) => errors.push(`${who}: ${e.message} ${(e.stack ?? '').split('\n').slice(1, 4).join(' ')}`));
      // React's warnings arrive as a format string with `%s`; the arguments name the components.
      page.on('console', (m) => {
        if (m.type() !== 'error' || /Failed to load resource/.test(m.text())) return;
        const at = errors.push(`${who}: ${m.text()}`) - 1;
        void Promise.all(m.args().map((a) => a.jsonValue().catch(() => '?'))).then((args) => (errors[at] = `${who}: ${args.map(String).join(' | ').slice(0, 600)}`));
      });
      // A reply's stream is closed by the browser when the page is resized or left after the reply ended; that is not a failure.
      // So is a link's prefetch (`_rsc`) the browser drops when the page is left before it answers.
      // Likewise a static chunk or a GET the browser cancels when the walk navigates away; only ERR_ABORTED is excused.
      const dropped = (r) => (r.method() === 'POST' && /\/(?:chat\/threads\/[^/]+\/messages|v1\/threads\/[^/]+\/runs\/stream)$/.test(r.url())) || (r.method() === 'POST' && /\/v1\/skills\/[^/]+\/text$/.test(r.url()) && r.failure()?.errorText === 'net::ERR_ABORTED') || ((/[?&]_rsc=/.test(r.url()) || /\/_next\/static\//.test(r.url()) || r.method() === 'GET') && r.failure()?.errorText === 'net::ERR_ABORTED');
      page.on('requestfailed', (r) => !dropped(r) && !abortedOnPurpose(r) && failed.push(`${who}: ${r.method()} ${r.url()} ${r.failure()?.errorText}`));
      // A save refused because someone else saved first (409) is the step under test, for the agent and the skill draft.
      const stale = (r) => r.status() === 409 && ((r.request().method() === 'PUT' && /\/v1\/agents\/[^/]+\/spec$/.test(r.url())) || (r.request().method() === 'PUT' && /\/v1\/skills\/[^/]+\/draft$/.test(r.url())));
      // The walk's policy change ends the pages' tokens, so a page's next call answers 401 and the console renews the
      // token and sends it again (request-identity.ts). Such a 401 fails the walk only if that resend never succeeds.
      page.on('response', (r) => {
        const call = `${who}: ${r.request().method()} ${r.url()}`;
        if (r.status() === 401) renewed.set(call, (renewed.get(call) ?? 0) + 1);
        else if (r.status() < 300 && renewed.get(call)) renewed.set(call, renewed.get(call) - 1);
        else if (r.status() >= 400 && !stale(r)) failed.push(`${who}: ${r.status()} ${r.request().method()} ${r.url()}`);
      });
    };
    const renewed = new Map();
    const unrenewed = () => [...renewed].filter(([, n]) => n > 0).map(([call]) => `401 never resent with success: ${call}`);
    const signIn = async (email) => {
      const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
      watch(page, email.split('@')[0]);
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(email);
      await page.getByLabel('Password').fill(PASSWORD);
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      return page;
    };
    try {
      const page = await signIn(JAMES);

      // 10. The skill page: the notes and steps are one text, and the endings hint reads.
      const doc = page.getByTestId('rich-text');
      const lineOf = (text) => lineOfIn(page, text);
      await page.goto(`${consoleUrl}/build/skills/${skill.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await doc.waitFor({ timeout: 120_000 });
      await lineOf('Tell the cardholder what happens next').waitFor({ timeout: 60_000 });
      const notes = await doc.innerText();
      check('10 the skill page draws its notes and three steps as one text', ['Say what each step found', 'Ask which charge is disputed', 'Look the charge up', 'Tell the cardholder what happens next'].every((t) => notes.includes(t)), notes);
      // A skill made by the New skill dialog holds only section headings; the text shows those as empty.
      const blank = await made('/v1/skills', { name: `Blank walk ${RUN}`, ownerTeam: 'team_ops', useWhen: 'Never, it is blank.', instructions: '## Steps\n1.\n\n## Rules\n-\n\n## Examples\n\n\n## Output format\n' });
      await page.goto(`${consoleUrl}/build/skills/${blank.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await doc.waitFor({ timeout: 120_000 });
      const empty = await doc.innerText();
      check('10 a blank skill\'s text starts empty', !/## Steps|## Rules/.test(empty), { empty });
      await page.goto(`${consoleUrl}/build/skills/${skill.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await lineOf('Look the charge up').waitFor({ timeout: 60_000 });
      // Endings and results sit on the Settings tab.
      await page.getByTestId('skill-settings-tab-trigger').click();
      const endings = page.getByTestId('skill-results-section');
      await endings.waitFor({ timeout: 30_000 });
      check('10 the endings section says when another skill\'s step passes', /passes only if this skill ends as done/.test(await endings.innerText()), await endings.innerText());
      await page.getByRole('tab', { name: /^Instructions/ }).click();
      await lineOf('Look the charge up').waitFor({ timeout: 30_000 });
      // A tool picked in the middle of a step's sentence becomes the tool the step runs, drawn once as a mention.
      await caretAtLineEnd(page, 'Look the charge up');
      await page.keyboard.type(' with @');
      const picker = page.getByTestId('caret-menu');
      await picker.getByRole('option').first().waitFor({ timeout: 60_000 });
      await page.keyboard.press('Enter');
      await lineOf('Look the charge up').getByTestId('reference-chip').waitFor({ timeout: 30_000 }).catch(() => undefined);
      const drawn = await page.getByTestId('skill-text-editor').getByTestId('reference-chip').count();
      // The Tools field lists what the text mentions, read-only, once the text holds the mention.
      const picked = (await lineOf('Look the charge up').getByTestId('reference-chip').innerText()).trim();
      const rows = page.getByTestId('skill-tools-rows').locator(':scope > *');
      const toolRow = rows.filter({ hasText: 'In the steps' });
      await toolRow.first().waitFor({ timeout: 30_000 }).catch(() => undefined);
      const toolRows = await rows.allInnerTexts();
      check('10 the Tools list shows the tool the text mentions, with no Remove', (await toolRow.count()) === 1 && (await toolRow.getByRole('button').count()) === 0, { picked, toolRows });
      const stored = armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/skills/${skill.id}/draft`, { timeout: 60_000 }));
      await saveSkill(page);
      const keptSteps = (await (await stored).json()).data?.content?.steps ?? [];
      const kept = keptSteps.find((s) => (s.do ?? '').includes('Look the charge up')) ?? {};
      check(
        '10 a tool picked mid-sentence is saved as the step\'s tool and drawn once',
        drawn === 1 && ['tool', 'agent', 'workflow'].includes(kept.use?.kind) && kept.do?.includes(`@${kept.use.kind}:${kept.use.id}`),
        { drawn, kept, keptSteps },
      );
      // Someone else saves first: James's save is refused. Reload shows their text and keeps his as a read-only copy,
      // and nothing saves over their text unless he chooses to.
      await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 60_000 });
      // Their save lands before his next change, so the save of his change is the one refused.
      await made(`/v1/skills/${skill.id}/publish-requests`, { note: 'use case' });
      const open = (await (await fetch(`${agents}/v1/skills/${skill.id}`, { headers: J })).json()).data;
      const THEIRS = 'Ask whether there is anything else.';
      await made(`/v1/skills/${skill.id}/draft`, { name: `Card dispute renamed ${RUN}`, source: `${open.text}\n${THEIRS}`, baseVersion: open.version, baseDigest: open.digest }, 'PUT');
      await caretAtLineEnd(page, 'Tell the cardholder what happens next');
      // One insert, as a paste is: the check is about what Reload keeps, not about key-by-key typing.
      await page.keyboard.insertText(' Then thank them.');
      // A resize to phone width and back draws the page's columns again; the unsaved text and its save stay.
      await page.setViewportSize({ width: 390, height: 844 });
      await page.waitForTimeout(800);
      await page.setViewportSize({ width: 1440, height: 1000 });
      await lineOf('Then thank them.').waitFor({ timeout: 10_000 }).catch(() => undefined);
      check('10 his text survives a resize to 390 and back', /Then thank them\./.test(await doc.innerText()), await doc.innerText());
      await saveSkill(page);
      const staleAlert = page.getByTestId('skill-stale-base');
      const refusedStale = await staleAlert.waitFor({ timeout: 60_000 }).then(() => true, () => false);
      await page.getByTestId('skill-stale-reload').click();
      await staleAlert.waitFor({ state: 'detached', timeout: 60_000 }).catch(() => undefined);
      await lineOf(THEIRS).waitFor({ timeout: 60_000 }).catch(() => undefined);
      const afterReload = await doc.innerText();
      const fields = await page.locator('input').evaluateAll((els) => els.map((el) => el.value));
      check(
        '10 after someone else saves first, Reload shows their text and name, not his',
        refusedStale && afterReload.includes(THEIRS) && !/Then thank them\./.test(afterReload) && fields.includes(`Card dispute renamed ${RUN}`),
        { refusedStale, afterReload, fields },
      );
      const notice = page.getByTestId('skill-kept-copy');
      await page.getByTestId('skill-kept-copy-open').click();
      const copy = page.getByTestId('skill-kept-copy-text');
      await copy.waitFor({ timeout: 10_000 }).catch(() => undefined);
      const copyText = (await copy.innerText().catch(() => '')) ?? '';
      const copyLocked = await copy.locator('[contenteditable="true"]').count();
      check('10 his text is kept as a read-only copy he can open', (await notice.count()) === 1 && /Then thank them\./.test(copyText) && copyLocked === 0, { copyText, copyLocked });
      await shootBothWidths(page, AREA, 'uc-757-skill-kept-copy', async () => {
        await page.waitForTimeout(600);
        await notice.scrollIntoViewIfNeeded().catch(() => undefined);
      });
      // He copies his sentence across by hand; the save keeps their text with it, and their name.
      await caretAtLineEnd(page, THEIRS);
      await page.keyboard.insertText(' Then thank them.');
      const onTop = armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/skills/${skill.id}/draft`, { timeout: 60_000 }));
      await saveSkill(page);
      const top = (await (await onTop).json()).data ?? {};
      const topSteps = top.content?.steps ?? [];
      const said = topSteps.map((s) => s.do ?? '').join('\n');
      check('10 the save after Reload keeps their text and what he copied in', top.name === `Card dispute renamed ${RUN}` && said.includes(THEIRS) && /Then thank them\./.test(said) && topSteps.some((s) => s.use?.id === kept.use?.id), { name: top.name, topSteps });
      await page.getByTestId('skill-kept-copy-drop').click();
      check('10 dropping the copy closes the notice', (await notice.count()) === 0, await notice.count());
      // The race: Reload refetches the skill, and the editor must open on that copy, not on the one read before it.
      // Five rounds in a row on a page whose timers run late, so the cache tells the page a moment after the read lands.
      const raced = await made('/v1/skills', { name: `Reload race ${RUN}`, ownerTeam: 'team_ops', useWhen: 'The cardholder asks what happens next.', instructions: '', source: 'Say hello to the cardholder.\nTell them what happens next.' });
      const slow = await page.context().newPage();
      watch(slow, 'james-slow');
      await slow.addInitScript(() => {
        const real = window.setTimeout.bind(window);
        window.setTimeout = (fn, ms, ...rest) => real(fn, ms === undefined || ms === 0 ? 60 : ms, ...rest);
      });
      const slowLine = (text) => lineOfIn(slow, text);
      const rounds = [];
      for (let n = 1; n <= 5; n += 1) {
        await slow.goto(`${consoleUrl}/build/skills/${raced.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await slowLine('Tell them what happens next').waitFor({ timeout: 120_000 });
        await caretAtLineEnd(slow, 'Tell them what happens next');
        await slow.keyboard.insertText(` mine${n}.`);
        const read = (await (await fetch(`${agents}/v1/skills/${raced.id}`, { headers: J })).json()).data;
        const put = await fetch(`${agents}/v1/skills/${raced.id}/draft`, { method: 'PUT', headers: J, body: JSON.stringify({ source: `${read.text}\nSay theirs${n}.`, baseVersion: read.version, baseDigest: read.digest }) });
        await saveSkill(slow);
        await slow.getByTestId('skill-stale-base').waitFor({ timeout: 30_000 });
        await slow.getByTestId('skill-stale-reload').click();
        await slow.getByTestId('skill-stale-base').waitFor({ state: 'detached', timeout: 30_000 }).catch(() => undefined);
        await slowLine(`theirs${n}`).waitFor({ timeout: 30_000 }).catch(() => undefined);
        const shown = await slow.getByTestId('rich-text').innerText();
        await slow.getByTestId('skill-kept-copy-open').click().catch(() => undefined);
        const copied = await slow.getByTestId('skill-kept-copy-text').innerText().catch(() => '');
        // Long enough for a save to land, were one going to.
        await slow.waitForTimeout(1500);
        const stored = (await (await fetch(`${agents}/v1/skills/${raced.id}`, { headers: J })).json()).data?.text ?? '';
        rounds.push({ n, put: put.status, shown: shown.includes(`theirs${n}`) && !shown.includes(`mine${n}`), copy: copied.includes(`mine${n}`), kept: stored.includes(`theirs${n}`) && !stored.includes(`mine${n}`) });
        await slow.getByTestId('skill-kept-copy-drop').click().catch(() => undefined);
      }
      check('10 Reload shows the newest saved text and keeps his as a copy, five times in a row', rounds.every((r) => r.put === 200 && r.shown && r.copy && r.kept), rounds);
      await slow.close();
      await shootBothWidths(page, AREA, 'uc-757-skill-admin', async () => {
        await page.waitForTimeout(600);
        await page.getByTestId('skill-results-section').scrollIntoViewIfNeeded().catch(() => undefined);
      });

      // 10. A skill written as text with an if line: each condition is marked, "checked" when the tool above returns what it
      // tests and "agent decides" when it is the agent's own words.
      const guardedSource = `Look the charge up with @${kept.use.kind}:${kept.use.id}\nif the cardholder sounds unsure:\n    Offer to explain the review.\nTell the cardholder what happens next`;
      const guarded = await made('/v1/skills', { name: `Guarded walk ${RUN}`, ownerTeam: 'team_ops', useWhen: 'The cardholder disputes a charge.', instructions: '', source: guardedSource });
      await page.setViewportSize({ width: 1440, height: 1000 });
      await page.goto(`${consoleUrl}/build/skills/${guarded.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await lineOf('Offer to explain the review').waitFor({ timeout: 60_000 });
      // The editor draws no per-line label; the text's reading marks each if line, and a condition in words is the agent's to decide.
      const reading = (await (await fetch(`${agents}/v1/skills/${guarded.id}/text`, { method: 'POST', headers: J, body: JSON.stringify({ text: guardedSource }) })).json()).data;
      const ifLine = (reading?.lines ?? []).find((l) => l.kind === 'if');
      check('10 an if line in words is read as one the agent decides', ifLine?.how === 'agent', reading?.lines);
      await shootBothWidths(page, AREA, 'uc-757-skill-text-admin', async () => {});

      await page.setViewportSize({ width: 1440, height: 1000 });
      // 11. The agent page: @ in the brief lists a tool the agent lacks, with what picking it adds; the save lands.
      await page.setViewportSize({ width: 1440, height: 1000 });
      await page.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const brief = page.getByTestId('agent-brief');
      await brief.waitFor({ timeout: 120_000 });
      await page.getByTestId('agent-uses-link').waitFor({ timeout: 60_000 });
      // The document editor draws after the page's own fields, so its headings are waited for before they are counted.
      await brief.getByRole('group').nth(4).waitFor({ timeout: 60_000 }).catch(() => undefined);
      check('11 the brief has its headings and the uses line is a link', (await brief.getByRole('group').count()) >= 5 && /^Uses /.test(await page.getByTestId('agent-uses-link').innerText()), await page.getByTestId('agent-uses-link').innerText());
      // An optional block with nothing in it is one line at phone width: its text and hint are not drawn, and an Add
      // link stands beside its heading. Add draws the block, and its hint then takes its own height, so a wrapped hint
      // never runs under the next line. Non-vacuous: a block drawn open before Add fails the first check, and a hint
      // that floats out of its block fails the second.
      const bare = await made('/v1/agents', { name: `Bare desk ${RUN}`, role: 'Has an empty brief' });
      await page.setViewportSize({ width: 390, height: 844 });
      await page.goto(`${consoleUrl}/build/agents/${bare.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const examples = brief.locator('[data-field="brief.examples"]');
      await brief.locator('[data-collapsed="yes"]').first().waitFor({ timeout: 120_000 }).catch(() => undefined);
      const folded = await brief.locator('[data-collapsed="yes"]').evaluateAll((els) => els.map((el) => ({ field: el.getAttribute('data-field'), text: [...el.querySelectorAll('.is-empty')].reduce((sum, line) => sum + line.getBoundingClientRect().height, 0), add: (el.querySelector('[data-testid^="brief-add-"]')?.getBoundingClientRect().height ?? 0) > 0 })));
      check(
        '11 at 390 wide an empty optional block is one line: its text is not drawn and an Add link is',
        folded.length > 0 && folded.every((f) => f.text === 0 && f.add) && folded.some((f) => f.field === 'brief.examples'),
        folded,
      );
      await page.getByTestId('brief-add-brief.examples').click({ timeout: 10_000 }).catch(() => undefined);
      await examples.locator('.is-empty').first().waitFor({ timeout: 10_000 }).catch(() => undefined);
      const hints = (await examples.locator('.is-empty').evaluateAll((els) => els.map((el) => ({ hint: parseFloat(getComputedStyle(el, '::before').height), box: el.getBoundingClientRect().height })))).filter((h) => h.box > 0);
      check('11 at 390 wide the block Add draws is as tall as its hint', hints.length > 0 && hints.every((h) => h.box >= h.hint - 1) && hints.some((h) => h.hint > 30), hints);
      await page.screenshot({ path: evidenceDir('media', AREA, 'uc-757-empty-brief-admin-390.png'), fullPage: true });
      await page.setViewportSize({ width: 1440, height: 1000 });
      await page.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('agent-uses-link').waitFor({ timeout: 60_000 });
      const how = brief.getByRole('group', { name: 'How to answer' });
      // The block's own text box takes the caret; the group's middle can fall on its heading, which takes none.
      await how.getByTestId('rich-text').click();
      await page.keyboard.press('End');
      await page.keyboard.type(' Start with @');
      const menu = page.getByTestId('caret-menu');
      await menu.getByRole('option').first().waitFor({ timeout: 60_000 });
      // The note under the list belongs to the highlighted row: step down until it is one the agent lacks.
      const adds = /Adds .* to this agent/;
      for (let i = 0; i < 12 && !adds.test(await menu.innerText()); i++) await page.keyboard.press('ArrowDown');
      check("12 the brief's @ menu lists a tool the agent lacks, with what picking it adds", adds.test(await menu.innerText()), await menu.innerText());
      // The open menu is drawn at 1440 only: a resize remounts the layout and closes it.
      await page.screenshot({ path: evidenceDir('media', AREA, 'uc-757-agent-menu-admin-1440.png') });
      const added = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url() === `${agents}/v1/agents/${agent.id}/references`, { timeout: 60_000 }));
      await page.keyboard.press('Enter');
      check('13 picking it adds it to the agent', (await added).ok());
      const saved = armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${agent.id}/spec`, { timeout: 60_000 }));
      check('14 the brief saves on its own and the status says it', (await saved).ok() && (await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 }).then(() => true, () => false)), await page.getByTestId('save-state').innerText());
      const after = (await (await fetch(`${agents}/v1/agents/${agent.id}`, { headers: J })).json()).data;
      check('15 the agent now holds the tool and its brief mentions it', after.toolIds.length === 1 && /@tool:/.test(after.brief.howToAnswer), { toolIds: after.toolIds, how: after.brief?.howToAnswer });

      // 16. The model and limits form stays closed until opened; the leave guard holds unsaved text.
      await page.getByTestId('agent-settings-tab-trigger').click();
      await page.getByTestId('agent-model-limits').waitFor({ timeout: 60_000 });
      check('16 the Settings tab opens to the model, thinking and the rules and limits', (await page.getByTestId('agent-model-limits').isVisible()) && (await page.getByTestId('agent-rules-and-limits').isVisible()));
      // This agent has no model chosen, as every agent made from the SDK or the command line: how it thinks still saves.
      const thought = page.waitForResponse((r) => r.request().method() === 'PUT' && r.url().endsWith(`/v1/agents/${agent.id}/spec`), { timeout: 60_000 });
      await page.locator('#ag-thinking').click();
      await page.getByRole('option', { name: 'High' }).click();
      const saidHigh = (await (await thought).json()).data?.spec?.modelSettings?.thinking;
      check('16 with no model chosen, a change to Thinking still saves', saidHigh === 'high', saidHigh);

      // 16b. Leaving right after a change: by a link the change is stored first and the page leaves with no question;
      // when the save cannot go through, Back asks (Save and leave, Discard) and Discard drops the change.
      const thinkingNow = async () => {
        const a = (await (await fetch(`${agents}/v1/agents/${agent.id}`, { headers: J })).json()).data;
        return a.patterns?.thinking ?? a.modelSettings?.thinking ?? a.spec?.modelSettings?.thinking;
      };
      const waitFor = async (ok, ms) => {
        const end = Date.now() + ms;
        while (Date.now() < end) {
          if (await ok()) return true;
          await new Promise((r) => setTimeout(r, 50));
        }
        return false;
      };
      const backToAgent = async () => {
        await page.goto(`${consoleUrl}/build/workflows`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('agent-settings-tab-trigger').click();
        await page.locator('#ag-thinking').waitFor({ timeout: 60_000 });
      };
      await page.locator('#ag-thinking').click();
      await page.getByRole('option', { name: 'Low' }).click();
      const sidebarLink = page.locator('[data-sidebar="sidebar"] a[href="/build/workflows"]').first();
      if (!(await sidebarLink.isVisible())) await page.getByRole('button', { name: /toggle sidebar/i }).first().click();
      await sidebarLink.click();
      const leftByLink = await page.waitForURL((u) => u.pathname === '/build/workflows', { timeout: 8_000 }).then(() => true, () => false);
      const askedByLink = await page.getByTestId('leave-guard').count();
      const lowStored = await waitFor(async () => (await thinkingNow()) === 'low', 5_000);
      check('16 leaving by a link right after a change to Thinking leaves with it stored', leftByLink && askedByLink === 0 && lowStored, { leftByLink, askedByLink, lowStored, thinking: await thinkingNow() });
      await backToAgent();
      await page.locator('#ag-thinking').click();
      await page.getByRole('option', { name: 'High' }).click();
      await waitFor(async () => (await thinkingNow()) === 'high', 15_000);
      await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 });

      await backToAgent();
      abortingSpecSave = true;
      await page.route(/\/v1\/agents\/[^/]+\/spec/, (route) => (route.request().method() === 'PUT' ? route.abort() : route.continue()));
      try {
        await page.locator('#ag-thinking').click();
        await page.getByRole('option', { name: 'Low' }).click();
        await page.goBack();
        const dialog = page.getByTestId('leave-guard');
        const asked = await dialog.waitFor({ timeout: 10_000 }).then(() => true, () => false);
        const offers = asked ? { saveAndLeave: await dialog.getByRole('button', { name: 'Save and leave' }).count(), discard: await dialog.getByTestId('leave-guard-discard').count() } : null;
        if (asked) await dialog.getByTestId('leave-guard-discard').click();
        const leftByBack = await page.waitForURL((u) => u.pathname === '/build/workflows', { timeout: 8_000 }).then(() => true, () => false);
        const kept = await thinkingNow();
        check('16 when the save fails, Back asks to Save and leave or Discard, and Discard drops the change', asked && offers.saveAndLeave === 1 && offers.discard === 1 && leftByBack && kept === 'high', { asked, offers, leftByBack, thinking: kept });
      } finally {
        await page.unroute(/\/v1\/agents\/[^/]+\/spec/);
        abortingSpecSave = false;
      }

      // 16c. Leaving while a good save is in flight, on a page the service keeps marked unsaved: the service writes thinking
      // back as medium (the PUT's answer and every read of the agent), so the page still differs from what it stored after
      // the save. It must wait for the save, ask nothing and go once the save returns 200, whatever the page's own
      // unsaved mark says.
      await backToAgent();
      const normalised = (body) => {
        for (const holder of [body?.data?.spec?.modelSettings, body?.data?.modelSettings, body?.data?.patterns]) if (holder && 'thinking' in holder) holder.thinking = 'medium';
        return body;
      };
      let heldSaves = 0;
      let releaseSave;
      const saveGate = new Promise((r) => (releaseSave = r));
      const agentRoute = new RegExp(`/v1/agents/${agent.id}(/spec)?$`);
      await page.route(agentRoute, async (route) => {
        if (route.request().method() === 'PUT' && (heldSaves += 1) === 1) await saveGate;
        const res = await route.fetch();
        return route.fulfill({ response: res, json: normalised(await res.json()) });
      });
      try {
        await page.locator('#ag-thinking').click();
        await page.getByRole('option', { name: 'Low' }).click();
        const sidebarGo = page.locator('[data-sidebar="sidebar"] a[href="/build/workflows"]').first();
        if (!(await sidebarGo.isVisible())) await page.getByRole('button', { name: /toggle sidebar/i }).first().click();
        await sidebarGo.click();
        await waitFor(async () => heldSaves >= 1, 10_000);
        // Absence: while the save has not returned the page neither asks nor goes; there is no event to wait for.
        await page.waitForTimeout(1500);
        const askedWhileHeld = await page.getByTestId('leave-guard').count();
        const wentEarly = new URL(page.url()).pathname === '/build/workflows';
        releaseSave();
        const leftAfter = await page.waitForURL((u) => u.pathname === '/build/workflows', { timeout: 8_000 }).then(() => true, () => false);
        const askedAfter = await page.getByTestId('leave-guard').count();
        const lowStoredNow = await waitFor(async () => (await thinkingNow()) === 'low', 5_000);
        check('16 leaving while a good save is in flight waits for it and leaves with no question, on a page still marked unsaved', askedWhileHeld === 0 && !wentEarly && leftAfter && askedAfter === 0 && lowStoredNow, { askedWhileHeld, wentEarly, leftAfter, askedAfter, lowStoredNow });
        if (askedAfter) await page.getByTestId('leave-guard-keep').click();
      } finally {
        releaseSave();
        await page.unroute(agentRoute);
      }
      // The stored copy holds low; put it back to high for the steps below.
      await backToAgent();
      await page.locator('#ag-thinking').click();
      await page.getByRole('option', { name: 'High' }).click();
      await waitFor(async () => (await thinkingNow()) === 'high', 15_000);
      await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 });
      await page.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });

      // 20. Priya saves the agent while James has it open: his next change is not saved over hers, and the page says so.
      const agentSave = (r) => r.request().method() === 'PUT' && r.url().endsWith(`/v1/agents/${agent.id}/spec`);
      // She changes the brief's Goal; he then changes its Job. The brief is saved whole, so his save must carry her Goal.
      const opened = (await (await fetch(`${agents}/v1/agents/${agent.id}`, { headers: J })).json()).data;
      const herGoal = 'Every dispute ends with a dated next step.';
      const hers = await saveAgent(agents, as(await tokenFor(PRIYA)), agent.id, { skillMenu: 'attached', brief: { ...opened.brief, goal: herGoal }, patterns: { ...opened.patterns, parallelReads: false } });
      const refused = page.waitForResponse(agentSave, { timeout: 60_000 });
      // Thinking's save from step 16 lands first; the brief is read-only while a save is in flight.
      await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 });
      await page.getByTestId('agent-instructions-tab-trigger').click();
      // The brief's editor draws after the tab opens; text typed before it is ready goes nowhere.
      await brief.locator('[contenteditable="true"]').first().waitFor({ timeout: 30_000 });
      // The Job's own text box: the group's middle can fall on its heading, which takes no cursor.
      await brief.getByRole('group', { name: 'Job' }).getByTestId('rich-text').click();
      await page.keyboard.press('End');
      await page.keyboard.insertText(' By phone or chat.');
      const typed = await brief.getByText('By phone or chat.').first().waitFor({ timeout: 10_000 }).then(() => true, () => false);
      // Thinking sits in the same group of settings as the parallel reads she switched off, on the Settings tab; the
      // draft is kept across tabs.
      await page.getByTestId('agent-settings-tab-trigger').click();
      await page.locator('#ag-thinking').click();
      await page.getByRole('option', { name: 'Low' }).click();
      const refusedWith = (await refused).status();
      // The notice sits above the brief, on Instructions.
      await page.getByTestId('agent-instructions-tab-trigger').click();
      const told = await page.getByTestId('agent-stale-base').waitFor({ timeout: 30_000 }).then(() => page.getByTestId('agent-stale-base').innerText(), () => '');
      check('20 a change made after another person saved is refused, and the page says who saved', hers.ok && refusedWith === 409 && /p\.shah@harborpine\.example saved a newer draft/.test(told), { hers: hers.status, refusedWith, told });
      const resent = page.waitForResponse((r) => agentSave(r) && r.ok(), { timeout: 60_000 });
      await page.getByTestId('agent-stale-reload').click();
      // The save answers the spec; the agent read is what the page draws from it.
      await resent;
      const both = (await (await fetch(`${agents}/v1/agents/${agent.id}`, { headers: J })).json()).data;
      check('20 reloading keeps his unsaved change and hers, in the brief and in a group of settings', / By phone or chat\.$/.test(both?.brief?.purpose ?? '') && both?.brief?.goal === herGoal && both?.patterns?.thinking === 'low' && both?.patterns?.parallelReads === false && both?.skillMenu === 'attached' && (await page.getByTestId('agent-stale-base').count()) === 0, { typed, purpose: both?.brief?.purpose, goal: both?.brief?.goal, patterns: both?.patterns, skillMenu: both?.skillMenu });

      // 21. His own save from elsewhere is no clash to tell him about: the page reads the agent again and saves.
      await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 });
      await saveAgent(agents, J, agent.id, { skillMenu: 'team' });
      const answers = [];
      const note = (r) => agentSave(r) && answers.push(r.status());
      page.on('response', note);
      const landed = page.waitForResponse((r) => agentSave(r) && r.ok(), { timeout: 60_000 });
      await page.getByTestId('agent-settings-tab-trigger').click();
      await page.locator('#ag-thinking').click();
      await page.getByRole('option', { name: 'High' }).click();
      await landed;
      const mine = (await (await fetch(`${agents}/v1/agents/${agent.id}`, { headers: J })).json()).data;
      page.off('response', note);
      check('21 after his own save elsewhere the change saves with no message', answers.join() === '409,200' && mine?.patterns?.thinking === 'high' && mine?.skillMenu === 'team' && (await page.getByTestId('agent-stale-base').count()) === 0, { answers, thinking: mine?.patterns?.thinking, skillMenu: mine?.skillMenu });

      // 20, the limits. An agent on a model that takes a temperature, opened by James on a page of its own: two fields
      // of his go in one save, and what Priya saves to one limit while he changes another is kept beside his.
      const lim = await page.context().newPage();
      try {
        lim.setDefaultTimeout(30_000);
        const alias = (await (await fetch(`${agents}/v1/model-aliases`, { headers: J })).json()).data[0].name;
        const desk = await made('/v1/agents', { name: `Limits desk ${RUN}`, role: 'Answers within its limits', model: alias });
        const P = as(await tokenFor(PRIYA));
        const deskSave = (r) => r.request().method() === 'PUT' && r.url().endsWith(`/v1/agents/${desk.id}/spec`);
        const deskSpec = async () => (await (await fetch(`${agents}/v1/agents/${desk.id}/spec`, { headers: J })).json()).data.spec;
        const settled = () => lim.locator('[data-testid="save-state"][data-state="saved"]').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const range = (spec) => JSON.stringify(spec.limits?.temperature ?? null);
        let saves = 0;
        lim.on('request', (r) => { if (r.method() === 'PUT' && r.url().endsWith(`/v1/agents/${desk.id}/spec`)) saves += 1; });
        const open = async () => {
          await lim.goto(`${consoleUrl}/build/agents/${desk.id}/settings`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await lim.locator('#lim-temp').waitFor({ timeout: 120_000 });
        };
        // One save of his own: armed first, then the edit, then the page reading Saved.
        const saved = async (edit) => {
          const done = lim.waitForResponse((r) => deskSave(r) && r.ok(), { timeout: 60_000 }).catch(() => undefined);
          await edit();
          await done;
          return settled();
        };
        // The model's settings open from the Instructions tab; the draft is kept across tabs.
        const modelTemperature = async (value) => {
          await lim.getByTestId('agent-instructions-tab-trigger').click();
          await lim.getByTestId('agent-model-button').click();
          await lim.getByTestId('knob-temperature').fill(value);
          await lim.getByTestId('agent-model-done').click();
          await lim.getByTestId('agent-settings-tab-trigger').click();
          await lim.locator('#lim-temp').waitFor({ timeout: 60_000 });
        };
        await open();
        await saved(() => lim.locator('#lim-temp').click());
        // While Highest is empty nothing saves; the Temperature set under Model meanwhile goes with the range.
        let before = saves;
        await lim.locator('#lim-temp-max').fill('');
        await modelTemperature('0.5');
        await lim.waitForTimeout(5_000);
        const heldBack = saves === before && (await lim.locator('#lim-temp-max').inputValue()) === '';
        let read = await saved(async () => {
          await lim.locator('#lim-temp-max').fill('1');
          await lim.locator('#lim-temp-max').blur();
        });
        let now = await deskSpec();
        check('20 a Temperature set under Model while Highest was empty is stored with the range in one save', heldBack && saves === before + 1 && read && now.modelSettings?.temperature === 0.5 && now.limits?.temperature?.min === 0 && now.limits?.temperature?.max === 1, { heldBack, saves, before, read, modelSettings: now.modelSettings, limit: now.limits?.temperature });
        before = saves;
        await lim.locator('#lim-temp-max').fill('');
        await modelTemperature('0.7');
        await lim.waitForTimeout(5_000);
        const heldAgain = saves === before;
        read = await saved(() => lim.locator('#lim-temp').click());
        now = await deskSpec();
        check('20 a Temperature set under Model is stored by the save that switches the limit off', heldAgain && saves === before + 1 && read && now.modelSettings?.temperature === 0.7 && now.limits?.temperature === undefined, { heldAgain, saves, before, read, modelSettings: now.modelSettings, limit: now.limits?.temperature ?? null });

        // Two people. She saves one setting through the API while he has the page open; his next change to another is
        // refused, and after Reload one save holds both.
        const round = async (hers, his) => {
          const sent = await saveAgent(agents, P, desk.id, hers(await deskSpec()));
          const refused = lim.waitForResponse(deskSave, { timeout: 60_000 }).then((r) => r.status(), () => 0);
          await his();
          const status = await refused;
          await lim.getByTestId('agent-instructions-tab-trigger').click();
          const told = await lim.getByTestId('agent-stale-base').waitFor({ timeout: 30_000 }).then(() => true, () => false);
          const resent = lim.waitForResponse((r) => deskSave(r) && r.ok(), { timeout: 60_000 }).then(() => true, () => false);
          await lim.getByTestId('agent-stale-reload').click();
          const landed = await resent;
          const readSaved = await settled();
          await lim.getByTestId('agent-settings-tab-trigger').click();
          await lim.locator('#lim-temp').waitFor({ timeout: 60_000 });
          return { hers: sent.status, status, told, landed, readSaved, spec: await deskSpec() };
        };
        const clash = (r) => r.hers === 200 && r.status === 409 && r.told && r.landed && r.readSaved;
        const shown = (r) => ({ ...r, spec: undefined, limits: r.spec.limits, modelSettings: r.spec.modelSettings });
        // The range is on again and the page opened again, so Default shows the agent's own 0.7.
        await saved(() => lim.locator('#lim-temp').click());
        await open();
        const defaultShown = await lim.locator('#lim-temp-default').inputValue();
        let r = await round(
          ({ limits: l }) => ({ limits: { ...l, temperature: { ...l.temperature, max: 0.9 } } }),
          async () => {
            await lim.locator('#lim-temp-min').fill('0.2');
            await lim.locator('#lim-temp-min').blur();
          },
        );
        check('20 she lowers Highest while he raises Lowest: one range holds both', clash(r) && r.spec.limits?.temperature?.min === 0.2 && r.spec.limits?.temperature?.max === 0.9 && r.spec.modelSettings?.temperature === 0.7, shown(r));
        const instr = r.spec.limits?.callersMayAddInstructions === true;
        r = await round(
          ({ limits: l }) => ({ limits: { ...l, temperature: { ...l.temperature, max: 0.8 } } }),
          async () => {
            await lim.locator('#lim-temp-default').fill('');
            await lim.locator('#lim-instr').click();
          },
        );
        check('20 he empties Default and changes another limit while she changes Highest: her Highest, his limit, and the agent keeps its 0.7', defaultShown === '0.7' && clash(r) && r.spec.limits?.temperature?.min === 0.2 && r.spec.limits?.temperature?.max === 0.8 && r.spec.limits?.callersMayAddInstructions === !instr && r.spec.modelSettings?.temperature === 0.7, { defaultShown, ...shown(r) });
        r = await round(
          ({ limits: l }) => ({ limits: { ...l, callersMayAddInstructions: instr } }),
          () => lim.locator('#lim-temp').click(),
        );
        check('20 he switches the temperature limit off while she changes another limit: the range stays off and her change is kept', clash(r) && r.spec.limits?.temperature === undefined && r.spec.limits?.callersMayAddInstructions === instr && r.spec.modelSettings?.temperature === 0.7, shown(r));
        r = await round(
          ({ limits: l }) => ({ limits: { ...l, callersMayAddInstructions: !instr } }),
          () => lim.locator('#lim-temp').click(),
        );
        check('20 he switches it on again while she changes another limit: the range is back and her change is kept', clash(r) && r.spec.limits?.temperature?.min === 0 && r.spec.limits?.temperature?.max === 1 && r.spec.limits?.callersMayAddInstructions === !instr && r.spec.modelSettings?.temperature === 0.7, shown(r));
        r = await round(
          ({ limits: l }) => ({ limits: { ...l, callersMayAddInstructions: instr } }),
          async () => {
            await lim.getByTestId('agent-instructions-tab-trigger').click();
            await lim.getByTestId('agent-model-button').click();
            await lim.getByTestId('knob-temperature-reset').click();
            await lim.getByTestId('agent-model-done').click();
          },
        );
        check('20 he resets Temperature under Model while she changes a limit: the reset stays and her limit is kept', clash(r) && r.spec.modelSettings?.temperature === undefined && r.spec.limits?.callersMayAddInstructions === instr, shown(r));

        // The account picker on Tools draws one app at a time; the account named for the other app is set through the API.
        // Two apps of the team's own, each with a second account beside its default.
        const twoApps = [];
        for (const name of [`Letters ${RUN}`, `Ledger ${RUN}`]) {
          const send = async (path, body) => (await (await fetch(`http://127.0.0.1:${TOOLS_PORT}${path}`, { method: 'POST', headers: P, body: JSON.stringify(body) })).json()).data;
          const app = (await send('/v1/apps', { name, authKind: 'none' }))?.id;
          twoApps.push({ app, account: (await send(`/v1/apps/${app}/accounts`, { name: `South ${name}`, credentials: { baseUrl: 'https://south.example.test' } })) && `South ${name}` });
        }
        const [letters, ledger] = twoApps;
        await saveAgent(agents, J, desk.id, { accounts: { [ledger.app]: ledger.account } });
        await lim.goto(`${consoleUrl}/build/agents/${desk.id}/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const appList = lim.getByTestId('agent-accounts-app');
        await lim.getByTestId('agent-accounts-account').waitFor({ timeout: 120_000 });
        const held = async () => JSON.stringify(Object.entries((await deskSpec()).accounts ?? {}).sort());
        const both = JSON.stringify([letters, ledger].map((x) => [x.app, x.account]).sort());
        const ledgerOnly = JSON.stringify([[ledger.app, ledger.account]]);
        before = saves;
        await appList.click();
        await lim.getByTestId(`agent-accounts-app-option-${letters.app}`).click();
        // Longer than the wait after which a changed page saves by itself.
        await lim.waitForTimeout(5_000);
        check('20 choosing another app in the account picker saves nothing', saves === before && (await held()) === ledgerOnly && (await appList.innerText()).includes('Letters'), { saves, before, held: await held(), ledgerOnly });
        await saved(async () => {
          await lim.getByTestId('agent-accounts-account').click();
          await lim.getByTestId(`agent-accounts-account-${letters.account}`).click();
        });
        check("20 an account chosen for one app is saved beside the other app's", (await held()) === both, { held: await held(), both });
        await saved(async () => {
          await lim.getByTestId('agent-accounts-account').click();
          await lim.getByRole('option', { name: /^Default/ }).click();
        });
        check("20 one app put back on its default keeps the other app's account", (await held()) === ledgerOnly, { held: await held(), ledgerOnly });
        // With no app chosen the picker shows the account that is still named, not each app's default.
        before = saves;
        await appList.click();
        await lim.getByRole('option', { name: 'Each app’s default' }).click();
        const drawn = await lim.waitForFunction(() => document.querySelector('[data-testid="agent-accounts-app"]')?.textContent?.includes('Ledger'), null, { timeout: 15_000 }).then(() => true, () => false);
        await lim.waitForTimeout(5_000);
        check('20 choosing no app shows the account still named and saves nothing', drawn && saves === before && (await held()) === ledgerOnly, { drawn, saves, before, held: await held() });
      } catch (e) {
        check('20 the limits steps ran to their end', false, String(e).slice(0, 600));
      } finally {
        await lim.close();
      }

      // 17. The test panel shows the step tracker after a reply.
      // A live agent of the demo: the agent written above is a draft, and only a test chat reaches a draft.
      const plain = await made('/chat/threads', { agentId: 'ag_advisor', kbIds: [] });
      await (await fetch(`${agents}/chat/threads/${plain.id}/messages`, { method: 'POST', headers: { ...J, Accept: 'text/event-stream' }, body: JSON.stringify({ content: 'Freeze my account.' }) })).text();
      // The console reads a conversation on the thread routes (GET /v1/threads/{id}).
      await page.route(/\/(?:chat|v1)\/threads\/[^/?]+$/, async (route) => {
        if (route.request().method() !== 'GET') return route.continue();
        const res = await route.fetch();
        const body = await res.json();
        const t = body.data ?? body;
        const last = [...(t.messages ?? [])].reverse().find((m) => m.role === 'assistant');
        // An ordinary chat's reply carries a skill a reviewer's rejection ended in that reply, as the api script reads it.
        const rejected = { skillId: 'sk_freeze', version: 1, name: 'Freeze an account', ended: 'failed', atStep: 3, returns: {}, inReply: true, why: 'denied', check: null, meaning: null };
        const running = { skillId: skill.id, version: 1, name: skill.name, step: 2, stepsTotal: 4, stepText: 'Look the charge up', sub: null };
        if (last) last.skillRun = route.request().url().endsWith(`/${plain.id}`) ? { running: null, history: [rejected], holds: [] } : { running, history: [], holds: [] };
        return route.fulfill({ response: res, json: body.data ? { ...body, data: t } : t });
      });
      await page.getByTestId('test-agent-button').click();
      const box = page.getByRole('textbox', { name: 'Message' });
      await box.waitFor({ timeout: 60_000 });
      await box.fill('I do not recognise a charge on my card.');
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      await page.getByTestId('skill-tracker').waitFor({ timeout: 120_000 });
      check('17 the test panel shows which step the skill is on', /step 2 of 4/.test(await page.getByTestId('skill-tracker').innerText()), await page.getByTestId('skill-tracker').innerText());
      await shootBothWidths(page, AREA, 'uc-757-agent-admin', async () => {
        await page.waitForTimeout(800);
        await page.getByTestId('agent-test-panel').scrollIntoViewIfNeeded().catch(() => undefined);
      });
      await page.setViewportSize({ width: 1440, height: 1000 });
      // The chat view draws the same record: under the reply, the skill a reviewer's rejection ended reads as stopped.
      await page.goto(`${consoleUrl}/chat/${plain.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const ended = page.getByTestId('skill-ended');
      await ended.first().waitFor({ timeout: 120_000 }).catch(() => undefined);
      const line = (await ended.count()) ? await ended.first().innerText() : '';
      check(
        '17 the chat view shows a rejected write as the skill stopping, once',
        (await ended.count()) === 1 && (await ended.first().getAttribute('data-ended')) === 'failed' && /stopped at step 3: a reviewer rejected the action/.test(line) && (await page.getByTestId('skill-tracker').count()) === 0,
        line,
      );
      await shootBothWidths(page, AREA, 'uc-757-chat-ended-admin', async () => {});
      await page.setViewportSize({ width: 1440, height: 1000 });

      // 18. A reviewer reads both pages and cannot edit.
      const maya = await signIn(MAYA);
      await maya.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await maya.getByTestId('agent-brief').waitFor({ timeout: 120_000 });
      await maya.getByTestId('read-only-notice').waitFor({ timeout: 60_000 });
      check('18 a reviewer sees the agent page as view only, with no Edit as plain text link', (await maya.getByTestId('agent-prompt-mode').count()) === 0);
      // What the agent uses is a line of links under the brief; model and limits are on the Settings tab.
      const sheet = await maya.getByTestId('agent-uses-link').waitFor({ timeout: 30_000 }).then(() => true, () => false);
      await maya.getByTestId('agent-settings-tab-trigger').click();
      const limits = await maya.getByTestId('agent-model-limits').waitFor({ timeout: 15_000 }).then(() => true, () => false);
      check('18 a reviewer can open what the agent uses and its model and limits, with the fields off', sheet && limits && (await maya.locator('#ag-thinking').isDisabled()), { sheet, limits });
      await shootBothWidths(maya, AREA, 'uc-757-agent-member', async () => {});
      await maya.goto(`${consoleUrl}/build/skills/${skill.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await maya.getByTestId('rich-text').waitFor({ timeout: 120_000 });
      await shootBothWidths(maya, AREA, 'uc-757-skill-member', async () => {});

      // 28. An agent whose brief was saved before sections opens as it was: no added section, and View prompt reads
      // what the service writes. James then adds Tone from the Add section menu and a section of his own,
      // and View prompt shows both in their places with Never last. Maya, who cannot edit, reads the
      // sections with no control to add or remove one. What the page is asked for beyond the design's words: each added
      // section is a group named by its title, as the fixed fields are; Add custom section is a button in the brief or
      // an item of the Add section menu; its name field is labelled Section name and Enter confirms it; each remove
      // control's name starts with Remove.
      const tried = (p) => p.then(() => true, () => false);
      const MENU = ['Personality', 'Tone', 'Environment', 'Context', 'Tool use', 'Error handling', 'Escalation wording'];
      const briefOf = (p) => p.getByTestId('agent-brief');
      const sectionOf = (p, name) => briefOf(p).getByRole('group', { name, exact: true });
      const addSection = (p) => briefOf(p).getByRole('button', { name: 'Add section' });
      const removes = (p) => briefOf(p).getByRole('button', { name: /^Remove\b/ });
      // An item of the Add section menu: an option whose name starts with the section's label, its example after it.
      const menuItem = (p, label) => p.getByRole('option', { name: new RegExp(`^${label}\\b`) }).or(p.getByRole('menuitem', { name: label, exact: true })).first();
      const promptShown = async (p) => {
        await p.getByTestId('agent-view-prompt').click({ timeout: 10_000 }).catch(() => undefined);
        // The dialog draws a skeleton until the prompt is read.
        await p.getByTestId('agent-prompt-text').filter({ hasText: '# Who you are' }).waitFor({ timeout: 15_000 }).catch(() => undefined);
        const text = await p.getByTestId('agent-prompt-text').innerText({ timeout: 5_000 }).catch(() => '');
        await p.keyboard.press('Escape');
        return text.trim();
      };
      const NEVER_RULE = 'Promise a refund before the review';
      const sectioned = await made('/v1/agents', { name: `Sections desk ${RUN}`, role: 'Helps cardholders with disputes' });
      await made(`/v1/agents/${sectioned.id}/spec`, await specBody(agents, J, sectioned.id, { brief: { purpose: 'Help cardholders dispute a charge.', howToAnswer: 'Keep answers short.', handOff: ['The cardholder asks for a person.'], never: [NEVER_RULE] } }), 'PUT');
      const servedPrompt = async () => ((await (await fetch(`${agents}/v1/agents/${sectioned.id}/prompt`, { headers: J })).json()).data?.text ?? '').trim();
      await page.setViewportSize({ width: 1440, height: 1000 });
      await page.goto(`${consoleUrl}/build/agents/${sectioned.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await brief.waitFor({ timeout: 120_000 });
      await page.getByTestId('agent-uses-link').waitFor({ timeout: 60_000 });
      await sectionOf(page, 'How to answer').waitFor({ timeout: 60_000 }).catch(() => undefined);
      const before = { added: (await Promise.all(MENU.map((n) => sectionOf(page, n).count()))).reduce((a, b) => a + b, 0), prompt: await promptShown(page), served: await servedPrompt() };
      check('28 a brief saved before sections opens with none added, and View prompt reads as the service writes it', before.added === 0 && before.prompt.length > 0 && before.prompt === before.served && !/^# Tone$/m.test(before.prompt), before);

      const sectionsSaved = armed(page.waitForResponse(async (r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${sectioned.id}/spec` && r.ok() && ((await r.json().catch(() => ({}))).data?.spec?.brief?.sections ?? []).filter((x) => x.text && !FIXED_KINDS.includes(x.kind)).length === 2, { timeout: 30_000 }));
      const write = async (name, text) => {
        const group = sectionOf(page, name);
        if (!(await tried(group.waitFor({ timeout: 10_000 })))) return false;
        // The section's own text box: the group's middle can fall on its heading, which takes no cursor.
        await group.getByTestId('rich-text').click({ timeout: 5_000 }).catch(() => group.click({ timeout: 5_000 }).catch(() => undefined));
        await page.keyboard.insertText(text);
        return true;
      };
      await addSection(page).click({ timeout: 10_000 }).catch(() => undefined);
      await menuItem(page, 'Tone').click({ timeout: 10_000 }).catch(() => undefined);
      const toneDrawn = await write('Tone', 'Calm and plain.');
      // The brief is read-only while a save is in flight.
      if (toneDrawn) await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 }).catch(() => undefined);
      const ownButton = briefOf(page).getByRole('button', { name: 'Add custom section' });
      if (await ownButton.count()) await ownButton.click({ timeout: 10_000 }).catch(() => undefined);
      else {
        await addSection(page).click({ timeout: 10_000 }).catch(() => undefined);
        await menuItem(page, 'Add custom section').click({ timeout: 10_000 }).catch(() => undefined);
      }
      const named = await tried(page.getByLabel('Section name').fill('Refund wording', { timeout: 10_000 }));
      if (named) await page.keyboard.press('Enter');
      const ownDrawn = named && (await write('Refund wording', 'Say refund, never reimbursement.'));
      const storedSections = (await (await sectionsSaved.catch(() => null))?.json().catch(() => ({})))?.data?.spec?.brief?.sections?.filter((x) => !FIXED_KINDS.includes(x.kind)) ?? null;
      const controls = { add: await addSection(page).count(), remove: await removes(page).count() };
      check(
        '28 a builder adds Tone and a section of his own, and both save with their kind and title',
        toneDrawn && ownDrawn && (storedSections ?? []).map((x) => [x.kind, x.heading, x.text].join('|')).join(';') === 'tone|Tone|Calm and plain.;custom|Refund wording|Say refund, never reimbursement.' && controls.add === 1 && controls.remove >= 2,
        { toneDrawn, named, ownDrawn, storedSections, controls },
      );
      const withSections = await promptShown(page);
      const places = ['# Tone', '# How to answer', '# Refund wording', '# Hand off when', '# Never'].map((h) => withSections.split('\n').indexOf(h));
      check('28 View prompt shows Tone before How to answer, his section after it, and Never last', places.every((at, i) => at >= 0 && (i === 0 || at > places[i - 1])) && withSections.endsWith(NEVER_RULE), { places, tail: withSections.slice(-120) });
      await page.setViewportSize({ width: 390, height: 844 });
      const narrow = { tone: await tried(sectionOf(page, 'Tone').waitFor({ timeout: 10_000 })), add: await addSection(page).isVisible().catch(() => false), wide: await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth) };
      check('28 at 390 wide the added sections and Add section are drawn and the page does not scroll sideways', narrow.tone && narrow.add && narrow.wide <= 1, narrow);
      await shootBothWidths(page, AREA, 'uc-757-agent-sections-admin', async () => {
        await sectionOf(page, 'Tone').scrollIntoViewIfNeeded({ timeout: 2_000 }).catch(() => undefined);
      });
      await page.setViewportSize({ width: 1440, height: 1000 });
      await maya.setViewportSize({ width: 1440, height: 1000 });
      await maya.goto(`${consoleUrl}/build/agents/${sectioned.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await maya.getByTestId('agent-brief').waitFor({ timeout: 120_000 });
      await maya.getByTestId('read-only-notice').waitFor({ timeout: 60_000 }).catch(() => undefined);
      // A section's group is drawn before its text: read the text only once it is there, or the read races the render.
      await Promise.all([
        sectionOf(maya, 'Tone').getByText('Calm and plain.').waitFor({ timeout: 30_000 }).catch(() => undefined),
        sectionOf(maya, 'Refund wording').getByText('Say refund').waitFor({ timeout: 30_000 }).catch(() => undefined),
      ]);
      const read = { tone: await sectionOf(maya, 'Tone').innerText({ timeout: 10_000 }).catch(() => ''), own: await sectionOf(maya, 'Refund wording').innerText({ timeout: 10_000 }).catch(() => ''), add: await addSection(maya).count(), remove: await removes(maya).count() };
      check('28 a person who cannot edit reads the sections with no control to add or remove one', /Calm and plain\./.test(read.tone) && /Say refund/.test(read.own) && read.add === 0 && read.remove === 0, read);
      await shootBothWidths(maya, AREA, 'uc-757-agent-sections-member', async () => {
        await sectionOf(maya, 'Tone').scrollIntoViewIfNeeded({ timeout: 2_000 }).catch(() => undefined);
      });
      await maya.setViewportSize({ width: 1440, height: 1000 });

      // 32. The list of sections is the workspace's. Priya (admin) adds Compliance notes on Settings > Agent
      // instructions; the list then places it before Tone and renames Tone to Voice; James adds it to an agent from
      // Add section and View prompt shows it in that place with Never last; the agent of step 28, saved before the
      // change, shows the prompt it had; a viewer reads the settings page with no control to change it; Reset to
      // default brings the first list back. What the page is asked for beyond the design's words: it is served at
      // /settings/agent-instructions under a heading named Agent instructions; its Add section button opens a field
      // labelled Section name that Enter confirms (a Save button, if the page has one, sends it); Reset to default is
      // a button, and a dialog that asks first has a button whose name starts with Reset.
      // TODO manual: moving a section with the page's own control. The move is saved through the list's route here,
      // which is the save that control sends.
      const LIST = `${agents}/v1/agent-instruction-sections`;
      const VIEWER = 'r.menon@harborpine.example';
      const P = as(await tokenFor(PRIYA));
      const listNow = async () => (await (await fetch(LIST, { headers: P })).json().catch(() => ({}))).data ?? {};
      const inOrder = (list) => [...(list.sections ?? [])].sort((a, b) => a.order - b.order);
      const complianceIn = (list) => (list.sections ?? []).find((x) => x.label === 'Compliance notes');
      const firstList = await listNow();
      const settingsLog = [];
      // These pages keep their own log, so a fault on the settings page fails this step and not step 19.
      const signInApart = async (email) => {
        const p = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
        p.on('pageerror', (e) => settingsLog.push(`${email.split('@')[0]}: ${e.message}`));
        p.on('response', (r) => r.status() >= 400 && r.status() !== 401 && settingsLog.push(`${email.split('@')[0]}: ${r.status()} ${r.request().method()} ${r.url()}`));
        await p.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await p.getByLabel('Email').fill(email);
        await p.getByLabel('Password').fill(PASSWORD);
        await p.getByRole('button', { name: /^Sign in/ }).first().click();
        await p.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
        return p;
      };
      const openSettings = async (p) => {
        await p.goto(`${consoleUrl}/settings/agent-instructions`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        return tried(p.getByRole('heading', { name: 'Agent instructions' }).first().waitFor({ timeout: 60_000 }));
      };
      const listControls = async (p) => ({ add: await p.getByRole('button', { name: 'Add section' }).count(), reset: await p.getByRole('button', { name: 'Reset to default' }).count() });
      const sideways = (p) => p.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      const oldPrompt = await servedPrompt();
      try {
        const priya = await signInApart(PRIYA);
        const opened = await openSettings(priya);
        const listSaved = armed(priya.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === LIST && r.ok(), { timeout: 30_000 }));
        await priya.getByRole('button', { name: 'Add section' }).click({ timeout: 10_000 }).catch(() => undefined);
        const typed = await tried(priya.getByLabel('Section name').fill('Compliance notes', { timeout: 10_000 }));
        if (typed) await priya.keyboard.press('Enter');
        await priya.getByRole('button', { name: 'Save', exact: true }).click({ timeout: 2_000 }).catch(() => undefined);
        await listSaved.catch(() => undefined);
        const added = complianceIn(await listNow()) ?? {};
        check('32 an admin adds Compliance notes on Settings > Agent instructions, and the workspace list holds it as a menu section', opened && typed && Boolean(added.id) && added.kind === 'menu', { opened, typed, added });

        // The list now puts Compliance notes before Tone and names Tone Voice; a list that only appends fails the order below.
        const others = inOrder(await listNow()).filter((x) => x.label !== 'Compliance notes').map((x) => (x.id === 'tone' ? { ...x, label: 'Voice' } : x));
        const at = Math.max(0, others.findIndex((x) => x.id === 'tone'));
        const placed = [...others.slice(0, at), added, ...others.slice(at)].map((x, n) => ({ ...x, order: n }));
        const moved = await fetch(LIST, { method: 'PUT', headers: P, body: JSON.stringify({ ...firstList, sections: placed }) });
        const noted = await made('/v1/agents', { name: `Compliance desk ${RUN}`, role: 'Helps cardholders with disputes' });
        const notedSave = await fetch(`${agents}/v1/agents/${noted.id}/spec`, { method: 'PUT', headers: J, body: JSON.stringify(await specBody(agents, J, noted.id, { brief: { purpose: 'Help cardholders dispute a charge.', howToAnswer: 'Keep answers short.', handOff: ['The cardholder asks for a person.'], never: [NEVER_RULE], sections: [{ kind: 'tone', text: 'Calm and plain.' }] } })) });
        await page.goto(`${consoleUrl}/build/agents/${noted.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await brief.waitFor({ timeout: 120_000 });
        await sectionOf(page, 'How to answer').waitFor({ timeout: 60_000 }).catch(() => undefined);
        await addSection(page).click({ timeout: 10_000 }).catch(() => undefined);
        // The menu can open on the browser's saved copy of the list: read the groups once the added section is in it.
        await menuItem(page, 'Compliance notes').waitFor({ timeout: 30_000 }).catch(() => undefined);
        await menuItem(page, 'Add custom section').waitFor({ timeout: 10_000 }).catch(() => undefined);
        const ownGroups = [];
        for (const group of await page.getByRole('listbox').getByRole('group', { name: 'Your sections', exact: true }).all())
          ownGroups.push((await group.getByRole('option').allInnerTexts()).map((t) => t.trim().split('\n')[0].trim()));
        check(
          '32 Add section shows one Your sections group, holding the added section and Add custom section',
          ownGroups.length === 1 && ['Compliance notes', 'Add custom section'].every((label) => ownGroups[0].includes(label)),
          { ownGroups },
        );
        const notedSaved = armed(page.waitForResponse(async (r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${noted.id}/spec` && r.ok() && ((await r.json().catch(() => ({}))).data?.spec?.brief?.sections ?? []).some((x) => x.heading === 'Compliance notes' && x.text), { timeout: 30_000 }));
        await menuItem(page, 'Compliance notes').click({ timeout: 10_000 }).catch(() => undefined);
        const drawn = await write('Compliance notes', 'Say the call is recorded.');
        const stored = Boolean(await notedSaved.catch(() => null));
        const notedPrompt = await promptShown(page);
        const order = ['# Compliance notes', '# Voice', '# How to answer', '# Hand off when', '# Never'].map((h) => notedPrompt.split('\n').indexOf(h));
        check(
          '32 a builder adds Compliance notes from Add section, and View prompt shows it where the list puts it, before the renamed Tone, with Never last',
          moved.status === 200 && notedSave.ok && drawn && stored && order.every((n, i) => n >= 0 && (i === 0 || n > order[i - 1])) && notedPrompt.endsWith(NEVER_RULE),
          { moved: moved.status, notedSave: notedSave.status, drawn, stored, order, tail: notedPrompt.slice(-120) },
        );
        await page.goto(`${consoleUrl}/build/agents/${sectioned.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await brief.waitFor({ timeout: 120_000 });
        await sectionOf(page, 'How to answer').waitFor({ timeout: 60_000 }).catch(() => undefined);
        const oldShown = await promptShown(page);
        check('32 the agent saved before the list changed shows the prompt it had, Tone under its first name', moved.status === 200 && oldShown.length > 0 && oldShown === oldPrompt && /^# Tone$/m.test(oldShown) && !/^# Voice$/m.test(oldShown), { same: oldShown === oldPrompt, head: oldShown.slice(0, 160) });

        const viewer = await signInApart(VIEWER);
        const viewerOpened = await openSettings(viewer);
        const reads = { row: await tried(viewer.getByText('Compliance notes', { exact: true }).first().waitFor({ timeout: 30_000 })), ...(await listControls(viewer)) };
        const admin = await listControls(priya);
        check('32 a viewer reads the list on the settings page with no Add section and no Reset to default, which the admin has', viewerOpened && reads.row && reads.add === 0 && reads.reset === 0 && admin.add === 1 && admin.reset === 1, { viewerOpened, reads, admin });
        const wide = {};
        for (const [who, p] of [['admin', priya], ['member', viewer]]) {
          await p.setViewportSize({ width: 390, height: 844 });
          wide[who] = { row: await p.getByText('Compliance notes', { exact: true }).first().isVisible().catch(() => false), sideways: await sideways(p) };
          await shootBothWidths(p, AREA, `uc-757-agent-instruction-sections-${who}`, async () => undefined);
          await p.setViewportSize({ width: 1440, height: 1000 });
        }
        check('32 at 390 wide the settings page draws the list for both people and does not scroll sideways', Object.values(wide).every((w) => w.row && w.sideways <= 1), wide);

        const listReset = armed(priya.waitForResponse((r) => r.request().method() === 'DELETE' && r.url() === LIST && r.ok(), { timeout: 30_000 }));
        await priya.getByRole('button', { name: 'Reset to default' }).click({ timeout: 10_000 }).catch(() => undefined);
        await priya.getByRole('alertdialog').getByRole('button', { name: /^Reset/ }).click({ timeout: 3_000 }).catch(() => undefined);
        const resetSent = Boolean(await listReset.catch(() => null));
        const lastList = await listNow();
        check('32 Reset to default on the settings page brings the first list back', resetSent && (firstList.sections ?? []).length > 0 && JSON.stringify(inOrder(lastList)) === JSON.stringify(inOrder(firstList)), { resetSent, compliance: complianceIn(lastList) ?? null, sections: (lastList.sections ?? []).length });
        check('32 the settings pages log no page errors and no refused requests', settingsLog.length === 0, settingsLog);
      } finally {
        // The later steps read the default list whatever this one did.
        await fetch(LIST, { method: 'DELETE', headers: P }).catch(() => undefined);
      }

      // 33. Add section is a searchable menu in groups, and a preset is ordinary text. On an agent with no sections
      // James opens Add section, reads the groups, searches, picks Tone and presses its Warm preset; he types into the
      // sentence it wrote, and View prompt shows the result under Tone. What the page is asked for beyond the design's
      // words: the menu's search field has a placeholder that starts with Search; each group is a group named by its
      // heading holding options; an option's name starts with the section's label and its text holds the section's
      // example line; a preset is a button or a radio named by its label inside the section's group.
      const GROUPS = { 'Voice and style': ['Personality', 'Tone'], Context: ['Environment', 'Context'], Behaviour: ['Tool use', 'Error handling', 'Escalation wording'] };
      const toneItem = ((await listNow()).sections ?? []).find((x) => x.id === 'tone') ?? {};
      const warm = (toneItem.presets ?? []).find((x) => x.label === 'Warm') ?? {};
      const preset = await made('/v1/agents', { name: `Preset desk ${RUN}`, role: 'Helps cardholders with disputes' });
      await made(`/v1/agents/${preset.id}/spec`, await specBody(agents, J, preset.id, { brief: { purpose: 'Help cardholders dispute a charge.', howToAnswer: 'Keep answers short.', handOff: ['The cardholder asks for a person.'], never: [NEVER_RULE] } }), 'PUT');
      await page.setViewportSize({ width: 1440, height: 1000 });
      // The browser keeps its last copy of the section list, which can still be the one step 32 changed.
      const freshList = armed(page.waitForResponse((r) => r.request().method() === 'GET' && r.url() === LIST && r.ok(), { timeout: 30_000 }));
      await page.goto(`${consoleUrl}/build/agents/${preset.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await brief.waitFor({ timeout: 120_000 }).catch(() => undefined);
      await sectionOf(page, 'How to answer').waitFor({ timeout: 60_000 }).catch(() => undefined);
      await freshList.catch(() => undefined);
      await addSection(page).click({ timeout: 10_000 }).catch(() => undefined);
      const search = page.getByPlaceholder(/^Search/);
      const options = page.getByRole('listbox').getByRole('option');
      const firstLines = async (loc) => (await loc.allInnerTexts().catch(() => [])).map((t) => t.trim().split('\n')[0].trim());
      const menuDrawn = await tried(search.waitFor({ timeout: 10_000 }));
      await menuItem(page, 'Tone').waitFor({ timeout: 30_000 }).catch(() => undefined);
      const grouped = {};
      for (const name of Object.keys(GROUPS)) grouped[name] = await firstLines(page.getByRole('listbox').getByRole('group', { name, exact: true }).getByRole('option'));
      const toneText = await menuItem(page, 'Tone').innerText({ timeout: 5_000 }).catch(() => '');
      check(
        '33 Add section opens a menu with a search field and the sections under Voice and style, Context and Behaviour, each with its example line',
        menuDrawn && JSON.stringify(grouped) === JSON.stringify(GROUPS) && Boolean(toneItem.example) && toneText.includes(toneItem.example ?? '\u0000'),
        { menuDrawn, grouped, example: toneItem.example ?? null, toneText },
      );
      await search.fill('tone', { timeout: 5_000 }).catch(() => undefined);
      const found = await firstLines(options);
      await search.fill('zzqxv', { timeout: 5_000 }).catch(() => undefined);
      const none = menuDrawn ? await options.count() : -1;
      await search.fill('', { timeout: 5_000 }).catch(() => undefined);
      check('33 typing in the search field lists Tone first, and a word no section has lists none', found[0] === 'Tone' && found.length < 7 && none === 0, { found, none });

      const MARK = '(first names)';
      const toneOf = (body) => (body?.data?.spec?.brief?.sections ?? []).find((x) => x.kind === 'tone')?.text ?? '';
      const presetSaved = armed(page.waitForResponse(async (r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${preset.id}/spec` && r.ok() && toneOf(await r.json().catch(() => ({}))).includes(MARK), { timeout: 30_000 }));
      await menuItem(page, 'Tone').click({ timeout: 10_000 }).catch(() => undefined);
      const toneGroup = sectionOf(page, 'Tone');
      const chip = toneGroup.getByRole('radio', { name: 'Warm', exact: true }).or(toneGroup.getByRole('button', { name: 'Warm', exact: true })).first();
      const pressed = await tried(chip.click({ timeout: 10_000 }));
      const filled = Boolean(warm.text) && (await tried(toneGroup.getByText(warm.text ?? '\u0000').first().waitFor({ timeout: 10_000 })));
      // The brief is read-only while a save is in flight.
      if (filled) await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 }).catch(() => undefined);
      const typedInto = filled && (await write('Tone', MARK));
      const storedTone = toneOf(await (await presetSaved.catch(() => null))?.json().catch(() => ({})));
      await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 }).catch(() => undefined);
      check(
        '33 pressing Warm on Tone writes its sentence as text he types into, and the sentence with his words is what saves',
        pressed && filled && typedInto && storedTone.includes(MARK) && storedTone.replace(MARK, '').trim() === (warm.text ?? '').trim(),
        { pressed, filled, typedInto, warm: warm.text ?? null, storedTone },
      );
      const presetPrompt = storedTone ? await promptShown(page) : '';
      check('33 View prompt shows the edited sentence under Tone', storedTone.length > 0 && presetPrompt.includes(`# Tone\n${storedTone}`), { tone: presetPrompt.split('# Tone')[1]?.slice(0, 200) ?? null });

      // 34. Connectors is on the test panel from the start. James opens an agent he has never tested: the panel has no
      // test yet and already shows Connectors; pressing it makes the test chat and opens the list. Non-vacuous: the
      // button is looked for before any message is sent, and a panel that makes a chat as it opens fails the count.
      const tall = Array.from({ length: 60 }, (_, n) => `Rule ${n + 1}: keep the answer short.`).join('\n');
      const panelDesk = await made('/v1/agents', { name: `Panel desk ${RUN}`, role: 'Helps cardholders with disputes' });
      await made(`/v1/agents/${panelDesk.id}/spec`, await specBody(agents, J, panelDesk.id, { brief: { purpose: 'Help cardholders dispute a charge.', howToAnswer: tall, handOff: ['The cardholder asks for a person.'], never: [NEVER_RULE] } }), 'PUT');
      const testsMade = [];
      const onRequest = (r) => {
        // A chat starts on the thread routes: POST /v1/threads with the chat's fields under `chat`.
        if (r.method() === 'POST' && r.url() === `${agents}/v1/threads`) testsMade.push(r.postDataJSON()?.chat ?? {});
      };
      page.on('request', onRequest);
      await page.setViewportSize({ width: 1440, height: 1000 });
      await page.goto(`${consoleUrl}/build/agents/${panelDesk.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const panel = page.getByTestId('agent-test-panel');
      await panel.waitFor({ timeout: 120_000 }).catch(() => undefined);
      await brief.waitFor({ timeout: 120_000 }).catch(() => undefined);
      const connectors = panel.getByTestId('connectors-picker');
      const shownAtStart = await tried(connectors.waitFor({ timeout: 15_000 }));
      check(
        '34 a test panel with no test yet shows Connectors, and no test chat has been made',
        shownAtStart && testsMade.length === 0 && (await panel.getByTestId('new-test').count()) === 0,
        { shownAtStart, testsMade: testsMade.length, newTest: await panel.getByTestId('new-test').count() },
      );
      const threadMade = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url() === `${agents}/v1/threads`, { timeout: 30_000 }));
      if (shownAtStart) await connectors.click({ timeout: 10_000 }).catch(() => undefined);
      const madeThread = shownAtStart ? ((await (await threadMade.catch(() => null))?.json().catch(() => ({})))?.data ?? {}) : {};
      const listOpen = await tried(page.getByTestId('connectors-picker-list').waitFor({ timeout: 15_000 }));
      const threadRead = madeThread.id ? (await fetch(`${agents}/v1/threads/${madeThread.id}`, { headers: J })).status : 0;
      check(
        '34 pressing Connectors makes one test chat for this agent and opens the list',
        listOpen && threadRead === 200 && testsMade.length === 1 && testsMade[0].agentId === panelDesk.id && testsMade[0].test === true,
        { listOpen, threadRead, testsMade },
      );
      page.off('request', onRequest);
      await page.keyboard.press('Escape').catch(() => undefined);

      // 35. At 1440 the test panel is as tall as the room under the header and stays there while the settings beside it
      // scroll; at 390 it is in the page's flow, as before. Room below the panel is the page's own padding, taken as at
      // most 32px; the Connectors row is the composer's last, taken as within 48px of the panel's end. Non-vacuous: the
      // settings must move more than 100px for the 1440 check to count, and at 390 the panel must move as far as they do.
      const placed = () =>
        page.evaluate(() => {
          const el = document.querySelector('[data-testid="agent-test-panel"]');
          const r = el.getBoundingClientRect();
          const b = document.querySelector('[data-testid="agent-brief"]').getBoundingClientRect();
          const foot = el.querySelector('[data-testid="connectors-picker"]')?.getBoundingClientRect();
          const over = document.elementFromPoint(r.left + r.width / 2, r.top + 2);
          return { top: Math.round(r.top), bottom: Math.round(r.bottom), below: Math.round(window.innerHeight - r.bottom), underComposer: foot ? Math.round(r.bottom - foot.bottom) : -1, brief: Math.round(b.top), uncovered: !!over && el.contains(over) };
        });
      const wheelOver = async (locator, dy) => {
        const at = await locator.boundingBox();
        if (at) await page.mouse.move(at.x + Math.min(at.width / 2, 200), Math.max(at.y, 0) + 40);
        const was = await page.evaluate(() => document.querySelector('[data-testid="agent-brief"]').getBoundingClientRect().top).catch(() => 0);
        await page.mouse.wheel(0, dy);
        // The wheel is applied a frame later: wait for the settings to have moved, or for 5 seconds when they cannot.
        await page.waitForFunction((y) => document.querySelector('[data-testid="agent-brief"]').getBoundingClientRect().top !== y, was, { timeout: 5_000 }).catch(() => undefined);
      };
      // A scroll settles over several frames, so the place is read frame by frame until it meets `met` on two frames
      // running, for at most 10 seconds; the last reading is returned either way, so a panel that never gets there
      // fails the check on what was last seen.
      const settled = async (met) => {
        const until = Date.now() + 10_000;
        let last = await placed().catch(() => ({}));
        let held = 0;
        while (Date.now() < until) {
          held = met(last) ? held + 1 : 0;
          if (held >= 2) break;
          await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => done(null)))).catch(() => undefined);
          last = await placed().catch(() => ({}));
        }
        return last;
      };
      const atRest = await placed().catch(() => ({}));
      check(
        '35 at 1440 the test panel reaches the end of the page, with no room under the composer',
        atRest.below >= 0 && atRest.below <= 32 && atRest.underComposer >= 0 && atRest.underComposer <= 48,
        atRest,
      );
      await wheelOver(brief, 900);
      // Fails when the settings cannot scroll 100px, or the panel leaves with them, is cut off or is covered.
      const stuck = (at) => atRest.brief - at.brief > 100 && at.top >= 0 && at.top <= atRest.top && at.below >= 0 && at.below <= 32 && at.uncovered === true;
      const scrolled = await settled(stuck);
      check('35 at 1440 the test panel stays in view, whole and uncovered, while the settings scroll past it', stuck(scrolled), { atRest, scrolled });
      await page.screenshot({ path: evidenceDir('media', AREA, 'uc-757-test-panel-scrolled-admin-1440.png') });
      await page.setViewportSize({ width: 390, height: 844 });
      // The narrow layout lands over a few frames after the resize, so the panel is brought into view and read once it
      // has stopped moving there, asking again if the first scroll ran against the wide layout.
      const inView = (at) => at.top >= 0 && at.top < 844;
      let narrowBefore = {};
      for (let i = 0; i < 3 && !inView(narrowBefore); i++) {
        await panel.scrollIntoViewIfNeeded().catch(() => undefined);
        narrowBefore = await settled(inView);
      }
      await wheelOver(panel, -300);
      // Fails when the page cannot scroll 50px, or the panel stays put (sticky) while the settings move.
      const flowed = (at) => at.brief - narrowBefore.brief > 50 && Math.abs(at.top - narrowBefore.top - (at.brief - narrowBefore.brief)) <= 2 && narrowBefore.top > narrowBefore.brief;
      const narrowAfter = await settled(flowed);
      check('35 at 390 the test panel is in the flow under the settings and scrolls with them', flowed(narrowAfter), { narrowBefore, narrowAfter });
      await page.screenshot({ path: evidenceDir('media', AREA, 'uc-757-test-panel-admin-390.png') });
      await page.setViewportSize({ width: 1440, height: 1000 });

      // 23. Pages reached by the sidebar's links, not by loading their URL: a client navigation keeps the shell mounted,
      // and the walks saw update loops only that way, at both widths.
      const viaSidebar = async (p, href) => {
        const link = p.locator(`[data-sidebar="sidebar"] a[href="${href}"]`).first();
        if (!(await link.isVisible())) await p.getByRole('button', { name: /toggle sidebar/i }).first().click();
        await link.click();
        // Unsaved text asks first; the walk leaves it.
        const leave = p.getByTestId('leave-guard-discard');
        await leave.waitFor({ timeout: 2_000 }).then(() => leave.click(), () => undefined);
        await p.waitForURL((u) => u.pathname === href, { timeout: 60_000 });
        await p.waitForTimeout(1500);
      };
      const seen = errors.length;
      for (const [who, p] of [['james', page], ['maya', maya]]) {
        for (const width of [1440, 390]) {
          await p.setViewportSize({ width, height: width === 1440 ? 1000 : 844 });
          await viaSidebar(p, '/build/workflows');
          const flow = p.locator('main a[href^="/build/workflows/definitions/"]').first();
          if (await flow.count()) {
            await flow.dispatchEvent('click');
            await p.waitForURL((u) => /^\/build\/workflows\/[^/]+/.test(u.pathname), { timeout: 60_000 });
            await p.waitForTimeout(2000);
          }
          await viaSidebar(p, '/build/skills');
          // The row's link lies under its label; a click event on the link is the row click a person makes.
          await p.locator(`main a[href="/build/skills/${skill.id}"]`).first().dispatchEvent('click');
          await p.getByTestId('rich-text').waitFor({ timeout: 60_000 });
          if (who === 'james') {
            await p.getByTestId('rich-text').click();
            await p.keyboard.press('ControlOrMeta+End');
            await p.keyboard.type(' Then say goodbye with @', { delay: 20 });
            await p.getByTestId('caret-menu').getByRole('option').first().waitFor({ timeout: 60_000 });
            await p.keyboard.press('Enter');
            // The walks typed, then resized to the other width with the text unsaved.
            await p.setViewportSize(width === 1440 ? { width: 390, height: 844 } : { width: 1440, height: 1000 });
            await p.waitForTimeout(1000);
            await p.setViewportSize({ width, height: width === 1440 ? 1000 : 844 });
            await p.waitForTimeout(1000);
          }
          await viaSidebar(p, '/work/tasks');
        }
        await p.setViewportSize({ width: 1440, height: 1000 });
      }
      // 36. A skill with parts is split into one skill per part on the page, for a builder at both widths; a reviewer, who
      // may not create skills, sees the parts and no Split skills button.
      const partOf = (tag, n, name) => ({ slug: `part-${tag}-${n}-${RUN}`, name: `${name} ${tag} ${RUN}`, useWhen: `Use it for ${name.toLowerCase()}.`, instructions: `Say what ${name.toLowerCase()} means here.`, inputs: [], toolIds: [] });
      const splits = [];
      for (const width of [1440, 390]) {
        const parted = await made('/v1/skills', { name: `Disputes in parts ${width} ${RUN}`, ownerTeam: 'team_ops', useWhen: 'The cardholder asks about a dispute.', instructions: 'Pick the part that fits.', parts: [partOf(width, 1, 'Charge look-up'), partOf(width, 2, 'Dispute timing')] });
        await page.setViewportSize({ width, height: width === 1440 ? 1000 : 844 });
        await page.goto(`${consoleUrl}/build/skills/${parted.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('skill-parts').waitFor({ timeout: 60_000 });
        await page.getByTestId('skill-parts-split').click();
        const text = await page.getByTestId('skill-parts-made').innerText({ timeout: 60_000 }).catch(() => '');
        const sideways = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
        await maya.setViewportSize({ width, height: width === 1440 ? 1000 : 844 });
        await maya.goto(`${consoleUrl}/build/skills/${parted.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await maya.getByTestId('skill-parts').waitFor({ timeout: 60_000 });
        splits.push({ width, text, sideways, reviewerSees: await maya.getByTestId('skill-parts-split').count() });
      }
      await page.setViewportSize({ width: 1440, height: 1000 });
      await maya.setViewportSize({ width: 1440, height: 1000 });
      check(
        '36 Split skills makes one skill per part at 1440 and 390, naming them, with no sideways scroll; a reviewer sees no Split skills',
        splits.every((x) => /Made 2 skills/.test(x.text) && x.text.includes(`Charge look-up ${x.width} ${RUN}`) && !x.sideways && x.reviewerSees === 0),
        splits,
      );
      // 37. The editor's button bar, its insert dialog and its Markdown view, at 1440 and 390, and what an edit leaves alone:
      // a table, an image, a link definition, a task list and the blank lines between blocks keep their bytes.
      {
      const WIDE = ['# Plan', '', 'First step.', '', '', '', 'Second step.', '', '| a | b |', '|---|---|', '| 1 | 2 |', '', '![diagram](https://example.com/d.png)', '', '[policy]: https://example.com/policy "Policy"', '', 'See [policy].', '', '- [ ] check the id', '- [x] ask the cardholder', '', 'Last step.'].join('\n');
      const wideSkill = await made('/v1/skills', { name: `Editor walk ${RUN}`, ownerTeam: 'team_ops', useWhen: 'Never, it is a walk.', instructions: WIDE });
      await page.goto(`${consoleUrl}/build/skills/${wideSkill.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await doc.waitFor({ timeout: 120_000 });
      await lineOf('First step.').waitFor({ timeout: 60_000 });
      const bar = ['rte-bold', 'rte-heading', 'rte-bullets', 'rte-numbers', 'rte-indent', 'rte-outdent', 'rte-insert-tool', 'rte-insert-knowledge', 'rte-insert-skill', 'rte-insert-path', 'rte-view-formatted', 'rte-view-markdown'];
      const onBar = await Promise.all(bar.map((id) => page.getByTestId(id).isVisible()));
      check('37 the button bar shows formatting, indent, the four inserts and the two views', onBar.every(Boolean), Object.fromEntries(bar.map((id, i) => [id, onBar[i]])));
      const savedText = () => page.getByTestId('rte-markdown').inputValue();
      await showView(page, 'markdown');
      const opened = await savedText();
      await showView(page, 'formatted');
      check('37 the Markdown view shows the saved text as it is, and back again changes nothing', opened === WIDE, opened);
      await caretAtLineEnd(page, 'First step.');
      await page.keyboard.type('xxxxx', { delay: 40 });
      await showView(page, 'markdown');
      const typed = await savedText();
      await showView(page, 'formatted');
      check('37 five letters typed beside blank lines add five letters, and the table, image, link and task list keep their bytes', typed === WIDE.replace('First step.', 'First step.xxxxx'), typed);
      await caretAtLineEnd(page, 'Second step.');
      await page.getByTestId('rte-heading').click();
      await page.getByTestId('rte-insert-path').click();
      await showView(page, 'markdown');
      const formatted = await savedText();
      await showView(page, 'formatted');
      check('37 Heading and If / else write Markdown a person can read', /^## Second step\./m.test(formatted) && /if …:/.test(formatted) && /otherwise:/.test(formatted), formatted);
      // The editor's own save must not draw it again: a dialog opened while the save is on its way stays open, with what
      // was typed in it, and the text typed before it is still on the form.
      {
        // Earlier edits on this page have saves of their own; let them land so this save is the only one in flight.
        await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 });
        await caretAtLineEnd(page, 'Last step.');
        await page.keyboard.type(' Then close.', { delay: 40 });
        const ownSave = armed(page.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/skills/${wideSkill.id}/draft`, { timeout: 60_000 }));
        await page.getByTestId('rte-insert-skill').click();
        const skillPicker = page.getByTestId('reference-picker');
        await skillPicker.waitFor({ timeout: 30_000 });
        await skillPicker.getByLabel('Search skills').fill('zz-kept');
        const ownRes = await ownSave;
        await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 });
        // The copy the save returned is read and drawn after the header says Saved; there is no event to wait for when it
        // does not redraw, so the check watches for a second.
        await page.waitForTimeout(1000);
        const stillOpen = await skillPicker.isVisible();
        const searched = stillOpen ? await skillPicker.getByLabel('Search skills').inputValue().catch(() => null) : null;
        const onForm = await doc.innerText();
        check('37 a dialog opened while the editor saves stays open with what was typed, and the text stays on the form', ownRes?.ok() && stillOpen && searched === 'zz-kept' && onForm.includes('Last step. Then close.'), { saved: ownRes?.status(), stillOpen, searched, tail: onForm.slice(-40) });
        if (stillOpen) await page.keyboard.press('Escape');
        await skillPicker.waitFor({ state: 'hidden', timeout: 10_000 }).catch(() => undefined);
      }
      const before = await page.getByTestId('reference-chip').count();
      await page.getByTestId('rte-insert-tool').click();
      const picker = page.getByTestId('reference-picker');
      await picker.getByTestId('reference-picker-row').first().waitFor({ timeout: 60_000 });
      await picker.getByTestId('reference-picker-row').first().click();
      const previewed = (await picker.getByTestId('reference-picker-preview').innerText()).trim();
      await picker.getByTestId('reference-picker-add').click();
      await page.getByTestId('reference-chip').nth(before).waitFor({ timeout: 30_000 }).catch(() => undefined);
      await showView(page, 'markdown');
      const withTool = await savedText();
      await showView(page, 'formatted');
      check('37 Insert tool searches, shows what the tool is before it goes in, and writes a badge as @tool:id', previewed.length > 10 && (await page.getByTestId('reference-chip').count()) === before + 1 && /@tool:[A-Za-z0-9_.-]+/.test(withTool), { previewed, withTool });
      await page.setViewportSize({ width: 390, height: 844 });
      await page.getByTestId('rte-menu').waitFor({ timeout: 10_000 });
      const wideToolbarHidden = !(await page.getByTestId('rte-toolbar').isVisible());
      await page.getByTestId('rte-menu').click();
      const menuItems = await Promise.all(['rte-menu-insert-tool', 'rte-menu-insert-knowledge', 'rte-menu-insert-skill', 'rte-menu-insert-path', 'rte-menu-view-formatted', 'rte-menu-view-markdown'].map((id) => page.getByTestId(id).isVisible()));
      await page.getByTestId('rte-menu-insert-skill').click();
      await page.getByTestId('reference-picker').waitFor({ timeout: 30_000 });
      const dialogBox = await page.getByTestId('reference-picker').boundingBox();
      await page.keyboard.press('Escape');
      await page.getByTestId('reference-picker').waitFor({ state: 'hidden', timeout: 10_000 });
      // Let the text's own save land first, so the view switch below is the only change in flight.
      await saveSkill(page);
      await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 60_000 });
      await showView(page, 'markdown');
      const narrowText = await savedText();
      await showView(page, 'formatted');
      check(
        '37 at 390 the bar is one menu with every insert and both views, the insert dialog fits, and the page does not scroll sideways',
        wideToolbarHidden && menuItems.every(Boolean) && dialogBox && dialogBox.x >= 0 && dialogBox.x + dialogBox.width <= 391 && narrowText === withTool && !(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)),
        { wideToolbarHidden, menuItems, dialogBox },
      );
      await page.setViewportSize({ width: 1440, height: 1000 });
      await saveSkill(page);
      }
      // 38 and 39. A skill written as plain text, before the editor: an indented if line typed into it is still a plain
      // line when the skill is opened again, and a table pasted from a spreadsheet saves as rows with tab-separated cells.
      {
      const plain = await made('/v1/skills', { name: `Plain text walk ${RUN}`, ownerTeam: 'team_ops', useWhen: 'Never, it is a walk.', instructions: 'Check the account.\n\nAsk what changed.' });
      const reopen = async () => {
        await page.goto(`${consoleUrl}/build/skills/${plain.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await lineOf('Check the account.').waitFor({ timeout: 120_000 });
      };
      const stored = async () => (await (await fetch(`${agents}/v1/skills/${plain.id}`, { headers: J })).json()).data?.text ?? '';
      // The save lands after the save state flips, so the stored text is read until it holds what was typed.
      const storedOnceHas = async (pattern) => {
        for (let n = 0; n < 30; n += 1) {
          const text = await stored();
          if (pattern.test(text)) return text;
          await page.waitForTimeout(1000);
        }
        return stored();
      };
      const INDENTED = /^ {4}if the card is blocked: say so$/m;
      await reopen();
      await caretAtLineEnd(page, 'Ask what changed.');
      await page.keyboard.press('Enter');
      await page.keyboard.type('    if the card is blocked: say so', { delay: 20 });
      await saveSkill(page);
      const savedIndent = await storedOnceHas(INDENTED);
      await reopen();
      const again = { codeBlocks: await textBox(page).locator('pre').count(), asLine: await lineOf('if the card is blocked: say so').count(), saved: savedIndent };
      check('38 an indented if line typed into a plain-text skill is still a plain line after a save and a reopen, not a code block', again.codeBlocks === 0 && again.asLine === 1 && INDENTED.test(again.saved), again);
      await caretAtLineEnd(page, 'Check the account.');
      await page.keyboard.press('Enter');
      // The paste goes on the new empty line, so the walk waits for that line before pasting.
      await page.waitForFunction(() => {
        const lines = [...document.querySelectorAll('[data-testid="rich-text"][contenteditable="true"] p')];
        const at = lines.findIndex((p) => p.textContent === 'Check the account.');
        return at >= 0 && lines[at + 1]?.textContent === '';
      }, null, { timeout: 10_000 }).catch(() => undefined);
      // A spreadsheet copy carries an HTML table and its plain text; the plain text, with tabs between cells, is what a
      // skill keeps.
      await textBox(page).evaluate((el) => {
        const copied = new DataTransfer();
        copied.setData('text/plain', 'Fee\tAmount\nLate\t25');
        copied.setData('text/html', '<table><tr><td>Fee</td><td>Amount</td></tr><tr><td>Late</td><td>25</td></tr></table>');
        el.dispatchEvent(new ClipboardEvent('paste', { clipboardData: copied, bubbles: true, cancelable: true }));
      });
      await saveSkill(page);
      const TABLE = /^Fee\tAmount\nLate\t25$/m;
      const savedTable = await storedOnceHas(TABLE);
      check('39 a table pasted from a spreadsheet saves one row per line with its cells apart by tabs', TABLE.test(savedTable), savedTable);
      }
      // 40. The skill editor saves a field when it is left, and a change left alone after 3 s with no field left; typing
      // with pauses sends nothing. (Leaving the page saves nothing on a skill: that is not part of this page yet.)
      {
        const autoSkill = await made('/v1/skills', { name: `Autosave walk ${RUN}`, ownerTeam: 'team_ops', useWhen: 'Never, it is a walk.', instructions: 'Say it plainly.' });
        await page.goto(`${consoleUrl}/build/skills/${autoSkill.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const useWhen = page.getByTestId('skill-use-when');
        await useWhen.waitFor({ timeout: 120_000 });
        await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 });
        const skillPut = (r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/skills/${autoSkill.id}/draft`;
        const sent = [];
        const note = (r) => skillPut(r) && sent.push(r.request().postData() ?? '');
        page.on('response', note);
        try {
          await useWhen.click();
          await page.keyboard.press('End');
          await page.keyboard.type(' blurred');
          await useWhen.blur();
          const onBlur = await waitFor(async () => sent.some((b) => b.includes(' blurred')), 1500);
          await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 });
          const afterBlur = sent.length;
          await useWhen.click();
          await page.keyboard.press('End');
          await page.keyboard.type(' idle');
          // Well inside the 3 s wait the field has been neither left nor idle long enough: nothing goes.
          await page.waitForTimeout(1200);
          const early = sent.length - afterBlur;
          const onIdle = await waitFor(async () => sent.slice(afterBlur).some((b) => b.includes(' idle')), 8_000);
          // Read back through the API before the page is left: both edits are stored, not only sent.
          const readBack = (await (await fetch(`${agents}/v1/skills/${autoSkill.id}`, { headers: J })).json()).data;
          const storedUseWhen = readBack?.content?.useWhen ?? readBack?.useWhen ?? '';
          check('40 the skill editor saves a field when it is left and a change after 3 s idle, and nothing in between', onBlur && early === 0 && onIdle && storedUseWhen.includes(' blurred') && storedUseWhen.includes(' idle'), { onBlur, early, onIdle, sent: sent.length, storedUseWhen });
        } finally {
          page.off('response', note);
        }
      }
      // 41. Publish waits for the last save: after an edit, Publish opens only once the save has landed, and the publish
      // request is sent over the draft that holds the edit.
      {
        const pubAgent = await made('/v1/agents', { name: `Publish walk ${RUN}`, role: 'Answers statement questions' });
        await made(`/v1/agents/${pubAgent.id}/spec`, await specBody(agents, J, pubAgent.id, { brief: { purpose: 'Answer statement questions.', goal: 'Every cardholder knows where the statement is.', howToAnswer: 'Keep answers short.', never: ['Promise a refund'], success: ['The cardholder has the statement'] } }), 'PUT');
        await page.goto(`${consoleUrl}/build/agents/${pubAgent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('agent-uses-link').waitFor({ timeout: 60_000 });
        await page.locator('[data-testid="save-state"][data-state="saved"]').waitFor({ timeout: 30_000 });
        const specSave = (r) => r.method() === 'PUT' && r.url().endsWith(`/v1/agents/${pubAgent.id}/spec`);
        let holdSave;
        const held = new Promise((r) => (holdSave = r));
        let saveAnswered = false;
        await page.route((u) => u.pathname.endsWith(`/v1/agents/${pubAgent.id}/spec`), async (route) => {
          if (!specSave(route.request())) return route.continue();
          await held;
          await route.continue();
          saveAnswered = true;
        });
        let atPublish = null;
        await page.route((u) => u.pathname.endsWith(`/v1/agents/${pubAgent.id}/publish-requests`), async (route) => {
          const stored = (await (await fetch(`${agents}/v1/agents/${pubAgent.id}`, { headers: J })).json()).data;
          atPublish = { answeredFirst: saveAnswered, stored: stored?.brief?.purpose };
          await route.continue();
        });
        try {
          await page.getByTestId('agent-instructions-tab-trigger').click();
          await brief.locator('[contenteditable="true"]').first().waitFor({ timeout: 30_000 });
          await brief.getByRole('group', { name: 'Job' }).getByTestId('rich-text').click();
          await page.keyboard.press('End');
          await page.keyboard.insertText(' By secure message.');
          const publish = page.getByTestId('request-agent-publish');
          // The edit is on its way and Publish is pressed at once: it must not open over the old draft.
          const pressed = armed(publish.click({ timeout: 30_000 }));
          const dialog = page.getByRole('dialog', { name: /^(Request publish of|Publish) v/ });
          await page.waitForTimeout(1500);
          const openedEarly = await dialog.count();
          holdSave();
          await pressed;
          await dialog.waitFor({ timeout: 30_000 });
          await dialog.getByLabel('What changed').fill('Secure message');
          await dialog.getByRole('button', { name: /^(Request publish|Publish)$/ }).click();
          await waitFor(async () => atPublish !== null, 30_000);
          check('41 Publish waits for the last save, and the publish is sent over the draft that holds the edit', openedEarly === 0 && atPublish?.answeredFirst === true && /By secure message\.$/.test(atPublish?.stored ?? ''), { openedEarly, atPublish });
        } finally {
          holdSave();
          await page.unroute((u) => u.pathname.endsWith(`/v1/agents/${pubAgent.id}/spec`)).catch(() => undefined);
          await page.unroute((u) => u.pathname.endsWith(`/v1/agents/${pubAgent.id}/publish-requests`)).catch(() => undefined);
        }
      }
      // A skill publish waiting on Maya, the way the walk made one: the team's skill publishes always need a review.
      const policy = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/policies/publishReview`, { method: 'PUT', headers: as(await tokenFor(PRIYA)), body: JSON.stringify({ value: { skills: 'always' } }) });
      // A policy change ends the tokens issued before it.
      const fresh = as(await tokenFor(JAMES));
      const post = async (path, body) => (await (await fetch(`${agents}${path}`, { method: 'POST', headers: fresh, body: JSON.stringify(body) })).json()).data ?? {};
      const asked = await post('/v1/skills', { name: `Reviewed walk ${RUN}`, ownerTeam: 'team_ops', useWhen: 'The cardholder asks for a statement.', instructions: 'Send the latest statement.', steps: [{ do: 'Say where the statement is.' }] });
      const request = await post(`/v1/skills/${asked.id}/publish-requests`, { note: 'uc-757 walk' });
      await viaSidebar(maya, '/build/skills');
      await viaSidebar(maya, '/work/tasks');
      // The publish is the one task waiting on Maya here; its row names the review, not the skill.
      await maya.locator('[data-testid^="queue-item-"]').first().click();
      const pane = maya.getByTestId('review-sheet');
      const shown = await pane.getByTestId('review-approve').waitFor({ timeout: 60_000 }).then(() => true, () => false);
      check('23 a skill publish opened from Human Tasks shows in the review sheet with its approve button', policy.status === 200 && request.status === 'in_review' && shown, { policy: policy.status, request: request.status, shown });
      check('23 the workflows list and canvas, the skill editor while typing and Human Tasks, reached by sidebar links, log no errors', errors.length === seen, errors.slice(seen));
      failed.push(...unrenewed());
      check('19 no page errors and no failed requests', errors.length === 0 && failed.length === 0, { errors, failed });
      console.log(`walk: ${errors.length} console errors, ${failed.length} failed requests`, errors, failed);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true },
);

finish();
