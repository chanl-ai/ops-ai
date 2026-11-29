// uc-agents-2 an agent is applied from a spec file, ui layer: docs/usecases/agents-service/an-agent-is-applied-from-a-spec-file.md,
// steps 20 to 24. Headless Chromium against the console with platform sign-in. A builder opens the agent's Loop tab,
// where each kind the loops route lists is one card and a kind this release cannot run is disabled with its reason;
// choosing a kind saves the spec's loop through PUT /spec with the version read, and no PATCH is sent. Helpers adds an
// agent the same way. A save from a copy someone else replaced shows the newer-copy notice, and a viewer sees the
// tabs read only and is refused on PUT /spec.
import { approvePublishRequest, asRole, check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { JAMES, PASSWORD, agents, as } from '../../lib/workflow_ui.mjs';

const VIEWER = 'r.menon@harborpine.example';
const SHOTS = evidenceDir('uc-agents-2', 'ui');
mkdirSync(SHOTS, { recursive: true });
const armed = (p) => (p.catch(() => undefined), p);
const seen = (locator, ms = 30_000) => locator.first().waitFor({ timeout: ms }).then(() => true, () => false);
const tag = () => Math.random().toString(36).slice(2, 6);

await withUiStack(
  async (consoleUrl) => {
    const J = await as(JAMES);
    const make = async (name) => {
      const r = await fetch(`${agents}/v1/agents`, { method: 'POST', headers: J, body: JSON.stringify({ name, role: 'Answers claims questions' }) });
      const a = (await r.json()).data;
      if (!a?.id) throw new Error(`setup: ${name} was not created (${r.status})`);
      return a;
    };
    const agent = await make(`Claims desk ${tag()}`);
    const helper = await make(`Policy lookup ${tag()}`);
    // A helper must be published: the spec refuses an unpublished one, and the picker offers published agents only.
    const asked = await fetch(`${agents}/v1/agents/${helper.id}/publish-requests`, { method: 'POST', headers: J, body: JSON.stringify({ version: helper.version, note: 'uc-agents-2' }) });
    if (!asked.ok) throw new Error(`setup: publishing ${helper.name} was refused (${asked.status})`);
    await approvePublishRequest((await asked.json()).data, await asRole('approver', 'team_ops'));
    const readSpec = async (h = J) => (await (await fetch(`${agents}/v1/agents/${agent.id}/spec`, { headers: h })).json()).data;
    const kinds = (await (await fetch(`${agents}/v1/agents/loops`, { headers: J })).json()).data ?? [];
    const later = kinds.find((k) => !k.available);
    // Supervisor, so step 22's helper may be used as a tool: the spec allows that only under auto or supervisor.
    const pick = kinds.find((k) => k.available && k.kind === 'supervisor') ?? kinds.find((k) => k.available && k.kind !== 'auto');

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      const sent = [];
      page.on('request', (r) => r.url().startsWith(`${agents}/v1/agents/${agent.id}`) && ['PATCH', 'PUT'].includes(r.method()) && sent.push([r.method(), new URL(r.url()).pathname, JSON.parse(r.postData() ?? '{}')]));
      const shoot = async (name) => {
        for (const [width, height] of [[390, 844], [1440, 900]]) {
          await page.setViewportSize({ width, height });
          await page.screenshot({ path: join(SHOTS, `${name}-${width}.png`), fullPage: true });
        }
      };
      const specPut = () => armed(page.waitForResponse((r) => r.request().method() === 'PUT' && new URL(r.url()).pathname === `/v1/agents/${agent.id}/spec`, { timeout: 60_000 }));

      // 8 Loop shows one card per kind the route lists; a kind this release cannot run is disabled with its reason.
      await page.goto(`${consoleUrl}/build/agents/${agent.id}/loop`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const cardsShown = await seen(page.getByTestId(`agent-loop-card-${kinds[0]?.kind}`), 120_000);
      const cards = await page.locator('[data-testid^="agent-loop-card-"]').count();
      const laterCard = page.getByTestId(`agent-loop-card-${later?.kind}`);
      const laterOff = !!later && (await laterCard.getAttribute('data-available')) === 'false' && (await laterCard.getByRole('radio').isDisabled());
      const reasonShown = !!later && (await laterCard.innerText()).includes(later.unavailableReason ?? '\u0000');
      await shoot('agent-loop');
      check('8 the Loop tab shows one card per kind the loops route lists, and a kind not in this release is disabled with its reason', cardsShown && cards === kinds.length && laterOff && reasonShown, { cards, kinds: kinds.length, later: later?.kind, laterOff, reasonShown });

      // 9 Choosing a kind and saving sends PUT /spec with the version and digest read, changing only the loop; no PATCH.
      const before = await readSpec();
      await page.getByTestId(`agent-loop-card-${pick?.kind}`).click();
      const put = specPut();
      await page.getByTestId('agent-loop-save').click();
      const res = await put;
      const body = res ? JSON.parse(res.request().postData() ?? '{}') : {};
      const after = await readSpec();
      const { loop: _l, ...restBefore } = before.spec;
      const { loop: _m, ...restSent } = body.spec ?? {};
      check('9 saving the loop is one PUT /spec from the version read, changing only the loop, and no PATCH is sent', res?.status() === 200 && body.baseVersion === before.version && body.baseDigest === before.digest && JSON.stringify(restSent) === JSON.stringify(restBefore) && after.spec.loop?.kind === pick?.kind && !sent.some(([m]) => m === 'PATCH'), { status: res?.status(), base: [body.baseVersion, before.version], loop: after.spec.loop, sent: sent.map(([m, p]) => `${m} ${p}`) });

      // 10 Under a loop that runs without helpers, Add is off with the reason; under supervisor, Helpers starts empty and
      // adding an agent saves the spec's agents the same way, as a tool.
      const putLoop = async (kind) => {
        const cur = await readSpec();
        const r = await fetch(`${agents}/v1/agents/${agent.id}/spec`, { method: 'PUT', headers: J, body: JSON.stringify({ spec: { ...cur.spec, loop: { kind } }, baseVersion: cur.version, baseDigest: cur.digest }) });
        if (!r.ok) throw new Error(`setup: loop ${kind} was refused (${r.status})`);
      };
      await putLoop('single');
      await page.goto(`${consoleUrl}/build/agents/${agent.id}/helpers`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const noHelpersReason = await seen(page.getByTestId('agent-helpers-loop-reason'), 60_000);
      const addOffUnderSingle = await page.getByTestId('agent-helpers-add').getByRole('button', { name: /Add helper/ }).isDisabled();
      await putLoop(pick.kind);
      await page.reload({ waitUntil: 'domcontentloaded', timeout: 120_000 });
      const empty = await seen(page.getByTestId('agent-helpers-empty'), 60_000);
      const base = await readSpec();
      await page.getByTestId('agent-helpers-add').getByRole('button', { name: /Add helper/ }).first().click();
      await page.getByPlaceholder('Search agents').fill(helper.name);
      const hput = specPut();
      await page.getByRole('option', { name: new RegExp(helper.name) }).first().click({ timeout: 30_000 });
      const hres = await hput;
      const hbody = hres ? JSON.parse(hres.request().postData() ?? '{}') : {};
      const rowShown = await seen(page.getByTestId(`agent-helper-${helper.id}`));
      const named = (await readSpec()).spec.agents ?? [];
      await shoot('agent-helpers');
      // On a phone the row's Remove stays on screen without scrolling the table sideways.
      await page.setViewportSize({ width: 390, height: 844 });
      const removeBox = await page.getByTestId(`agent-helper-remove-${helper.id}`).boundingBox();
      const removeInReach = !!removeBox && removeBox.x >= 0 && removeBox.x + removeBox.width <= 390;
      await page.setViewportSize({ width: 1440, height: 900 });
      check('10 under a loop with no helpers Add is off with the reason; otherwise Helpers shows its empty state, and adding an agent is one PUT /spec naming it as a tool, shown as a row whose Remove is in reach at 390', noHelpersReason && addOffUnderSingle && empty && hres?.status() === 200 && hbody.baseVersion === base.version && named.length === 1 && named[0].id === helper.id && named[0].use === 'tool' && rowShown && removeInReach && !sent.some(([m]) => m === 'PATCH'), { noHelpersReason, addOffUnderSingle, empty, status: hres?.status(), named, rowShown, removeBox, said: hres && hres.status() !== 200 ? (await hres.text()).slice(0, 400) : undefined });

      // 11 A save made from a copy someone else replaced is refused, and the page says so instead of writing over it.
      await page.goto(`${consoleUrl}/build/agents/${agent.id}/loop`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await seen(page.getByTestId('agent-loop-card-auto'), 60_000);
      const theirs = await readSpec();
      const other = await fetch(`${agents}/v1/agents/${agent.id}/spec`, { method: 'PUT', headers: J, body: JSON.stringify({ spec: { ...theirs.spec, role: 'Answers claims and policy questions' }, baseVersion: theirs.version, baseDigest: theirs.digest }) });
      await page.getByTestId('agent-loop-card-auto').click();
      const sput = specPut();
      await page.getByTestId('agent-loop-save').click();
      const sres = await sput;
      const notice = await seen(page.getByTestId('agent-loop-newer-copy'));
      const kept = await readSpec();
      await shoot('agent-loop-newer-copy');
      check('11 saving over a newer copy answers 409 stale_base, the newer-copy notice shows, and their version stands', other.status === 200 && sres?.status() === 409 && notice && kept.digest !== theirs.digest && kept.spec.role === 'Answers claims and policy questions' && kept.spec.loop?.kind === pick?.kind, { other: other.status, status: sres?.status(), notice, kept: [kept.version, kept.spec.role, kept.spec.loop?.kind] });

      // 12 A viewer sees each tab read only, and PUT /spec as the viewer is refused.
      const V = await as(VIEWER);
      const vpage = await consoleSignIn(browser, consoleUrl, VIEWER, PASSWORD, errors);
      await vpage.goto(`${consoleUrl}/build/agents/${agent.id}/loop`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await seen(vpage.getByTestId('agent-loop-card-auto'), 60_000);
      const radiosOff = await vpage.locator('[data-testid^="agent-loop-card-"] [role="radio"]').evaluateAll((els) => els.length > 0 && els.every((e) => e.closest('fieldset')?.disabled || e.hasAttribute('disabled') || e.getAttribute('data-disabled') !== null));
      const noSave = (await vpage.getByTestId('agent-loop-save').count()) === 0;
      await vpage.goto(`${consoleUrl}/build/agents/${agent.id}/helpers`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await seen(vpage.getByTestId(`agent-helper-${helper.id}`), 60_000);
      const noAdd = (await vpage.getByTestId('agent-helpers-add').count()) === 0;
      const removeOff = await vpage.getByTestId(`agent-helper-remove-${helper.id}`).isDisabled();
      const reason = await seen(vpage.getByTestId('read-only-notice'), 10_000);
      const vs = await readSpec(V);
      const refused = await fetch(`${agents}/v1/agents/${agent.id}/spec`, { method: 'PUT', headers: V, body: JSON.stringify({ spec: vs.spec, baseVersion: vs.version, baseDigest: vs.digest }) });
      await vpage.setViewportSize({ width: 390, height: 844 });
      await vpage.screenshot({ path: join(SHOTS, 'agent-helpers-viewer-390.png'), fullPage: true });
      check('12 a viewer sees Loop and Helpers read only with the reason, and PUT /spec as them answers 403', vs.canEdit === false && radiosOff && noSave && noAdd && removeOff && reason && refused.status === 403, { canEdit: vs.canEdit, radiosOff, noSave, noAdd, removeOff, reason, status: refused.status });

      check('no page error was thrown', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);
finish();
