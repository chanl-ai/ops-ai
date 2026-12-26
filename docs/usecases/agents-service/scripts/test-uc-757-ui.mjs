// uc-757 ui layer: docs/usecases/agents-service/a-builder-writes-a-skill-with.md, steps 10 and up. A builder opens a skill
// page, picks a tool in the middle of a step's sentence, which is saved as the step's tool, and edits the text in every
// way the editor offers; the test panel shows the step tracker, and the chat view shows a skill a reviewer's rejection
// ended; a reviewer reads the skill page and opens a skill's publish from Human Tasks. Platform sign-in (James builds,
// Maya reviews), the demo stack's fake model. The tracker line draws what the Runtime reports on a reply (`skillRun`);
// the model here does not run a skill, so the thread read is given that field at the network edge and the server side of
// it is proved by the api script. The agent page's own steps are uc-1015's.
import { PLATFORM_PORT, check, chromium, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';
import { specBody } from '../../lib/agent_save.mjs';
import { maker, pagesOf, waitFor } from '../../lib/builder_walk.mjs';
import { JAMES, MAYA, PRIYA, agents, as } from '../../lib/workflow_ui.mjs';
import { caretAtLineEnd, lineOf as lineOfIn, showView, textBox } from './rich-text.mjs';

const RUN = Math.random().toString(36).slice(2, 6);
const AREA = 'agents-service';
const armed = (p) => (p.catch(() => undefined), p);
// The skill page saves itself a second after a change; Save in the header sends it now when the change still waits.
const saveSkill = (p) => p.getByTestId('save-skill-draft').click({ timeout: 2_000 }).catch(() => undefined);

await withUiStack(
  async (consoleUrl) => {
    const J = await as(JAMES);
    const made = maker(J);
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
    const walk = pagesOf(browser, consoleUrl);
    const { errors, failed, signIn, watch, unrenewed } = walk;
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

      // 17. The test panel shows the step tracker after a reply.
      // A live agent of the demo: the agent written above is a draft, and only a test chat reaches a draft.
      await page.setViewportSize({ width: 1440, height: 1000 });
      await page.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('agent-uses-link').waitFor({ timeout: 120_000 });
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

      // 18. A reviewer reads the skill page.
      const maya = await signIn(MAYA);
      await maya.goto(`${consoleUrl}/build/skills/${skill.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await maya.getByTestId('rich-text').waitFor({ timeout: 120_000 });
      await shootBothWidths(maya, AREA, 'uc-757-skill-member', async () => {});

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
      // A skill publish waiting on Maya, the way the walk made one: the team's skill publishes always need a review.
      const policy = await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/policies/publishReview`, { method: 'PUT', headers: await as(PRIYA), body: JSON.stringify({ value: { skills: 'always' } }) });
      // A policy change ends the tokens issued before it.
      const fresh = await as(JAMES);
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
