// uc-965 edit an agent's brief and skills, ui layer: docs/usecases/agents/edit-an-agents-brief-and-skills.md, the console
// steps. James rewrites the brief of Laptop helper on its page and attaches a published skill on the Tools tab; after a
// reload the page holds the new brief, the skill and the tool at 1440 and at 390. Maya, a reviewer, opens the same page
// and sees all of it. Platform sign-in (James builds, Maya reviews), the scripted model.
import { AGENTS_PORT, check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, MAYA, PASSWORD, as } from '../../lib/workflow_ui.mjs';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const RUN = Math.random().toString(36).slice(2, 6);
const NAME = `Laptop helper ${RUN}`;
const SKILL = `Replace a damaged laptop ${RUN}`;
const ADDED = 'Offer a swap when it is damaged.';
const armed = (p) => (p.catch(() => undefined), p);


await withUiStack(
  async (consoleUrl) => {
    const J = await as(JAMES);
    const made = async (path, body) => {
      const res = await fetch(`${agents}${path}`, { method: 'POST', headers: J, body: JSON.stringify(body) });
      if (res.status >= 300) throw new Error(`POST ${path} ${res.status} ${await res.text()}`);
      return (await res.json()).data;
    };
    // The agent and the skill the page edits are set up through the API; the steps under test are the page's.
    const agent = await made('/v1/agents', { spec: { apiVersion: 'ops.ai/v2', name: NAME, role: 'Answers questions about a person\'s laptop', model: 'bank-standard', instructions: 'Look up the device before you answer.', toolIds: ['open_case'] } });
    const skill = await made('/v1/skills', { name: SKILL, ownerTeam: 'team_ops', useWhen: 'A person reports a laptop that is cracked, wet or will not start.', instructions: 'Ask for the asset tag, check the warranty, then book a swap at the service desk.' });
    await made(`/v1/skills/${skill.id}/publish-requests`, { note: 'use case' });

    const browser = await chromium.launch();
    const errors = [];
    try {
      const james = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      await james.setViewportSize({ width: 1440, height: 1000 });
      await james.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const brief = james.getByTestId('agent-brief');
      await brief.waitFor({ timeout: 120_000 });
      // The brief is a document of blocks; How to answer is the one that holds the instructions.
      const editor = brief.getByRole('group', { name: 'How to answer' }).getByTestId('rich-text');
      await editor.filter({ hasText: 'Look up the device before you answer.' }).waitFor({ timeout: 60_000 });
      await editor.getByText('Look up the device before you answer.').click();
      await james.keyboard.press('End');
      const saved = armed(james.waitForResponse((r) => r.request().method() === 'PUT' && r.url() === `${agents}/v1/agents/${agent.id}/spec`, { timeout: 60_000 }));
      await james.keyboard.type(` ${ADDED}`, { delay: 25 });
      await james.getByTestId('save-state').first().waitFor({ timeout: 30_000 }).catch(() => undefined);
      const putRes = await saved;
      check('2 James changes the brief and the page saves it by itself', putRes?.status() === 200 && (await putRes.request().postData() ?? '').includes(ADDED), { status: putRes?.status() });

      await james.goto(`${consoleUrl}/build/agents/${agent.id}/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await james.getByTestId('attach-skill-button').waitFor({ timeout: 120_000 });
      // The button stays off while the agent's skills load, so the check waits for it to turn on.
      const attachButton = james.getByRole('button', { name: /^Attach skill$/ });
      let offered = false;
      for (const until = Date.now() + 60_000; !offered && Date.now() < until; ) {
        offered = (await attachButton.count()) > 0 && (await attachButton.first().isEnabled());
        if (!offered) await james.waitForTimeout(1_000);
      }
      check('3a James, who may edit, is offered Attach skill', offered);
      await james.getByTestId('attach-skill-button').click();
      const attachSaved = armed(james.waitForResponse((r) => r.request().method() === 'PUT' && r.url().includes(`/v1/agents/${agent.id}/`), { timeout: 60_000 }));
      await james.getByRole('option', { name: new RegExp(SKILL) }).first().click({ timeout: 60_000 });
      const attachRes = await attachSaved;
      check('3 James attaches the published skill and the page saves a new draft', !!attachRes && attachRes.status() < 300, { status: attachRes?.status(), url: attachRes?.url() });

      // Nothing was dropped: the stored agent, as a person reads it after a reload, holds the brief, the tool and the skill.
      const spec = (await (await fetch(`${agents}/v1/agents/${agent.id}/spec`, { headers: J })).json()).data?.spec ?? {};
      const skillIds = (spec.skills ?? []).map((s) => (typeof s === 'string' ? s : s.id));
      check('4a the saved agent holds the new brief, its tool, its model and the skill', JSON.stringify(spec).includes(ADDED) && JSON.stringify(spec.toolIds) === '["open_case"]' && spec.model === 'bank-standard' && skillIds.includes(skill.id), { spec: JSON.stringify(spec).slice(0, 400), toolIds: spec.toolIds, model: spec.model, skills: spec.skills });

      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        await james.setViewportSize({ width, height });
        await james.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'networkidle', timeout: 120_000 });
        const text = await james.getByTestId('agent-brief').innerText({ timeout: 60_000 });
        await james.goto(`${consoleUrl}/build/agents/${agent.id}/tools`, { waitUntil: 'networkidle', timeout: 120_000 });
        const pins = await james.getByTestId('agent-skill-pins').innerText({ timeout: 60_000 }).catch(() => '');
        const tools = await james.getByTestId('agent-tools-rows').innerText({ timeout: 60_000 }).catch(() => '');
        const wide = await james.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
        check(`4 after a reload at ${width} the page shows the new brief, the skill and the tool, with no sideways scroll`, text.includes(ADDED) && pins.includes(SKILL) && /1 of 1 tool/.test(tools) && !wide, { brief: text.slice(-160), pins: pins.slice(0, 120), tools: tools.slice(0, 120), wide });
      }

      const maya = await consoleSignIn(browser, consoleUrl, MAYA, PASSWORD, errors);
      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        await maya.setViewportSize({ width, height });
        await maya.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'networkidle', timeout: 120_000 });
        const text = await maya.getByTestId('agent-brief').innerText({ timeout: 120_000 });
        await maya.goto(`${consoleUrl}/build/agents/${agent.id}/tools`, { waitUntil: 'networkidle', timeout: 120_000 });
        const pins = await maya.getByTestId('agent-skill-pins').innerText({ timeout: 60_000 }).catch(() => '');
        // The test id sits on the picker's wrapper; the button inside it is what a read-only fieldset disables.
        const attach = maya.getByRole('button', { name: /^Attach skill$/ });
        const canAttach = (await attach.count()) > 0 && (await attach.first().isEnabled());
        const viewOnly = await maya.getByTestId('read-only-notice').count();
        check(`5 Maya at ${width} reads the new brief and the skill on a view-only page with Attach skill off`, text.includes(ADDED) && pins.includes(SKILL) && viewOnly > 0 && !canAttach, { notice: await maya.getByTestId('read-only-notice').first().innerText().catch(() => ''), fieldset: await maya.getByTestId('read-only').count(), canAttach, viewOnly });
      }
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true },
);

finish();
