// uc-agents-8 an agent names its owner, ui layer: docs/usecases/agents-service/an-agent-names-its-owner.md, steps 9 to
// 16. Headless Chromium against the console with platform sign-in and tools-service as the agents' gateway, so a tool
// carries its module's data class. An admin turns "Require an owner to publish" on in Govern > Policies; a builder's
// new agent shows its owner, sponsor and data class in the page header, and a granted tool of a classified module
// raises the class; the owner is cleared in the sheet with one governance save and no spec save; Publish names the
// missing owner, the sheet opens over the dialog, and with the builder as owner the request goes with the note as
// typed. A viewer sees the edit locked, and at 390 wide the header group does not scroll sideways.
import { PLATFORM_PORT, absentAfter, asRole, check, chromium, consoleSignIn, evidenceDir, finish, houseCheck, withUiStack } from '@ops-ai/usecase-runner/harness';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { addMatchedTool } from '../../lib/tools_picker.mjs';
import { JAMES, PASSWORD, PRIYA, agents } from '../../lib/workflow_ui.mjs';

const VIEWER = 'r.menon@harborpine.example';
const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
const RULE = 'ownerRequired';
const SHEET = 'Owner, sponsor and data class';
// The button reads Edit; this is how its spoken name starts, before the agent's name.
const EDIT = 'Edit owner and class';
const NOTE = 'Ask for the card number before opening a dispute';
const SHOTS = evidenceDir('uc-agents-8', 'ui');
mkdirSync(SHOTS, { recursive: true });
// A wait armed before a click must not reject unhandled if the script fails first; that crash skips harness cleanup.
const armed = (p) => (p.catch(() => undefined), p);
const seen = (locator, ms = 30_000) => locator.first().waitFor({ timeout: ms }).then(() => true, () => false);
const gone = (locator, ms = 30_000) => locator.first().waitFor({ state: 'detached', timeout: ms }).then(() => true, () => false);
const tag = () => Math.random().toString(36).slice(2, 6);
// The header group's words on one line, as a person reads them.
const words = async (group) => (await group.innerText({ timeout: 30_000 }).catch(() => '')).replace(/\s+/g, ' ').trim();

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    let agent;
    try {
      // 9 The admin turns the rule on in Govern > Policies; the line saying what On does shows only while On is chosen.
      const admin = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
      await admin.goto(`${consoleUrl}/settings/policies`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const card = admin.getByTestId(`setting-policy-${RULE}`);
      const note = admin.getByTestId(`policy-${RULE}-note`);
      const titled = (await seen(card, 120_000)) && /Require an owner to publish/.test(await card.innerText());
      const startsOff = (await card.getByRole('radio', { name: /^Off/ }).getAttribute('aria-checked', { timeout: 30_000 }).catch(() => null)) === 'true';
      const quietWhileOff = await absentAfter(card, note, '9 while the rule is Off its card shows no line about refused publishes');
      await card.getByRole('radio', { name: /^On/ }).click({ timeout: 30_000 });
      const said = (await seen(note)) ? await note.innerText() : '';
      const put = armed(admin.waitForResponse((r) => r.request().method() === 'PUT' && new URL(r.url()).pathname === `/v1/policies/${RULE}`, { timeout: 60_000 }));
      await card.getByRole('button', { name: 'Save' }).click({ timeout: 30_000 });
      const saved = await put.catch(() => null);
      check('9 the admin turns Require an owner to publish on, the card then says agents with no owner are refused, and the save is 200', titled && startsOff && quietWhileOff && said === 'Agents with no owner are refused at their next publish.' && saved?.status() === 200, { titled, startsOff, said, status: saved?.status() });

      // A policy change refuses every token issued before it, so the builder signs in after the save.
      const J = await asRole('builder', 'team_ops');
      const call = async (method, path, body, headers = J) => {
        const r = await fetch(`${agents}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
        return { status: r.status, data: (await r.json().catch(() => null))?.data };
      };
      const made = await call('POST', '/v1/agents', { name: `Card disputes ${tag()}`, role: 'Opens card disputes' });
      if (made.status !== 201) throw new Error(`setup: the agent was not created (${made.status})`);
      agent = made.data;
      const people = made.data.governance ?? {};
      // The tool to grant: a read tool of a module. The tools list names a tool's module, never its class, so step 11
      // reads the class the agent's own record reports from its tools and holds the header to that.
      const offered = (await call('GET', '/v1/tools?pageSize=200')).data?.data ?? [];
      const ofModules = offered.filter((t) => t.moduleId && !/^(workflow|agent):/.test(t.id));
      const tool = ofModules.find((t) => t.access === 'read') ?? ofModules[0];
      if (!tool) throw new Error(`setup: no tool of a module is offered: ${JSON.stringify(offered.map((t) => [t.id, t.moduleId])).slice(0, 300)}`);
      const members = ((await (await fetch(`${platform}/v1/settings/members?pageSize=200`, { headers: await asRole('admin', 'team_ops') })).json()).data?.data ?? []).map((m) => m.name);

      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      const sent = [];
      page.on('request', (r) => r.url().startsWith(`${agents}/v1/agents/${agent.id}`) && ['PATCH', 'PUT', 'POST'].includes(r.method()) && sent.push(`${r.method()} ${new URL(r.url()).pathname}`));
      const answer = (method, path) => armed(page.waitForResponse((r) => r.request().method() === method && new URL(r.url()).pathname === path, { timeout: 60_000 }));
      const group = page.getByTestId('agent-governance');
      const shoot = async (name) => {
        for (const [width, height] of [[390, 844], [1440, 1000]]) {
          await page.setViewportSize({ width, height });
          await page.screenshot({ path: join(SHOTS, `${name}-${width}.png`) });
        }
      };

      // 10 The agent's header names who answers for it: the builder who made it, the team's admin, and no class yet.
      await page.goto(`${consoleUrl}/build/agents/${agent.id}/tools`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const drawn = await seen(group, 120_000);
      const first = await words(group);
      await shoot('agent-governance');
      check('10 the header shows the builder as Owner, the team admin as Sponsor and Data class Not set', drawn && !!people.owner?.name && !!people.sponsor?.name && first.includes(`Owner: ${people.owner.name}`) && first.includes(`Sponsor: ${people.sponsor.name}`) && first.includes('Data class: Not set'), { first, owner: people.owner, sponsor: people.sponsor });

      // 11 A tool brings its module's class with it: the header then reads the class and says where it came from.
      const granted = answer('PUT', `/v1/agents/${agent.id}/spec`);
      await addMatchedTool(page, tool.name, tool.id);
      const grantStatus = (await granted.catch(() => null))?.status();
      const fromTools = (await call('GET', `/v1/agents/${agent.id}`)).data?.governance?.dataClass?.fromTools;
      const classLabel = fromTools ? `${fromTools[0].toUpperCase()}${fromTools.slice(1)}` : 'no class';
      const raised = await seen(group.getByText(classLabel), 30_000);
      const second = await words(group);
      check("11 granting a tool of a classified module makes the header read the module's class, from tools", grantStatus === 200 && ['confidential', 'restricted'].includes(fromTools) && raised && second.includes(`Data class: ${classLabel}, from tools`), { grantStatus, fromTools, second, tool: tool.id });

      // 12 Edit opens the sheet, and the owner can only be chosen from the team's people.
      await group.getByRole('button', { name: new RegExp(`^${EDIT}`) }).click({ timeout: 30_000 });
      const sheet = page.getByRole('dialog').filter({ has: page.getByRole('heading', { name: SHEET, exact: true }) });
      const opened = await seen(sheet);
      const picker = sheet.getByTestId('owner-picker');
      await picker.getByRole('button', { name: 'Choose owner' }).click({ timeout: 30_000 });
      const options = page.getByRole('option');
      const listed = (await seen(options)) ? (await options.allInnerTexts()).map((t) => t.split('\n')[0].trim()) : [];
      const strangers = listed.filter((name) => !members.includes(name));
      await page.keyboard.press('Escape');
      check('12 Edit opens the sheet, and its owner picker lists people of the team and nobody else', opened && listed.includes(people.owner?.name) && strangers.length === 0, { opened, listed, strangers, members });

      // 13 Clearing the owner is one save of who answers for the agent: no rename and no new version of the agent.
      const before = sent.length;
      const read = (await call('GET', `/v1/agents/${agent.id}`)).data ?? {};
      await picker.getByRole('button', { name: `Remove ${people.owner?.name}` }).click({ timeout: 30_000 });
      const cleared = answer('PUT', `/v1/agents/${agent.id}/governance`);
      await sheet.getByRole('button', { name: 'Save', exact: true }).click({ timeout: 30_000 });
      const clearedRes = await cleared.catch(() => null);
      const body = clearedRes ? JSON.parse(clearedRes.request().postData() ?? '{}') : {};
      const closed = await gone(sheet);
      const unowned = await seen(group.getByText('Not set'), 30_000);
      const third = await words(group);
      const bySave = sent.slice(before);
      const after = (await call('GET', `/v1/agents/${agent.id}`)).data ?? {};
      const sameVersion = after.version === read.version && after.digest === read.digest;
      check('13 clearing the owner sends one PUT governance with owner null, no PATCH of the agent and no PUT spec, the version stays, and the header reads Owner: Not set', clearedRes?.status() === 200 && body.owner === null && sameVersion && closed && unowned && third.includes('Owner: Not set') && JSON.stringify(bySave) === JSON.stringify([`PUT /v1/agents/${agent.id}/governance`]), { status: clearedRes?.status(), body, closed, third, bySave, versions: [read.version, after.version] });

      // 14 Publish says what stops it and offers the way to fix it, without sending anything.
      await page.getByTestId('request-agent-publish').click({ timeout: 30_000 });
      const dialog = page.getByRole('dialog').filter({ has: page.getByTestId('confirm-agent-publish') });
      await dialog.getByLabel('What changed').fill(NOTE, { timeout: 30_000 });
      const blockers = dialog.getByTestId('publish-blockers');
      const blocked = await seen(blockers);
      const reason = blocked ? await words(blockers) : '';
      const setOwner = blockers.getByRole('button', { name: 'Set owner' });
      const offeredFix = await seen(setOwner, 10_000);
      const sendOff = await page.getByTestId('confirm-agent-publish').isDisabled().catch(() => false);
      await page.screenshot({ path: join(SHOTS, 'publish-blocked-1440.png') });
      check('14 with the rule on, Publish lists the missing owner with a Set owner button and cannot be sent', blocked && reason.includes('This agent has no owner. Set an owner to publish.') && offeredFix && sendOff && !sent.some((s) => s.endsWith('/publish-requests')), { blocked, reason, offeredFix, sendOff, sent });

      // 15 Set owner opens the sheet over the dialog; with the builder as owner the dialog is still there, the note as
      // typed, and the request goes.
      await setOwner.click({ timeout: 30_000 });
      // Under the open sheet the dialog is hidden from assistive technology, so it is counted by its own button.
      const over = (await seen(sheet)) && (await page.getByTestId('confirm-agent-publish').count()) === 1;
      await sheet.getByRole('button', { name: 'Take ownership' }).click({ timeout: 30_000 });
      const owned = answer('PUT', `/v1/agents/${agent.id}/governance`);
      await sheet.getByRole('button', { name: 'Save', exact: true }).click({ timeout: 30_000 });
      const ownedRes = await owned.catch(() => null);
      const ownedBody = ownedRes ? JSON.parse(ownedRes.request().postData() ?? '{}') : {};
      const back = (await gone(sheet)) && (await dialog.count()) === 1;
      const kept = await dialog.getByLabel('What changed').inputValue({ timeout: 30_000 }).catch(() => '');
      const unblocked = await gone(blockers);
      const asked = answer('POST', `/v1/agents/${agent.id}/publish-requests`);
      await page.getByTestId('confirm-agent-publish').click({ timeout: 30_000 });
      const askedRes = await asked.catch(() => null);
      const askedBody = askedRes ? JSON.parse(askedRes.request().postData() ?? '{}') : {};
      check('15 Set owner opens the sheet over the dialog; Take ownership and Save return to it with the note as typed, and the request goes', over && ownedRes?.status() === 200 && ownedBody.owner === JAMES && back && kept === NOTE && unblocked && askedRes?.status() === 201 && askedBody.note === NOTE, { over, owned: ownedRes?.status(), ownedBody, back, kept, unblocked, asked: askedRes?.status(), note: askedBody.note });

      // 16 Who answers for the agent is not part of a version: a newly saved one leaves the header as it was.
      await gone(dialog);
      const fourth = await words(group);
      const spec = (await call('GET', `/v1/agents/${agent.id}/spec`)).data;
      const next = await call('PUT', `/v1/agents/${agent.id}/spec`, { spec: { ...spec.spec, role: 'Opens card disputes and asks for the receipt' }, baseVersion: spec.version, baseDigest: spec.digest });
      await page.reload({ waitUntil: 'domcontentloaded', timeout: 120_000 });
      const redrawn = await seen(group.getByText(classLabel), 120_000);
      const fifth = await words(group);
      check('16 after a new version is saved the header shows the same owner, sponsor and data class', next.status === 200 && next.data?.version === spec.version + 1 && redrawn && fifth === fourth && fifth.includes(`Owner: ${people.owner?.name}`) && fifth.includes(`Data class: ${classLabel}, from tools`), { save: next.status, versions: [spec.version, next.data?.version], fourth, fifth });

      // 17 At 390 wide the group wraps: neither it nor the page scrolls sideways.
      await page.setViewportSize({ width: 390, height: 844 });
      const fits = await group.evaluate((el) => {
        const box = el.getBoundingClientRect();
        return { group: el.scrollWidth <= el.clientWidth, inView: box.left >= 0 && box.right <= window.innerWidth, page: document.documentElement.scrollWidth <= window.innerWidth, width: window.innerWidth };
      });
      await page.screenshot({ path: join(SHOTS, 'agent-governance-wrapped-390.png') });
      await page.setViewportSize({ width: 1440, height: 1000 });
      check('17 at 390 wide the owner, sponsor and class group stays inside the page with no sideways scroll', fits.width === 390 && fits.group && fits.inView && fits.page, fits);

      // 18 A viewer reads the same header with the edit locked, and is refused on the route.
      const vpage = await consoleSignIn(browser, consoleUrl, VIEWER, PASSWORD, errors);
      await vpage.goto(`${consoleUrl}/build/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const vgroup = vpage.getByTestId('agent-governance');
      const locked = vgroup.getByTestId('locked-agents-edit');
      const lockedShown = (await seen(locked, 120_000)) && (await locked.isDisabled()) && (await locked.innerText()).trim() === 'Edit';
      const noEdit = await absentAfter(locked, vgroup.getByRole('button', { name: new RegExp(`^${EDIT} of `) }), '18 a viewer is offered no button that opens the owner sheet');
      const refused = await call('PUT', `/v1/agents/${agent.id}/governance`, { owner: null }, await asRole('viewer', 'team_ops'));
      check('18 a viewer sees Edit locked with the reason one tap away, and PUT governance as them answers 403', lockedShown && noEdit && (await vgroup.getByTestId('locked-why').count()) === 1 && refused.status === 403, { lockedShown, noEdit, status: refused.status });

      check('no page error was thrown', errors.length === 0, errors);
    } finally {
      await browser.close();
      // The rule goes back to Off and the agent is deleted, also when a step failed. Each call signs in anew: the
      // policy change before it refused the earlier tokens.
      const off = await fetch(`${platform}/v1/policies/${RULE}`, { method: 'PUT', headers: await asRole('admin', 'team_ops'), body: JSON.stringify({ value: false }) });
      const removed = agent ? await fetch(`${agents}/v1/agents/${agent.id}`, { method: 'DELETE', headers: await asRole('builder', 'team_ops') }) : null;
      houseCheck('the owner rule is off again and the agent the run made is deleted', off.status === 200 && (!removed || [200, 204, 404].includes(removed.status)), { rule: off.status, agent: removed?.status });
    }
  },
  { platform: true, tools: { gateway: true } },
);
finish();
