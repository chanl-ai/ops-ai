// uc-267 admins see roles, a person's effective access and why an action is refused, ui layer:
// docs/usecases/console/access-roles-and-checks.md. Platform sign-in as Wanjiru Kamau, whom the dev seed makes
// an admin of the Platform team and Admin in every team (a workspace admin), so her access is more than her team
// role says. Steps 7 and 8 switch team while the new team's answer fails: a list and a picker say so and show no row
// of the team she left. Step 9 goes back to a team whose list was open before.
import { join } from 'node:path';
import { mkdirSync, readFileSync } from 'node:fs';

import { AGENTS_PORT, PLATFORM_PORT, ROOT, TOOLS_PORT, check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const SHOTS = evidenceDir('267', 'screens');

async function step(name, body) {
  try {
    await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
  }
}

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    mkdirSync(SHOTS, { recursive: true });
    try {
      const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
      page.setDefaultTimeout(60_000);
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill('w.kamau@harborpine.example');
      await page.getByLabel('Password').fill('northfield-demo');
      await page
        .getByRole('button', { name: /^Sign in/ })
        .first()
        .click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
      const shoot = async (name) => {
        for (const width of [1280, 400]) {
          await page.setViewportSize({ width, height: 800 });
          await page.waitForTimeout(600);
          await page.screenshot({ path: join(SHOTS, `${name}-${width}.png`) });
        }
        await page.setViewportSize({ width: 1280, height: 800 });
      };

      await step('1 Access › Roles lists every role with what it grants and who holds it; a built-in role opens as an editable grid with Reset to default', async () => {
        await page.goto(`${consoleUrl}/access`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByText('Roles', { exact: true }).first().click();
        await page.waitForURL(/\/access\/roles$/);
        const rows = page.locator('[data-testid^="role-row-"]');
        await rows.first().waitFor();
        const names = (await rows.allInnerTexts()).map((t) => t.split('\n')[0].trim());
        await shoot('access-roles');
        await page.getByTestId('role-row-viewer').click();
        await page.waitForURL(/\/access\/roles\/viewer$/);
        const kind = (await page.getByTestId('role-kind').innerText()).trim();
        // Built-in roles are edited like custom ones (D22): the grid is a checkbox matrix and Reset to default puts
        // the seed back; a built-in role is never renamed or deleted.
        const viewCell = await page.getByTestId('cell-agents-view').getAttribute('data-state');
        const editCell = await page.getByTestId('cell-agents-edit').getAttribute('data-state');
        const reset = await page.getByTestId('role-reset').count();
        const editors = await page.getByRole('button', { name: /^(Rename|Delete)/ }).count();
        await shoot('access-role');
        check(
          '1 Access › Roles lists every role with what it grants and who holds it; a built-in role opens as an editable grid with Reset to default',
          names.includes('Viewer') && names.includes('Admin') && kind === 'Built in' && viewCell === 'checked' && editCell === 'unchecked' && reset === 1 && editors === 0,
          { names, kind, viewCell, editCell, reset, editors },
        );
      });

      await step('2 Members shows access beyond the team role and where it comes from, and keeps the role in view on a phone', async () => {
        await page.goto(`${consoleUrl}/access`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const ravi = page.getByRole('row', { name: /Wanjiru Kamau/ });
        await ravi.waitFor();
        const text = (await ravi.innerText()).replace(/\s+/g, ' ');
        // On a phone the role stays in view: it rides under the pinned name instead of a column off to the side.
        await page.setViewportSize({ width: 400, height: 800 });
        await page.waitForTimeout(500);
        const inline = ravi.locator('[data-testid^="member-role-inline-"]');
        // Scrolled to the table's far end, as a person reaching Status would: the pinned name, and the role in it, stay.
        await page
          .locator('table')
          .first()
          .locator('xpath=..')
          .evaluate((el) => el.scrollTo(el.scrollWidth, 0));
        await page.waitForTimeout(300);
        const box = await inline.boundingBox();
        const phone = (await inline.innerText()).replace(/\s+/g, ' ');
        await page.setViewportSize({ width: 1280, height: 800 });
        check(
          '2 Members shows access beyond the team role and where it comes from, and keeps the role in view on a phone',
          /Admin/.test(text) && /Also Owner/.test(text) && !!box && box.x >= 0 && box.x + box.width <= 400 && /Admin Also Owner/.test(phone),
          { text, phone, box },
        );
      });

      await step('3 A person opens on their effective access: every team and the team, each action with the role that grants it', async () => {
        await page
          .getByRole('row', { name: /Wanjiru Kamau/ })
          .locator('td')
          .nth(3)
          .click();
        await page.waitForURL(/\/access\/people\/[^/]+$/);
        const title = (await page.getByTestId('page-title').innerText()).trim();
        const every = page.getByTestId('grants-workspace');
        const wide = await every.waitFor({ timeout: 30_000 }).then(
          async () => (await every.innerText()).replace(/\s+/g, ' '),
          () => '',
        );
        const teamSection = (
          await page
            .locator('[data-testid^="grants-team_platform"]')
            .first()
            .innerText()
            .catch(() => '')
        ).replace(/\s+/g, ' ');
        await shoot('access-person');
        check(
          '3 A person opens on their effective access: every team and the team, each action with the role that grants it',
          title === 'Wanjiru Kamau' && /Access/.test(wide) && /Manage/.test(wide) && /from Admin/.test(wide) && /from Admin/.test(teamSection),
          { title, wide: wide.slice(0, 200), teamSection: teamSection.slice(0, 200) },
        );
      });

      await step("4 Check access answers by the services' own check: allowed with the role, then refused by the separation-of-duties policy", async () => {
        // Wanjiru acts in Operations, where Maya Okafor is a Reviewer.
        await page.goto(`${consoleUrl}/access`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const switcher = page.getByRole('button', { name: /^Team: (?!loading).*\. Switch team$/ }).first();
        await switcher.waitFor({ timeout: 30_000 });
        await switcher.click();
        const items = (await page.getByRole('menuitem').allInnerTexts()).map((t) => t.split('\n')[0].trim());
        await page.getByRole('menuitem').nth(items.indexOf('Operations')).click();
        const maya = page.getByRole('row', { name: /Maya Okafor/ });
        if (
          !(await maya.waitFor({ timeout: 30_000 }).then(
            () => true,
            () => false,
          ))
        )
          throw new Error(
            `no Maya row after switching; menu ${JSON.stringify(items)}; rows ${(
              await page
                .locator('tbody')
                .innerText()
                .catch(() => '')
            )
              .replace(/\s+/g, ' ')
              .slice(0, 200)}`,
          );
        await maya.locator('td').nth(3).click();
        await page.waitForURL(/\/access\/people\/[^/]+$/);
        // Shots are taken while the dialog is open, with its answer on screen.
        const ask = async (shotName) => {
          await page.getByTestId('check-access').click();
          const dialog = page.getByRole('dialog');
          await dialog.getByTestId('check-requested').fill('m.okafor@harborpine.example');
          const sent = page.waitForResponse((r) => r.url().endsWith('/v1/access/check'), { timeout: 30_000 });
          await dialog.getByTestId('check-run').click();
          await sent;
          const result = dialog.getByTestId('check-result');
          if (
            !(await result.waitFor({ timeout: 20_000 }).then(
              () => true,
              () => false,
            ))
          )
            throw new Error(`no result: ${(await dialog.innerText()).replace(/\s+/g, ' ').slice(0, 300)}`);
          const out = { allowed: await result.getAttribute('data-allowed'), said: (await result.innerText()).replace(/\s+/g, ' ') };
          if (shotName) {
            for (const width of [1280, 400]) {
              await page.setViewportSize({ width, height: 800 });
              await page.waitForTimeout(600);
              await page.screenshot({ path: join(SHOTS, `${shotName}-${width}.png`) });
            }
            await page.setViewportSize({ width: 1280, height: 800 });
          }
          await page.keyboard.press('Escape');
          return out;
        };
        // Maya, a Reviewer, asked for this herself and her role lacks Approvals · decide: refused. A workspace admin ticks the
        // cell on the Reviewer role (Access › Roles) and the same check now allows it.
        const before = await ask('access-check');
        const platform = `http://127.0.0.1:${PLATFORM_PORT}`;
        const token = (
          await (
            await fetch(`${platform}/v1/auth/sign-in`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ email: 'w.kamau@harborpine.example', password: 'northfield-demo' }),
            })
          ).json()
        ).data.token;
        const admin = { Authorization: `Bearer ${token}`, 'X-Team-Id': 'team_platform', 'Content-Type': 'application/json' };
        const roles = (await (await fetch(`${platform}/v1/roles?q=Reviewer`, { headers: admin })).json()).data;
        const reviewer = (roles.data ?? roles.items ?? roles).find((r) => r.builtin && r.name === 'Reviewer');
        const detail = (await (await fetch(`${platform}/v1/roles/${reviewer.id}`, { headers: admin })).json()).data;
        const grant = await fetch(`${platform}/v1/roles/${reviewer.id}/permissions`, {
          method: 'PUT',
          headers: admin,
          body: JSON.stringify({ permissions: [...detail.permissions.map(({ area, action, scope }) => ({ area, action, scope })), { area: 'approvals', action: 'decide', scope: 'all' }] }),
        });
        const after = await ask();
        check(
          "4 Check access answers by the services' own check: refused while the role lacks Approvals · decide, allowed once the cell is ticked",
          before.allowed === 'false' && /someone else has to decide/.test(before.said) && grant.status === 200 && after.allowed === 'true',
          { before, grant: grant.status, after },
        );
      });

      await step('5 A button the person may not use is shown locked, and its ⓘ says why and who can grant it', async () => {
        // James, a Builder of Operations, drafts an agent; Maya, a Reviewer there, opens it.
        const tokenOf = async (email) =>
          (
            await (
              await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ email, password: 'northfield-demo' }),
              })
            ).json()
          ).data.token;
        const made = await fetch(`http://127.0.0.1:${AGENTS_PORT}/v1/agents`, {
          method: 'POST',
          headers: { Authorization: `Bearer ${await tokenOf('j.richardson@harborpine.example')}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: 'Locked publish desk', role: 'Answers balance questions' }),
        });
        const agent = (await made.json()).data;
        if (made.status >= 300) throw new Error(`setup: creating the agent answered ${made.status}`);
        const maya = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
        maya.on('pageerror', (e) => errors.push(e.message));
        await maya.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await maya.getByLabel('Email').fill('m.okafor@harborpine.example');
        await maya.getByLabel('Password').fill('northfield-demo');
        await maya
          .getByRole('button', { name: /^Sign in/ })
          .first()
          .click();
        await maya.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
        await maya.goto(`${consoleUrl}/agents/${agent.id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const locked = maya.getByTestId('locked-agents-publish');
        // The page has a second locked button, Edit beside the owner: this ⓘ is the one beside Publish.
        const why = locked.locator('..').getByTestId('locked-why');
        if (
          !(await locked.waitFor({ timeout: 45_000 }).then(
            () => true,
            () => false,
          ))
        ) {
          const header = (
            await maya
              .getByTestId('page-header')
              .innerText()
              .catch(() => '')
          ).replace(/\s+/g, ' ');
          const detail = await (
            await fetch(`http://127.0.0.1:${AGENTS_PORT}/v1/agents/${agent.id}`, { headers: { Authorization: `Bearer ${await tokenOf('m.okafor@harborpine.example')}`, 'X-Team-Id': 'team_ops' } })
          ).json();
          throw new Error(`no locked Publish; header: ${header.slice(0, 200)}; canPublish ${detail.data?.canPublish}; versions ${JSON.stringify((detail.data?.versions ?? []).map((v) => v.state))}`);
        }
        const disabled = await locked.isDisabled();
        await why.hover();
        const tip = maya.getByTestId('locked-why-text').first();
        await tip.waitFor({ timeout: 15_000 });
        // The reason is the permission check's own; until it arrives the tip names the permission alone, so wait for who to ask.
        for (let i = 0; i < 20 && !/Ask /.test(await tip.innerText()); i++) await maya.waitForTimeout(500);
        const said = (await tip.innerText()).replace(/\s+/g, ' ');
        // Each shot hovers again: resizing or the wait above can close the tooltip.
        for (const width of [1280, 400]) {
          await maya.setViewportSize({ width, height: 800 });
          await maya.mouse.move(0, 0);
          // Focus opens the tooltip as a keyboard user would, and holds it open where a hover may not survive a resize.
          await maya.evaluate(() => document.activeElement instanceof HTMLElement && document.activeElement.blur());
          await maya.waitForTimeout(400);
          await why.focus();
          const open = await maya
            .locator('[data-testid="locked-why-text"][data-state$="open"]')
            .first()
            .waitFor({ state: 'visible', timeout: 8_000 })
            .then(
              () => true,
              () => false,
            );
          if (!open)
            throw new Error(
              `tooltip closed at ${width}: trigger ${await why.getAttribute('data-state')}; tips ${JSON.stringify(await maya.locator('[data-testid="locked-why-text"]').evaluateAll((els) => els.map((e) => [e.getAttribute('data-state'), getComputedStyle(e).visibility, e.getBoundingClientRect().width])))}; focused ${await maya.evaluate(() => document.activeElement?.getAttribute('data-testid'))}`,
            );
          await maya.waitForTimeout(400);
          await maya.screenshot({ path: join(SHOTS, `locked-why-${width}.png`) });
        }
        check(
          '5 A button the person may not use is shown locked, and its ⓘ says why and who can grant it',
          disabled && /cannot publish/.test(said) && /Builder/.test(said) && /Admin/.test(said) && /Ask /.test(said),
          { disabled, said },
        );
      });

      await step('6 A draft workflow the person may not publish shows Publish locked, with the same reason', async () => {
        // James saves a workflow draft in Operations; Maya, a Reviewer there, opens it.
        const tokenOf = async (email) =>
          (
            await (
              await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ email, password: 'northfield-demo' }),
              })
            ).json()
          ).data.token;
        const yaml = readFileSync(join(ROOT, 'services/agents-service/tests/fixtures/engine/basic.yaml'), 'utf8').replace('id: refund_check', 'id: uc267_locked_publish');
        const headers = { Authorization: `Bearer ${await tokenOf('j.richardson@harborpine.example')}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
        const made = await fetch(`http://127.0.0.1:${AGENTS_PORT}/v1/workflows/definitions`, { method: 'POST', headers, body: JSON.stringify({ yaml }) });
        if (made.status >= 300) throw new Error(`setup: saving the workflow answered ${made.status} ${(await made.text()).slice(0, 200)}`);
        const maya = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
        maya.on('pageerror', (e) => errors.push(e.message));
        await maya.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await maya.getByLabel('Email').fill('m.okafor@harborpine.example');
        await maya.getByLabel('Password').fill('northfield-demo');
        await maya
          .getByRole('button', { name: /^Sign in/ })
          .first()
          .click();
        await maya.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
        await maya.goto(`${consoleUrl}/workflows/definitions/uc267_locked_publish`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        const locked = maya.getByTestId('locked-workflows-publish');
        await locked.waitFor({ timeout: 45_000 });
        const disabled = await locked.isDisabled();
        await maya.getByTestId('locked-why').focus();
        const tip = maya.getByTestId('locked-why-text').first();
        await tip.waitFor({ timeout: 15_000 });
        for (let i = 0; i < 20 && !/Ask /.test(await tip.innerText()); i++) await maya.waitForTimeout(500);
        const said = (await tip.innerText()).replace(/\s+/g, ' ');
        await maya.screenshot({ path: join(SHOTS, 'locked-workflow-publish-1280.png') });
        check('6 A draft workflow the person may not publish shows Publish locked, with the same reason', disabled && /cannot publish/.test(said) && /Builder/.test(said) && /Ask /.test(said), { disabled, said });
      });

      // The team switcher of the page she is on; the team she is in already is left as it is.
      const toTeam = async (name) => {
        const switcher = page.getByRole('button', { name: /^Team: (?!loading).*\. Switch team$/ }).first();
        await switcher.waitFor({ timeout: 60_000 });
        if ((await switcher.getAttribute('aria-label')) === `Team: ${name}. Switch team`) return;
        await switcher.click();
        await page.getByRole('menuitem', { name: new RegExp(`^${name}`) }).first().click();
        await page.getByRole('button', { name: `Team: ${name}. Switch team` }).first().waitFor({ timeout: 30_000 });
      };
      // Holds `team`'s reads of `path`, then answers each as a service whose own store is down: `asked` settles once one
      // is waiting, `fail` lets them go, `stop` answers them for real again.
      const failing = async (path, team) => {
        let arrived;
        let release;
        const asked = new Promise((r) => (arrived = r));
        const gate = new Promise((r) => (release = r));
        const at = (u) => u.pathname === path;
        await page.route(at, async (route) => {
          if (route.request().method() !== 'GET' || route.request().headers()['x-team-id'] !== team) return route.continue();
          arrived();
          await gate;
          await route.fulfill({ response: await route.fetch(), status: 503, json: { error: { code: 'store_unavailable', message: 'The list is not available right now.' } } });
        });
        return { asked, fail: () => release(), stop: () => page.unroute(at) };
      };
      const shown = (locator, ms = 15_000) => locator.first().waitFor({ timeout: ms }).then(() => true, () => false);

      await step('7 A list that cannot load after a team switch says so and shows no row of the team she left; Try again shows the new team', async () => {
        await page.goto(`${consoleUrl}/govern/access`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await toTeam('Operations');
        const maya = page.getByRole('row', { name: /Maya Okafor/ });
        await maya.waitFor({ timeout: 60_000 });
        const members = await failing('/v1/settings/members', 'team_platform');
        await toTeam('Platform');
        await Promise.race([members.asked, page.waitForTimeout(30_000).then(() => Promise.reject(new Error('the new team’s members were never asked for')))]);
        await page.waitForTimeout(500);
        const waiting = await maya.count();
        members.fail();
        const unavailable = page.getByText('Couldn’t load members', { exact: true });
        const lastResults = page.getByText('Showing the last results that loaded.');
        await shown(unavailable.or(lastResults));
        const failed = { rows: await maya.count(), oldResults: await lastResults.count() };
        const said = await shown(unavailable, 5_000);
        await shoot('members-unavailable-after-switch');
        await members.stop();
        const again = page.getByRole('button', { name: 'Try again', exact: true }).first();
        if (await shown(again, 5_000)) await again.click();
        const own = await shown(page.getByRole('row', { name: /Wanjiru Kamau/ }));
        const after = await maya.count();
        check('7 A list that cannot load after a team switch says so and shows no row of the team she left; Try again shows the new team', waiting === 0 && said && failed.rows === 0 && failed.oldResults === 0 && own && after === 0, { rowsWhileLoading: waiting, said, failed, own, rowsAfter: after });
      });

      await step('9 Back on a team whose list she had open, the list holds that team’s own rows and none of the team she left', async () => {
        await page.goto(`${consoleUrl}/govern/access`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await toTeam('Platform');
        const own = page.getByRole('row', { name: /Wanjiru Kamau/ });
        const maya = page.getByRole('row', { name: /Maya Okafor/ });
        await own.waitFor({ timeout: 60_000 });
        await toTeam('Operations');
        await maya.waitFor({ timeout: 60_000 });
        const members = await failing('/v1/settings/members', 'team_platform');
        await toTeam('Platform');
        await Promise.race([members.asked, page.waitForTimeout(30_000).then(() => Promise.reject(new Error('the team’s members were never asked for again')))]);
        await page.waitForTimeout(500);
        const waiting = { own: await own.count(), left: await maya.count() };
        members.fail();
        await page.waitForTimeout(1500);
        const failed = { own: await own.count(), left: await maya.count() };
        await shoot('members-back-on-a-team');
        await members.stop();
        check('9 Back on a team whose list she had open, the list holds that team’s own rows and none of the team she left', waiting.own === 1 && waiting.left === 0 && failed.own === 1 && failed.left === 0, { waiting, failed });
      });

      await step('8 A picker whose choices cannot load after a team switch says so and offers no choice of the team she left', async () => {
        const session = await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: 'p.shah@harborpine.example', password: 'northfield-demo' }) })).json();
        const SECRET = 'OPERATIONS_MAIL_PASSWORD';
        const made = await fetch(`http://127.0.0.1:${TOOLS_PORT}/v1/secrets`, { method: 'POST', headers: { Authorization: `Bearer ${session.data.token}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' }, body: JSON.stringify({ name: SECRET, value: 'not-a-password' }) });
        if (!made.ok) throw new Error(`setup: the secret was refused (${made.status} ${(await made.text()).slice(0, 200)})`);
        // Connect a mailbox stays open across the switch, with what was typed; its password is one of the team's secrets.
        await page.goto(`${consoleUrl}/build/channels/email/connect`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await toTeam('Operations');
        await page.getByTestId('connect-mailbox-submit').click();
        const picker = page.getByTestId('connect-page-secret');
        await picker.click();
        const old = page.getByRole('option', { name: SECRET });
        await old.waitFor({ timeout: 30_000 });
        await page.keyboard.press('Escape');
        const secrets = await failing('/v1/secrets', 'team_platform');
        await toTeam('Platform');
        await picker.click();
        await Promise.race([secrets.asked, page.waitForTimeout(30_000).then(() => Promise.reject(new Error('the new team’s secrets were never asked for')))]);
        await page.waitForTimeout(500);
        const waiting = { choices: await old.count(), searching: await page.getByText('Searching…').count() };
        secrets.fail();
        const said = await shown(page.getByTestId('connect-page-secret-error').getByText('Couldn’t search. Try again.'));
        const choices = await old.count();
        await page.screenshot({ path: join(SHOTS, 'secrets-unavailable-after-switch-1280.png') });
        await secrets.stop();
        check('8 A picker whose choices cannot load after a team switch says so and offers no choice of the team she left', waiting.choices === 0 && waiting.searching === 1 && said && choices === 0, { waiting, said, choices });
      });

      check('no page errors', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  { platform: true, tools: {} },
);
finish();
