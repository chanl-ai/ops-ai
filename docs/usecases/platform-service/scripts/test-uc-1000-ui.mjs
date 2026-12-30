// uc-1000 a risk admin creates a project, ui layer: docs/usecases/platform-service/a-risk-admin-creates-a-project.md.
// A stack on saved risk data (OPS_RISK_SOURCE=stored) with the Policy library made and one project saved. On a lane
// (OPS_LANE_CONSOLE_URL) `make demo-risk` left both; on the stack this script starts it makes them itself as Priya through
// the public routes, since demo-risk refuses a stack with no real model. Priya,
// an admin, reads the Portfolio: four tiles counted on the server (Projects, High or critical, Open risks, Median days to
// sign-off), at 1440 and 390, and no Not tracked yet card. She then asks the Policy
// library from the Portfolio. The Ask route is slowed, failed or altered in the browser only, so each case is certain:
// she closes the sheet while an answer is written and finds it there on reopening; a failed answer is asked again on
// its own turn with Try again; an answer the model did not write says so and why; a reload while an answer is on its
// way leaves Try again, not a spinner. Screenshots go to evidenceDir('1000', 'uc').
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { KB_PORT, check, chromium, consoleSignIn, evidenceDir, finish, uiTarget, withUiStack } from '@ops-ai/usecase-runner/harness';

const ADMIN = 'p.shah@harborpine.example';
const PASSWORD = 'northfield-demo';
// The project steps 9 and 12 open by id, as `make demo-risk` names it.
const CARD_PROJECT = { id: 'rp_demo_card_limits', name: 'Card credit limit model', kind: 'model', usesAi: true };
const POLICY_PAGE = {
  title: 'Vendor model change policy',
  text:
    '## Vendor model changes\nWhen a vendor changes the model behind a feature we use, the business owner must notify Model Risk within 10 business days. ' +
    'Model Risk re-runs the validation tests before the change goes live.',
};
// A viewer in the same team: no access.manage, so no AI Risk.
const MEMBER = 'r.menon@harborpine.example';
const SHOTS = evidenceDir('1000', 'uc');
const ANSWERS = '**/v1/risk/answers';
const QUESTION = 'Who must tell Model Risk when a vendor changes its model?';

async function step(name, body, page) {
  try {
    await body();
  } catch (e) {
    await page?.screenshot({ path: join(SHOTS, `failed-${name.split(' ')[0]}.png`) }).catch(() => {});
    check(name, false, `${String(e).slice(0, 300)} at ${page?.url() ?? 'no page'}`);
  }
}

// The state the steps read, made before the browser signs in. Each call signs in again (uiTarget.headers), because
// making a knowledge base moves the permission version and the token before it is refused as permissions_changed.
async function seedRiskState() {
  const priya = uiTarget('admin', { email: ADMIN, password: PASSWORD });
  const send = async (base, path, body) => {
    const res = await fetch(`${base}${path}`, { method: 'POST', headers: await priya.headers(), body: JSON.stringify(body) });
    const text = await res.text();
    // 201 when made, 200 when a repeated create finds what is already saved.
    if (res.status !== 200 && res.status !== 201) throw new Error(`setup: POST ${path} answered ${res.status}: ${text.slice(0, 300)}`);
    return JSON.parse(text).data;
  };
  const kb = `http://127.0.0.1:${KB_PORT}`;
  const requestId = Array.from({ length: 20 }, () => 'abcdefghijklmnopqrstuvwxyz0123456789'[Math.floor(Math.random() * 36)]).join('');
  const library = await send(priya.platform, '/v1/risk/corpus', { requestId });
  await send(kb, `/v1/knowledge-bases/${library.kbId}/pages`, POLICY_PAGE);
  await send(priya.platform, '/v1/risk/projects', CARD_PROJECT);
}

// A project with a saved assessment, so Request sign-off has something to send; made through the public routes.
const SIGN_OFF = '**/v1/risk/projects/*/sign-off';
const LOWEST = { decides: 'internal', personalData: 'no', actsOnOutput: 'advice', vendorModel: 'no', reach: 'under_100' };
const tag = (prefix, n) => `${prefix}_${Array.from({ length: n }, () => 'abcdefghijklmnopqrstuvwxyz0123456789'[Math.floor(Math.random() * 36)]).join('')}`;
async function seedAssessedProject() {
  const priya = uiTarget('admin', { email: ADMIN, password: PASSWORD });
  const send = async (path, body) => {
    const res = await fetch(`${priya.platform}${path}`, { method: 'POST', headers: await priya.headers(), body: JSON.stringify(body) });
    const text = await res.text();
    if (res.status !== 200 && res.status !== 201) throw new Error(`setup: POST ${path} answered ${res.status}: ${text.slice(0, 300)}`);
    return JSON.parse(text).data;
  };
  const project = await send('/v1/risk/projects', { id: tag('rp', 12), name: 'Edit and send model', kind: 'model', usesAi: true });
  await send(`/v1/risk/projects/${project.id}/assessments`, { id: tag('ra', 12), answers: LOWEST });
  return project;
}

// OPS_LANE_CONSOLE_URL: a lane's own running stack that `make demo-risk` seeded, used as it is; else the harness starts
// one and seeds it (with OPS_USECASE_BASE_URL, a deployed one is used as it is).
const lane = process.env.OPS_LANE_CONSOLE_URL?.replace(/\/+$/, '');
const run = lane
  ? (body) => body(lane)
  : (body) =>
      withUiStack(
        async (consoleUrl, stack) => {
          if (!process.env.OPS_USECASE_BASE_URL) await seedRiskState();
          return body(consoleUrl, stack);
        },
        { platform: true, platformEnv: { OPS_FLAGS: JSON.stringify(['risk_area']), OPS_RISK_SOURCE: 'stored' } },
      );

await run(
  async (consoleUrl) => {
    mkdirSync(SHOTS, { recursive: true });
    const errors = [];
    const browser = await chromium.launch();
    try {
      const page = await consoleSignIn(browser, consoleUrl, ADMIN, PASSWORD, errors);
      const sheet = page.getByTestId('risk-ask-corpus-sheet');
      const open = async () => {
        await page.getByTestId('risk-ask-corpus').click();
        await sheet.waitFor({ timeout: 30_000 });
      };
      const close = async () => {
        await page.keyboard.press('Escape');
        await sheet.waitFor({ state: 'detached', timeout: 30_000 });
      };
      const ask = async (question) => {
        await sheet.getByTestId('risk-ask-question').fill(question);
        await sheet.getByTestId('risk-ask-question').press('Enter');
      };
      const settled = (turn) => turn.locator('[data-testid="risk-ask-answer"], [data-testid="risk-ask-no-answer"]').first();

      await step('1 the Portfolio shows the four counted tiles from the reply, and no Not tracked yet card', async () => {
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-portfolio').waitFor({ timeout: 60_000 });
        const portfolio = page.getByTestId('risk-portfolio');
        const priya = uiTarget('admin', { email: ADMIN, password: PASSWORD });
        const reply = JSON.parse(await (await fetch(`${priya.platform}/v1/risk/portfolio`, { headers: await priya.headers() })).text()).data;
        const s = reply.summary;
        const medianListed = (reply.notTracked ?? []).includes('medianDaysToSignOff');
        // Each tile's text is its label, its number and its footer, all from the reply the server sent.
        const tiles = {
          'Projects': [String(reply.projects.length), /uses AI/i],
          'High or critical': [String(s.highOrCritical), null],
          'Open risks': [String(s.openRisks), new RegExp(`${s.mitigationsOverdue}\\s+overdue`, 'i')],
          'Median days to sign-off': [medianListed ? null : String(s.medianDaysToSignOff), medianListed ? /No sign-offs yet/i : new RegExp(`${s.openQuestions}\\s+open question`, 'i')],
        };
        const read = async () => {
          const out = {};
          for (const [label, [number, footer]] of Object.entries(tiles)) {
            const text = await portfolio.getByText(label, { exact: true }).first().locator('xpath=../..').innerText().catch(() => '');
            out[label] = text.includes(label) && (number === null || text.includes(number)) && (footer === null || footer.test(text));
          }
          return out;
        };
        const wide = await read();
        const oldCard = (await page.getByTestId('risk-not-tracked').count()) + (await page.getByText('Not tracked yet').count());
        await page.screenshot({ path: join(SHOTS, 'portfolio-1440.png'), fullPage: true });
        await page.setViewportSize({ width: 390, height: 900 });
        const narrow = await read();
        await page.setViewportSize({ width: 1440, height: 900 });
        // The server's High or critical is the same number as the mix's critical plus high on any real data, so it is
        // altered in this browser only: a console that summed the mix would show the old number, not the server's.
        const told = reply.summary.highOrCritical + 37;
        await page.route('**/v1/risk/portfolio', async (route) => {
          const real = await route.fetch();
          const body = await real.json();
          body.data = { ...body.data, summary: { ...body.data.summary, highOrCritical: told } };
          await route.fulfill({ response: real, body: JSON.stringify(body) });
        });
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-portfolio').waitFor({ timeout: 60_000 });
        const tile = await portfolio.getByText('High or critical', { exact: true }).first().locator('xpath=../..').innerText().catch(() => '');
        await page.unroute('**/v1/risk/portfolio');
        const fromServer = tile.includes(String(told));
        const ok = oldCard === 0 && Object.values(wide).every(Boolean) && Object.values(narrow).every(Boolean) && fromServer;
        check('1 the Portfolio shows the four counted tiles from the reply, and no Not tracked yet card', ok, { oldCard, wide, narrow, fromServer, told, tile });
      }, page);

      await step('2 an answer written while the sheet is closed is there on reopening', async () => {
        await page.route(ANSWERS, async (route) => {
          await new Promise((r) => setTimeout(r, 4000));
          await route.continue().catch(() => {});
        });
        await open();
        const before = await sheet.getByTestId('risk-ask-turn').count();
        await ask(QUESTION);
        await sheet.getByTestId('risk-ask-turn').nth(before).waitFor({ timeout: 10_000 });
        await close();
        await page.waitForResponse(ANSWERS, { timeout: 90_000 });
        await page.unroute(ANSWERS);
        await open();
        const turn = sheet.getByTestId('risk-ask-turn').nth(before);
        const arrived = await settled(turn).waitFor({ timeout: 10_000 }).then(() => true, () => false);
        const spinning = await turn.getByRole('status').count();
        check('2 an answer written while the sheet is closed is there on reopening', arrived && spinning === 0, { arrived, spinning });
        await page.screenshot({ path: join(SHOTS, 'kept-after-reopen-1440.png') });
      }, page);

      await step('3 Try again asks a failed question again on its own turn', async () => {
        let failed = false;
        await page.route(ANSWERS, async (route) => {
          if (failed) return route.continue();
          failed = true;
          await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'knowledge_unavailable', message: 'Knowledge could not be reached.' } }) });
        });
        const before = await sheet.getByTestId('risk-ask-turn').count();
        await ask('Which policy covers model changes?');
        const turn = sheet.getByTestId('risk-ask-turn').nth(before);
        await turn.getByTestId('risk-ask-failed').waitFor({ timeout: 30_000 });
        await turn.getByTestId('risk-ask-try-again').click();
        const answered = await settled(turn).waitFor({ timeout: 90_000 }).then(() => true, () => false);
        const turns = await sheet.getByTestId('risk-ask-turn').count();
        await page.unroute(ANSWERS);
        check('3 Try again asks a failed question again on its own turn', answered && turns === before + 1, { answered, turns, before });
      }, page);

      await step('4 an answer the model did not write says so and why', async () => {
        await page.route(ANSWERS, async (route) => {
          const real = await route.fetch();
          const body = await real.json();
          body.data = { ...body.data, noAnswer: false, shape: 'passages', answerSkipped: 'timeout' };
          await route.fulfill({ response: real, body: JSON.stringify(body) });
        });
        const before = await sheet.getByTestId('risk-ask-turn').count();
        await ask('What does the vendor policy say about notice?');
        const notice = sheet.getByTestId('risk-ask-turn').nth(before).getByTestId('risk-ask-answer-skipped');
        const shown = await notice.waitFor({ timeout: 90_000 }).then(() => true, () => false);
        const words = shown ? await notice.innerText() : '';
        await page.unroute(ANSWERS);
        check('4 an answer the model did not write says so and why', shown && words.includes('took longer'), { shown, words });
      }, page);

      await step('5 a reload while an answer is on its way leaves Try again, not a spinner', async () => {
        await page.route(ANSWERS, () => new Promise(() => {}));
        const before = await sheet.getByTestId('risk-ask-turn').count();
        await ask('Is a vendor model change a material change?');
        await sheet.getByTestId('risk-ask-turn').nth(before).waitFor({ timeout: 10_000 });
        // Removed after the reload: removing it first lets the held question through, and a quick answer then lands
        // before the reload, leaving nothing in flight to test.
        await page.reload({ waitUntil: 'domcontentloaded' });
        await page.unroute(ANSWERS);
        await page.getByTestId('risk-portfolio').waitFor({ timeout: 60_000 });
        await open();
        const turn = sheet.getByTestId('risk-ask-turn').nth(before);
        const offered = await turn.getByTestId('risk-ask-try-again').waitFor({ timeout: 10_000 }).then(() => true, () => false);
        const spinning = await turn.getByRole('status').count();
        check('5 a reload while an answer is on its way leaves Try again, not a spinner', offered && spinning === 0, { offered, spinning });
        await page.screenshot({ path: join(SHOTS, 'reload-pending-1440.png') });
      }, page);

      await step('6 a project whose documents were deleted says so and turns its Ask off', async () => {
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        const href = await page.locator('a[href^="/risk/hub/"]').first().getAttribute('href', { timeout: 60_000 });
        // The project's base answers 404 in this browser only, as Knowledge does once the base is deleted.
        const BASE = '**/v1/knowledge-bases/kb_*';
        await page.route(BASE, (route) =>
          route.request().method() === 'GET'
            ? route.fulfill({ status: 404, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'not_found', message: 'Not found.' } }) })
            : route.continue(),
        );
        await page.goto(`${consoleUrl}${href}?tab=documents`, { waitUntil: 'domcontentloaded' });
        const tabSays = await page.getByTestId('risk-kb-gone').waitFor({ timeout: 60_000 }).then(() => true, () => false);
        await page.getByTestId('risk-ask-project').click();
        const projectSheet = page.getByTestId('risk-ask-project-sheet');
        const askSays = await projectSheet.getByTestId('risk-ask-documents-gone').waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const boxOff = await projectSheet.getByTestId('risk-ask-question').isDisabled();
        const link = projectSheet.getByRole('link', { name: 'Back to the Portfolio' });
        const toPortfolio = (await link.count()) ? await link.getAttribute('href') : null;
        await page.screenshot({ path: join(SHOTS, 'documents-gone-1440.png') });
        await page.unroute(BASE);
        check('6 a project whose documents were deleted says so and turns its Ask off', tabSays && askSays && boxOff && toPortfolio === '/risk', { tabSays, askSays, boxOff, toPortfolio });
      }, page);

      await step('7 the Portfolio Ask before a Policy library exists says to add policies first, with no permission code', async () => {
        // The team's library read and the Ask answer as they do before a library is made, in this browser only.
        const CORPUS = '**/v1/risk/corpus';
        await page.route(CORPUS, (route) =>
          route.request().method() === 'GET'
            ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { source: 'stored', kbId: null, state: 'none', documents: null } }) })
            : route.continue(),
        );
        await page.route(ANSWERS, (route) =>
          route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'corpus_not_set', message: 'No Policy library yet.' } }) }),
        );
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-portfolio').waitFor({ timeout: 60_000 });
        await open();
        const notice = sheet.getByTestId('risk-ask-no-library');
        const says = await notice.waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const words = says ? await notice.innerText() : '';
        const boxOff = await sheet.getByTestId('risk-ask-question').isDisabled();
        const link = sheet.getByRole('link', { name: 'Set up the Policy library' });
        const toSettings = (await link.count()) ? await link.getAttribute('href') : null;
        await page.screenshot({ path: join(SHOTS, 'no-library-1440.png') });
        await page.unroute(CORPUS);
        await page.unroute(ANSWERS);
        const ok = says && words.includes('Add your policies first') && !/\(\w+\.\w+\)/.test(words) && boxOff && toSettings === '/risk/library';
        check('7 the Portfolio Ask before a Policy library exists says to add policies first, with no permission code', ok, { says, words, boxOff, toSettings });
      }, page);

      await step('8 a team with no project sees three ordered first steps, not zeros', async () => {
        // The Portfolio answers as it does for a new team, in this browser only.
        const PORTFOLIO = '**/v1/risk/portfolio';
        await page.route(PORTFOLIO, async (route) => {
          const real = await route.fetch();
          const body = await real.json();
          body.data = { ...body.data, projects: [], businessLines: [] };
          await route.fulfill({ response: real, body: JSON.stringify(body) });
        });
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        const steps = page.getByTestId('risk-first-steps');
        const shown = await steps.waitFor({ timeout: 60_000 }).then(() => true, () => false);
        const order = shown ? await steps.locator('[data-testid^="risk-first-step-"]').evaluateAll((els) => els.map((e) => e.getAttribute('data-testid'))) : [];
        const tiles = await page.getByText('Risk level critical', { exact: true }).count();
        await page.screenshot({ path: join(SHOTS, 'first-steps-1440.png'), fullPage: true });
        await page.setViewportSize({ width: 390, height: 844 });
        const sideways = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
        await page.screenshot({ path: join(SHOTS, 'first-steps-390.png'), fullPage: true });
        await page.setViewportSize({ width: 1440, height: 1000 });
        // Step 1 in mock-v2 1a and 1b's words: the lane's library exists, then (answered in this browser) it does not.
        const first = page.getByTestId('risk-first-step-library');
        const made = { text: await first.innerText().catch(() => ''), button: await first.getByRole('link').innerText().catch(() => '') };
        const CORPUS_READ = '**/v1/risk/corpus';
        await page.route(CORPUS_READ, (route) =>
          route.request().method() === 'GET' ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { source: 'stored', kbId: null, state: 'none', documents: null } }) }) : route.continue(),
        );
        await page.reload({ waitUntil: 'domcontentloaded' });
        await first.waitFor({ timeout: 60_000 }).catch(() => {});
        await page.waitForLoadState('networkidle').catch(() => {});
        const none = { text: await first.innerText().catch(() => ''), button: await first.getByRole('link').innerText().catch(() => '') };
        await page.unroute(CORPUS_READ);
        await page.unroute(PORTFOLIO);
        const worded = made.text.includes('Policy library made') && made.button === 'Open library' && none.text.includes('Make the Policy library') && none.button === 'Make library';
        const ok = shown && order.join() === 'risk-first-step-library,risk-first-step-lines,risk-first-step-project' && tiles === 0 && !sideways && worded;
        check('8 a team with no project sees three ordered first steps, not zeros', ok, { shown, order, tiles, sideways, made, none });
      }, page);

      await step('9 a create refused because the agent already has a project links to that project', async () => {
        // The create answers as it does for a taken agent, in this browser only; the holder is the seeded card project.
        const CREATE = '**/v1/risk/projects';
        await page.route(CREATE, (route) =>
          route.request().method() === 'POST'
            ? route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'subject_taken', status: 409, message: 'That agent already has a risk project. Open that project instead.', details: { field: 'subject', projectId: 'rp_demo_card_limits' } } }) })
            : route.continue(),
        );
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-new-project-button').click({ timeout: 60_000 });
        await page.locator('#risk-project-name').fill('Second look');
        await page.getByRole('radio', { name: /Agent or workflow built here/ }).click();
        await page.locator('#risk-project-subject').click();
        await page.locator('[role="option"]:not([aria-disabled="true"])').first().click({ timeout: 30_000 });
        await page.getByTestId('risk-project-create').click();
        const link = page.getByTestId('risk-new-project-open-subject-project');
        const shown = await link.waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const href = shown ? await link.getAttribute('href') : null;
        await page.screenshot({ path: join(SHOTS, 'subject-taken-1440.png') });
        await page.unroute(CREATE);
        await page.keyboard.press('Escape');
        check('9 a create refused because the agent already has a project links to that project', href === '/risk/hub/rp_demo_card_limits', { shown, href });
      }, page);

      await step('10 a role that manages the team but not AI Risk sees one no-access message in its settings', async () => {
        // A custom role with team.manage and without risk.manage, the cell AI Risk is gated on: Priya's own permissions with that one cell taken out,
        // in this browser only. The page must refuse once, never show a card whose read the server refuses.
        const ME = '**/v1/me';
        const drop = (v) =>
          Array.isArray(v) ? v.filter((x) => !(x && x.area === 'risk' && x.action === 'manage')).map(drop) : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, drop(x)])) : v;
        await page.route(ME, async (route) => {
          const real = await route.fetch();
          await route.fulfill({ response: real, body: JSON.stringify(drop(await real.json())) });
        });
        await page.goto(`${consoleUrl}/settings/team/risk`, { waitUntil: 'domcontentloaded' });
        const refused = await page.getByTestId('query-forbidden').waitFor({ timeout: 60_000 }).then(() => true, () => false);
        const cards = await page.locator('[data-testid^="team-corpus-"]').count();
        const retries = await page.getByRole('button', { name: 'Retry' }).count();
        await page.screenshot({ path: join(SHOTS, 'settings-no-risk-cell-1440.png') });
        await page.unroute(ME);
        check('10 a role that manages the team but not AI Risk sees one no-access message in its settings', refused && cards === 0 && retries === 0, { refused, cards, retries });
      }, page);

      await step('11 a member without the AI Risk permission is refused its settings', async () => {
        const member = await consoleSignIn(browser, consoleUrl, MEMBER, PASSWORD, errors);
        await member.goto(`${consoleUrl}/settings/team/risk`, { waitUntil: 'domcontentloaded' });
        const refused = await member.getByTestId('query-forbidden').waitFor({ timeout: 60_000 }).then(() => true, () => false);
        const cards = await member.locator('[data-testid^="team-corpus-"]').count();
        await member.close();
        check('11 a member without the AI Risk permission is refused its settings', refused && cards === 0, { refused, cards });
      }, page);

      await step('11b a member refused AI Risk who reads Knowledge is pointed there, and one who cannot is not', async () => {
        const member = await consoleSignIn(browser, consoleUrl, MEMBER, PASSWORD, errors);
        const refusal = member.getByTestId('query-forbidden');
        const seen = {};
        // The pointer, on the area and on its settings page: the sentence and one link to Knowledge. The sentence shows
        // once the check for a risk base answers, so a person who reads Knowledge is read after that answer; one who
        // cannot read it sends no check.
        const pointer = async (path, checks = true) => {
          const answered = checks
            ? member.waitForResponse((r) => /\/v1\/knowledge-bases\?/.test(r.url()) && new URL(r.url()).searchParams.has('search'), { timeout: 60_000 }).then(() => true, () => false)
            : Promise.resolve(false);
          await member.goto(`${consoleUrl}${path}`, { waitUntil: 'domcontentloaded' });
          const refused = await refusal.waitFor({ timeout: 60_000 }).then(() => true, () => false);
          // After the answer the link draws on the next render; a stack with no risk base never draws it.
          if (refused && (await answered)) await refusal.locator('a[href="/data/knowledge"]').waitFor({ timeout: 5000 }).catch(() => {});
          // With no check expected, a broken gate would still draw the pointer late; let requests settle before counting.
          if (refused && !checks) {
            await member.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => {});
            await member.waitForTimeout(500);
          }
          const says = refused && /readable in Knowledge/.test(await refusal.innerText());
          const link = refused ? await refusal.locator('a[href="/data/knowledge"]').count() : 0;
          return { refused, says, link };
        };
        seen.area = await pointer('/risk');
        await member.screenshot({ path: join(SHOTS, 'member-refused-risk-1440.png') });
        await member.setViewportSize({ width: 390, height: 844 });
        await member.screenshot({ path: join(SHOTS, 'member-refused-risk-390.png') });
        await member.setViewportSize({ width: 1440, height: 900 });
        seen.settings = await pointer('/settings/team/risk');
        // Following it opens Knowledge, and the list it opens holds a risk document the sentence promised: waited for
        // until the list has loaded, so a refusal that arrives late still fails.
        await member.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await refusal.locator('a[href="/data/knowledge"]').click({ timeout: 30_000 }).catch(() => {});
        await member.waitForURL('**/data/knowledge', { timeout: 30_000 }).catch(() => {});
        const riskRow = member.getByRole('link', { name: /^(Risk: .+|Policy library)$/ }).first();
        const listed = await riskRow.waitFor({ timeout: 60_000 }).then(() => true, () => false);
        seen.opened = {
          url: new URL(member.url()).pathname,
          heading: await member.getByRole('heading', { name: 'Knowledge bases' }).count(),
          listed,
          refused: await refusal.count(),
        };
        // The same member with knowledge.view taken out, in this browser only: Knowledge would refuse too, so no pointer.
        const ME = '**/v1/me';
        const drop = (v) =>
          Array.isArray(v) ? v.filter((x) => !(x && x.area === 'knowledge' && x.action === 'view')).map(drop) : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, drop(x)])) : v;
        await member.route(ME, async (route) => {
          const real = await route.fetch();
          await route.fulfill({ response: real, body: JSON.stringify(drop(await real.json())) });
        });
        seen.noKnowledge = await pointer('/risk', false);
        await member.unroute(ME);
        await member.close();
        const ok =
          seen.area.refused && seen.area.says && seen.area.link === 1 &&
          seen.settings.refused && seen.settings.says && seen.settings.link === 1 &&
          seen.opened.url === '/data/knowledge' && seen.opened.heading === 1 && seen.opened.listed && seen.opened.refused === 0 &&
          seen.noKnowledge.refused && !seen.noKnowledge.says && seen.noKnowledge.link === 0;
        check('11b a member refused AI Risk who reads Knowledge is pointed there, and one who cannot is not', ok, seen);
      }, page);

      await step('12 risk pages use one word for each thing and name what each Ask searches', async () => {
        // Old words: the store's name for the library, Knowledge's internal noun, the rating's old names, a raw project id.
        const OLD = /\bcorpus\b|knowledge base|residual|\btier\b|\brp_[a-z0-9]+/i;
        const found = [];
        const asks = {};
        for (const [path, ask] of [['/risk', 'risk-ask-corpus'], ['/risk/hub/rp_demo_card_limits', 'risk-ask-project'], ['/risk/library', 'risk-ask-library']]) {
          await page.goto(`${consoleUrl}${path}`, { waitUntil: 'domcontentloaded' });
          await page.locator('main h1').first().waitFor({ timeout: 60_000 });
          // The title is there while the page still loads: the Ask button is what says it has.
          const button = page.getByTestId(ask);
          const there = await button.waitFor({ timeout: 60_000 }).then(() => true, () => false);
          const text = await page.locator('main').innerText();
          const hit = text.match(OLD);
          if (hit) found.push({ path, word: hit[0] });
          asks[path] = there ? (await button.innerText()).trim() : null;
        }
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-new-project-button').click({ timeout: 60_000 });
        const dialog = await page.getByTestId('risk-new-project').innerText();
        const dialogTitle = await page.getByRole('dialog').innerText();
        const hit = `${dialog}\n${dialogTitle}`.match(OLD);
        if (hit) found.push({ path: 'New project', word: hit[0] });
        await page.keyboard.press('Escape');
        const named = asks['/risk'] === 'Ask library' && asks['/risk/hub/rp_demo_card_limits'] === 'Ask project' && asks['/risk/library'] === 'Ask library';
        check('12 risk pages use one word for each thing and name what each Ask searches', found.length === 0 && named, { found, asks });
      }, page);

      await step('13 the Policy library page has its own address and draws each state as mock-v2 does', async () => {
        // Each state is the corpus read answered in this browser only; the library's real base is not touched.
        const READ = '**/v1/risk/corpus';
        const ME = '**/v1/me';
        const answer = async (data) => {
          await page.unroute(READ).catch(() => {});
          await page.route(READ, (route) =>
            route.request().method() === 'GET' ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { source: 'stored', documents: null, ...data } }) }) : route.continue(),
          );
        };
        const at = async (path) => {
          await page.goto(`${consoleUrl}${path}`, { waitUntil: 'domcontentloaded' });
          await page.locator('main h1').first().waitFor({ timeout: 60_000 });
          await page.waitForLoadState('networkidle').catch(() => {});
          return page.locator('main');
        };
        const seen = {};
        let main;
        // The old address answers one redirect before any page renders, and keeps the query (a link to a tab).
        const hop = await page.request.get(`${consoleUrl}/risk/corpus?tab=sources`, { maxRedirects: 0 });
        seen.oldAddress = { status: hop.status(), to: hop.headers().location ?? null };
        await page.goto(`${consoleUrl}/risk/corpus?tab=sources`, { waitUntil: 'domcontentloaded' });
        await page.waitForURL((u) => u.pathname === '/risk/library', { timeout: 30_000 }).catch(() => {});
        seen.oldAddress.landed = new URL(page.url()).pathname + new URL(page.url()).search;

        // 4a: the library with its documents, read from the lane's real library. Then 390 wide, with no sideways scroll.
        main = await at('/risk/library');
        await main.getByRole('tab', { name: /Documents/ }).waitFor({ timeout: 60_000 }).catch(() => {});
        await page.waitForLoadState('networkidle').catch(() => {});
        seen.list = {
          tabs: await main.getByRole('tab').allInnerTexts(),
          rows: await main.locator('table tbody tr').count(),
          askOn: await main.getByTestId('risk-ask-library').isEnabled().catch(() => null),
        };
        await page.screenshot({ path: join(SHOTS, 'library-list-1440.png') });
        await page.setViewportSize({ width: 390, height: 844 });
        await page.waitForTimeout(300);
        seen.list.sideways390 = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
        await page.screenshot({ path: join(SHOTS, 'library-list-390.png'), fullPage: true });
        await page.setViewportSize({ width: 1440, height: 1000 });

        // 4e: while the library is read the page draws its shape, not an empty or error state. A fresh sign-in, because
        // this browser already holds the library from the visit above and shows it at once.
        const fresh = await consoleSignIn(browser, consoleUrl, ADMIN, PASSWORD, errors);
        await fresh.route(READ, async (route) => {
          if (route.request().method() !== 'GET') return route.continue();
          await new Promise((r) => setTimeout(r, 4000));
          await route.continue().catch(() => {});
        });
        await fresh.goto(`${consoleUrl}/risk/library`, { waitUntil: 'domcontentloaded' });
        await fresh.locator('main h1').first().waitFor({ timeout: 60_000 });
        // The header paints before the body; the read is held four seconds, so the shape has time to appear.
        await fresh.locator('main [data-slot="skeleton"]').first().waitFor({ timeout: 3000 }).catch(() => {});
        seen.loading = {
          skeleton: await fresh.locator('main [data-testid$="skeleton"], main [data-slot="skeleton"]').count(),
          empty: await fresh.getByTestId('risk-library-empty').count(),
        };
        await fresh.close();

        // A member without AI Risk is refused the page by its address.
        const member = await consoleSignIn(browser, consoleUrl, MEMBER, PASSWORD, errors);
        await member.goto(`${consoleUrl}/risk/library`, { waitUntil: 'domcontentloaded' });
        seen.member = {
          refused: await member.getByTestId('query-forbidden').waitFor({ timeout: 60_000 }).then(() => true, () => false),
          library: await member.getByTestId('risk-ask-library').count(),
        };
        await member.close();

        await answer({ kbId: null, state: 'none' });
        main = await at('/risk/library');
        seen.none = { title: (await main.getByTestId('risk-library-empty').innerText().catch(() => '')).split('\n')[0], make: await main.getByRole('button', { name: 'Make the Policy library', exact: true }).count() };
        await page.screenshot({ path: join(SHOTS, 'library-none-1440.png') });

        // A role with AI Risk but not team.manage: told who can make it, offered nothing.
        const drop = (v) =>
          Array.isArray(v) ? v.filter((x) => !(x && x.area === 'team' && x.action === 'manage')).map(drop) : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, drop(x)])) : v;
        await page.route(ME, async (route) => {
          const real = await route.fetch();
          await route.fulfill({ response: real, body: JSON.stringify(drop(await real.json())) });
        });
        main = await at('/risk/library');
        const cannot = await main.getByTestId('risk-library-empty').innerText().catch(() => '');
        seen.cannot = { title: cannot.split('\n')[0], buttons: await main.getByTestId('risk-library-empty').getByRole('button').count() };
        await page.unroute(ME);

        await answer({ kbId: 'kb_gone_library', state: 'missing' });
        main = await at('/risk/library');
        seen.missing = { says: (await main.getByRole('alert').innerText().catch(() => '')).includes('The Policy library was deleted in Knowledge.'), again: await main.getByRole('button', { name: 'Make the Policy library again', exact: true }).count() };

        await answer({ kbId: 'kb_empty_library', state: 'ready', documents: 0 });
        main = await at('/risk/library');
        seen.emptyAskOff = await main.getByTestId('risk-ask-library').isDisabled().catch(() => null);
        await page.screenshot({ path: join(SHOTS, 'library-empty-1440.png') });
        await page.unroute(READ);

        // The Portfolio's first step and the Settings card both lead here.
        await at('/settings/team/risk');
        seen.settingsLink = await page.getByTestId('team-corpus-link').getAttribute('href').catch(() => null);

        const ok =
          seen.oldAddress.status === 307 && seen.oldAddress.to?.endsWith('/risk/library?tab=sources') && seen.oldAddress.landed === '/risk/library?tab=sources' &&
          seen.list.tabs.some((t) => t.startsWith('Documents')) && seen.list.tabs.some((t) => t.startsWith('Sources')) && seen.list.rows > 0 && seen.list.askOn === true && !seen.list.sideways390 &&
          seen.loading.skeleton > 0 && seen.loading.empty === 0 &&
          seen.member.refused && seen.member.library === 0 &&
          seen.none.title === 'No Policy library yet' && seen.none.make === 1 &&
          seen.cannot.title === 'Only a team admin makes the Policy library' && seen.cannot.buttons === 0 &&
          seen.missing.says && seen.missing.again === 1 &&
          seen.emptyAskOff === true &&
          seen.settingsLink === '/risk/library';
        check('13 the Policy library page has its own address and draws each state as mock-v2 does', ok, seen);
      }, page);

      await step('14 New project adds a business line typed in the dialog, and only a team admin is offered that', async () => {
        // mock-v2 5b and 5g. The lines come from the risk route; the create is caught in this browser, so nothing is
        // saved on the lane, and its body shows the new line went with the project.
        const LINES = '**/v1/risk/business-lines';
        const CREATE = '**/v1/risk/projects';
        const ME = '**/v1/me';
        const seen = { linesRead: false };
        let sent = null;
        await page.route(LINES, (route) => {
          if (route.request().method() !== 'GET') return route.continue();
          seen.linesRead = true;
          return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { data: ['Retail lending'] } }) });
        });
        await page.route(CREATE, (route) => {
          if (route.request().method() !== 'POST') return route.continue();
          sent = JSON.parse(route.request().postData() ?? '{}');
          return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'knowledge_unavailable', status: 503, message: 'Knowledge could not be reached.' } }) });
        });
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-new-project-button').click({ timeout: 60_000 });
        await page.locator('#risk-project-name').fill('Suitability checker');
        await page.getByRole('radio', { name: /Something else/ }).click();
        await page.locator('#risk-project-line').click();
        const NEW = `Wealth advisory ${Math.random().toString(36).slice(2, 6)}`;
        await page.getByTestId('risk-project-line-search').fill(NEW);
        const add = page.getByRole('option', { name: `Add “${NEW}” as a business line` });
        seen.offered = await add.waitFor({ timeout: 15_000 }).then(() => true, () => false);
        await page.screenshot({ path: join(SHOTS, 'new-project-add-line-1440.png') });
        if (seen.offered) await add.click();
        seen.chosen = (await page.locator('#risk-project-line').innerText()).trim();
        seen.hint = await page.getByTestId('risk-new-project').innerText();
        await page.getByTestId('risk-project-create').click();
        await page.getByTestId('risk-new-project-error').waitFor({ timeout: 30_000 }).catch(() => {});
        seen.sentLine = sent?.businessLine ?? null;
        await page.keyboard.press('Escape');
        await page.getByRole('button', { name: 'Discard' }).click({ timeout: 5000 }).catch(() => {});
        await page.unroute(CREATE);

        // 5g: no lines, and the person cannot add one: the field is off and says who can.
        await page.unroute(LINES);
        await page.route(LINES, (route) =>
          route.request().method() === 'GET' ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { data: [] } }) }) : route.continue(),
        );
        const drop = (v) =>
          Array.isArray(v) ? v.filter((x) => !(x && x.area === 'team' && x.action === 'manage')).map(drop) : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, drop(x)])) : v;
        await page.route(ME, async (route) => {
          const real = await route.fetch();
          await route.fulfill({ response: real, body: JSON.stringify(drop(await real.json())) });
        });
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-new-project-button').click({ timeout: 60_000 });
        seen.off = await page.locator('#risk-project-line').isDisabled();
        seen.offHint = (await page.getByTestId('risk-new-project').innerText()).includes('Only a team admin adds business lines.');
        await page.screenshot({ path: join(SHOTS, 'new-project-no-lines-1440.png') });
        await page.keyboard.press('Escape');
        await page.unroute(ME);
        await page.unroute(LINES);

        const ok =
          seen.linesRead && seen.offered && seen.chosen === NEW && seen.hint.includes('Added to this team’s business lines when you create the project.') &&
          seen.sentLine === NEW && seen.off === true && seen.offHint;
        check('14 New project adds a business line typed in the dialog, and only a team admin is offered that', ok, { ...seen, hint: undefined });
      }, page);

      await step('15 at 390 New project names no placeholder base and shows the whole add row', async () => {
        const seen = {};
        await page.setViewportSize({ width: 390, height: 844 });
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-new-project-button').click({ timeout: 60_000 });
        const dialog = page.getByRole('dialog');
        seen.placeholder = (await dialog.innerText()).includes('project name');
        await page.locator('#risk-project-line').scrollIntoViewIfNeeded();
        await page.locator('#risk-project-line').click();
        const NEW = 'Wealth advisory and private banking';
        await page.getByTestId('risk-project-line-search').fill(NEW);
        const add = page.getByTestId('risk-project-line-add');
        await add.waitFor({ timeout: 15_000 });
        // Every child of the row fits: a cut label is wider than the box that shows it.
        seen.cut = await add.evaluate((el) => [...el.querySelectorAll('span')].some((s) => s.scrollWidth > s.clientWidth + 1));
        await page.screenshot({ path: join(SHOTS, 'new-project-add-line-390.png') });
        await page.keyboard.press('Escape');
        await page.keyboard.press('Escape');
        await page.setViewportSize({ width: 1440, height: 1000 });
        check('15 at 390 New project names no placeholder base and shows the whole add row', !seen.placeholder && !seen.cut, seen);
      }, page);

      await step('16 New project is given to a teammate picked by name, and its hub names that owner', async () => {
        const seen = {};
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-new-project-button').click({ timeout: 60_000 });
        const NAME = `Vendor model review ${Math.random().toString(36).slice(2, 6)}`;
        await page.locator('#risk-project-name').fill(NAME);
        await page.getByRole('radio', { name: /Something else/ }).click();
        seen.before = (await page.locator('#risk-project-owner').innerText()).trim();
        await page.locator('#risk-project-owner').click();
        const search = page.getByTestId('risk-project-owner-search');
        // A name no teammate has: the list says so rather than showing nothing.
        await search.fill('Zzyzx');
        seen.noMatch = await page.getByText('No one in this team matches.').waitFor({ timeout: 15_000 }).then(() => true, () => false);
        await page.screenshot({ path: join(SHOTS, 'new-project-owner-no-match-1440.png') });
        await search.fill('Richardson');
        const pick = page.getByRole('option', { name: /James Richardson/ });
        seen.offered = await pick.waitFor({ timeout: 15_000 }).then(() => true, () => false);
        await page.screenshot({ path: join(SHOTS, 'new-project-owner-list-1440.png') });
        if (seen.offered) await pick.click();
        seen.chosen = (await page.locator('#risk-project-owner').innerText()).trim();
        for (const w of [1440, 390]) {
          await page.setViewportSize({ width: w, height: w === 390 ? 844 : 1000 });
          await page.locator('#risk-project-owner').scrollIntoViewIfNeeded();
          await page.waitForTimeout(400);
          await page.screenshot({ path: join(SHOTS, `new-project-owner-${w}.png`) });
        }
        await page.setViewportSize({ width: 390, height: 844 });
        await page.locator('#risk-project-owner').click();
        await search.waitFor({ state: 'visible', timeout: 15_000 });
        await search.fill('Richardson');
        await pick.waitFor({ state: 'visible', timeout: 15_000 }).catch(() => {});
        // The list fades in; a shot taken during the fade shows it half drawn.
        await page.waitForTimeout(400);
        await page.screenshot({ path: join(SHOTS, 'new-project-owner-list-390.png') });
        await page.keyboard.press('Escape');
        await page.setViewportSize({ width: 1440, height: 1000 });
        await page.getByTestId('risk-project-create').click();
        await page.waitForURL(/\/risk\/hub\//, { timeout: 60_000 });
        seen.owner = await page.getByTestId('risk-hub-owner').innerText({ timeout: 60_000 }).catch(() => '');
        const ok = seen.before.startsWith('You') && seen.noMatch && seen.offered && seen.chosen === 'James Richardson' && seen.owner.includes('James Richardson');
        check('16 New project is given to a teammate picked by name, and its hub names that owner', ok, seen);
      }, page);

      await step('18 only a team admin deletes a project, after confirming, and its page is gone', async () => {
        const seen = {};
        // A route an earlier failed step left behind would catch this create too.
        await page.unrouteAll({ behavior: 'ignoreErrors' });
        // A project made for this step through the dialog, so each run deletes its own.
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-new-project-button').click({ timeout: 60_000 });
        const NAME = `Delete check ${Math.random().toString(36).slice(2, 6)}`;
        await page.locator('#risk-project-name').fill(NAME);
        await page.getByRole('radio', { name: /Something else/ }).click();
        await page.getByTestId('risk-project-create').click();
        await page.waitForURL(/\/risk\/hub\/rp_/, { timeout: 60_000 });
        const hub = page.url();
        seen.adminSees = await page.getByTestId('risk-project-delete').waitFor({ timeout: 30_000 }).then(() => true, () => false);

        // Without team.manage, in this browser only: no Delete.
        const ME = '**/v1/me';
        const drop = (v) =>
          Array.isArray(v) ? v.filter((x) => !(x && x.area === 'team' && x.action === 'manage')).map(drop) : v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, drop(x)])) : v;
        await page.route(ME, async (route) => {
          const real = await route.fetch();
          await route.fulfill({ response: real, body: JSON.stringify(drop(await real.json())) });
        });
        await page.goto(hub, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-hub-owner').waitFor({ timeout: 60_000 }).catch(() => {});
        seen.nonAdminDelete = await page.getByTestId('risk-project-delete').count();
        await page.unroute(ME);

        await page.goto(hub, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-project-delete').click({ timeout: 60_000 });
        const confirm = page.getByTestId('delete-risk-project-dialog');
        seen.asks = (await confirm.innerText()).includes(NAME);
        await page.screenshot({ path: join(SHOTS, 'project-delete-confirm-1440.png') });
        await confirm.getByTestId('delete-risk-project-confirm-btn').click();
        await page.waitForURL((u) => u.pathname === '/risk', { timeout: 60_000 }).catch(() => {});
        seen.back = new URL(page.url()).pathname;
        await page.goto(hub, { waitUntil: 'domcontentloaded' });
        seen.gone = await page.getByText(/No risk project|not found/i).first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const ok = seen.adminSees && seen.nonAdminDelete === 0 && seen.asks && seen.back === '/risk' && seen.gone;
        check('18 only a team admin deletes a project, after confirming, and its page is gone', ok, seen);
      }, page);

      await step('19 an Ask past the hourly limit says so plainly, with no permission code', async () => {
        const MESSAGE = 'You have asked 60 questions in the last hour, the most one person may ask. Try again in 12 minutes.';
        await page.route(ANSWERS, (route) =>
          route.fulfill({ status: 429, headers: { 'retry-after': '700' }, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'ask_limit', status: 429, message: MESSAGE } }) }),
        );
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await open();
        await ask(QUESTION);
        const turn = sheet.getByTestId('risk-ask-turn').last();
        await turn.getByTestId('risk-ask-failed').waitFor({ timeout: 30_000 }).catch(() => {});
        const text = (await turn.innerText()).trim();
        await page.screenshot({ path: join(SHOTS, 'ask-limit-1440.png') });
        await close();
        await page.unroute(ANSWERS);
        check('19 an Ask past the hourly limit says so plainly, with no permission code', text.includes(MESSAGE) && !text.includes('ask_limit') && !text.includes('429'), { text: text.slice(0, 300) });
      }, page);

      await step('20 the AI inventory adds an outside system, lists it Not assessed with its provider and version, and opens it', async () => {
        const seen = {};
        await page.unrouteAll({ behavior: 'ignoreErrors' });
        const NAME = `Inventory check ${Math.random().toString(36).slice(2, 6)}`;
        await page.goto(`${consoleUrl}/govern/models`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('inventory-add-button').click({ timeout: 60_000 });
        await page.locator('#inventory-name').fill(NAME);
        await page.getByRole('radio', { name: /Outside system/ }).click();
        await page.locator('#inventory-provider').fill('Orbit Telematics');
        await page.locator('#inventory-model').fill('scoring-api');
        await page.locator('#inventory-version').fill('v5');
        await page.getByTestId('inventory-add-submit').click();
        await page.getByTestId('inventory-add-dialog').waitFor({ state: 'detached', timeout: 60_000 });
        await page.getByPlaceholder('Search systems…').fill(NAME);
        const row = page.locator('[data-testid^="inventory-row-"]').filter({ hasText: NAME }).first();
        seen.listed = await row.waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const text = seen.listed ? (await row.innerText()).replace(/\s+/g, ' ') : '';
        seen.row = text;
        seen.fields = ['Orbit Telematics', 'v5', 'Outside system', 'Not assessed'].every((w) => text.includes(w));
        // The columns no server counts are gone, not shown empty.
        const table = page.getByTestId('inventory-table');
        seen.dropped = 0;
        for (const label of ['Validation', 'Next review', 'Open findings', 'Last eval']) seen.dropped += await table.getByText(label, { exact: true }).count();
        await page.screenshot({ path: join(SHOTS, 'inventory-1440.png') });
        await page.setViewportSize({ width: 390, height: 900 });
        seen.scrolls = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1);
        await page.screenshot({ path: join(SHOTS, 'inventory-390.png') });
        await page.setViewportSize({ width: 1440, height: 1000 });
        // A row opens through a link stretched under its cells, so a person clicks the system's name.
        if (seen.listed) await row.getByText(NAME, { exact: true }).click();
        await page.waitForURL(/\/govern\/models\/rp_/, { timeout: 60_000 }).catch(() => {});
        const entry = page.getByTestId('inventory-entry');
        seen.opened = await entry.waitFor({ timeout: 30_000 }).then(() => true, () => false);
        const entryText = seen.opened ? (await entry.innerText()).replace(/\s+/g, ' ') : '';
        seen.entryFields = ['Orbit Telematics', 'scoring-api', 'v5', 'Not assessed'].every((w) => entryText.includes(w));
        seen.projectLink = seen.opened ? await page.getByTestId('inventory-entry-project').getAttribute('href') : null;
        await page.screenshot({ path: join(SHOTS, 'inventory-entry-1440.png') });
        // Each run removes the system it added, through its project page.
        if (seen.projectLink) {
          // A project with a base of its own opens on Documents; its level and risk-hub are on Overview.
          await page.goto(`${consoleUrl}${seen.projectLink}?tab=overview`, { waitUntil: 'domcontentloaded' });
          await page.getByTestId('risk-hub').waitFor({ timeout: 60_000 });
          await page.getByTestId('risk-project-delete').waitFor({ timeout: 60_000 });
          // The project's own page words the empty rating the same way as the inventory.
          seen.hubLevel = (await page.locator('body').innerText()).includes('Not assessed');
          await page.getByTestId('risk-project-delete').click({ timeout: 60_000 });
          await page.getByTestId('delete-risk-project-confirm-btn').click();
          await page.waitForURL((u) => u.pathname === '/risk', { timeout: 60_000 }).catch(() => {});
        }
        const ok = seen.listed && seen.fields && seen.dropped === 0 && !seen.scrolls && seen.opened && seen.entryFields && seen.hubLevel && /^\/risk\/hub\/rp_/.test(seen.projectLink ?? '');
        check('20 the AI inventory adds an outside system, lists it Not assessed with its provider and version, and opens it', ok, seen);
      }, page);

      // The one list of questions and levels, as the server hands it out: the screens below must show these words and no
      // copy of their own.
      const readForm = async () => {
        const priya = uiTarget('admin', { email: ADMIN, password: PASSWORD });
        const res = await fetch(`${priya.platform}/v1/risk/assessment-form`, { headers: await priya.headers() });
        if (res.status !== 200) throw new Error(`GET /v1/risk/assessment-form answered ${res.status}: ${(await res.text()).slice(0, 200)}`);
        return (await res.json()).data;
      };

      await step('20b the Assessment tab, the project page and the Portfolio use the server’s questions and say Not assessed for a project with no level', async () => {
        await page.unrouteAll({ behavior: 'ignoreErrors' });
        const form = await readForm();
        const seen = { unrated: form.unrated, differ: [], serverSays: form.unrated.label === 'Not assessed' };
        // The card project was saved with no level and nothing here assesses it, so its tab asks the questions.
        await page.goto(`${consoleUrl}/risk/hub/${CARD_PROJECT.id}?tab=assessment`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-assessment-questions').waitFor({ timeout: 60_000 });
        for (const q of form.questions) {
          const legend = (await page.getByTestId(`risk-question-${q.key}`).locator('legend').innerText().catch(() => '')).trim();
          const options = [];
          for (const o of q.options) options.push((await page.locator(`label[for="risk-${q.key}-${o.value}"]`).innerText().catch(() => '')).trim());
          if (legend !== q.label || options.join('|') !== q.options.map((o) => o.label).join('|')) seen.differ.push({ key: q.key, legend, options });
        }
        await page.screenshot({ path: join(SHOTS, 'assessment-questions-1440.png'), fullPage: true });
        // The project page and the Portfolio row read the same words, and neither keeps the older ones, and the server sends the same label.
        await page.goto(`${consoleUrl}/risk/hub/${CARD_PROJECT.id}?tab=overview`, { waitUntil: 'domcontentloaded' });
        await page.locator('main h1').first().waitFor({ timeout: 60_000 });
        await page.waitForLoadState('networkidle').catch(() => {});
        const overview = await page.locator('main').innerText();
        seen.overview = { says: overview.includes('Not assessed'), old: overview.includes('Not rated') };
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        const row = page.locator('tr', { has: page.getByTestId(`risk-project-link-${CARD_PROJECT.id}`) });
        const rowText = await row.innerText({ timeout: 60_000 }).catch(() => '');
        seen.row = { says: rowText.includes('Not assessed'), old: rowText.includes('Not rated') };
        await page.screenshot({ path: join(SHOTS, 'not-rated-1440.png') });
        const ok = seen.differ.length === 0 && seen.serverSays && seen.overview.says && !seen.overview.old && seen.row.says && !seen.row.old;
        check('20b the Assessment tab, the project page and the Portfolio use the server’s questions and say Not assessed for a project with no level', ok, seen);
      }, page);

      await step('20c the Portfolio filters its projects on the server and offers the server’s levels', async () => {
        await page.unrouteAll({ behavior: 'ignoreErrors' });
        const form = await readForm();
        const seen = {};
        await page.goto(`${consoleUrl}/risk`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-projects').waitFor({ timeout: 60_000 });
        const tileText = () => page.getByTestId('risk-portfolio').getByText('Open risks', { exact: true }).first().locator('xpath=../..').innerText().catch(() => '');
        const tilesBefore = await tileText();
        await page.getByRole('button', { name: /Risk level/ }).first().click();
        const offered = (await page.getByRole('option').allInnerTexts()).map((t) => t.split('\n')[0].trim()).sort();
        const wanted = [...form.levels.map((l) => l.label), form.unrated.label].sort();
        seen.choices = { offered, wanted };
        // Picking Not rated sends the filter to the inventory route, which the list pages and filters on the server.
        const asked = page
          .waitForRequest((r) => /\/v1\/risk\/inventory\?/.test(r.url()) && new URL(r.url()).searchParams.getAll('riskLevel').includes(form.unrated.value), { timeout: 30_000 })
          .then(() => true, () => false);
        await page.getByRole('option', { name: new RegExp(form.unrated.label) }).click();
        // The filter popover applies its draft only on Apply.
        await page.getByTestId('facet-apply').click();
        seen.asked = await asked;
        await page.waitForLoadState('networkidle').catch(() => {});
        const rows = await page.locator('[data-testid="risk-projects"] tbody tr').allInnerTexts();
        seen.rows = rows.length;
        seen.others = rows.filter((t) => !t.includes(form.unrated.label)).length;
        await page.screenshot({ path: join(SHOTS, 'portfolio-filtered-1440.png') });
        // The tiles count the whole team, so a table filter leaves their numbers alone.
        seen.tiles = { before: tilesBefore, after: await tileText() };
        const ok = offered.join('|') === wanted.join('|') && seen.asked && seen.rows > 0 && seen.others === 0 && tilesBefore.includes('Open risks') && seen.tiles.after === tilesBefore;
        check('20c the Portfolio filters its projects on the server and offers the server’s levels', ok, seen);
      }, page);

      const edited = await seedAssessedProject();
      const openHub = async () => {
        // risk-hub exists on Overview only; a project with its own base opens on Documents.
        await page.goto(`${consoleUrl}/risk/hub/${edited.id}?tab=overview`, { waitUntil: 'domcontentloaded' });
        await page.getByTestId('risk-hub').waitFor({ timeout: 60_000 });
      };
      const signOff = page.getByTestId('risk-send-sign-off');

      await step('23 Edit project renames the project and the page shows the new name', async () => {
        await openHub();
        await page.getByTestId('risk-edit-project-open').click();
        await page.getByTestId('risk-edit-project').waitFor({ timeout: 30_000 });
        await page.getByLabel('Name').fill('Edit and send model v2');
        await page.getByTestId('risk-project-save').click();
        await page.getByRole('heading', { name: 'Edit and send model v2' }).waitFor({ timeout: 30_000 });
        check('23 Edit project renames the project and the page shows the new name', true, {});
      }, page);

      await step('24 Request sign-off asks first, shows a refusal in the dialog, and two presses send one review', async () => {
        await openHub();
        const sent = [];
        let refuse = true;
        await page.route(SIGN_OFF, async (route) => {
          sent.push(route.request().postDataJSON().id);
          if (refuse) {
            return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'sign_off_waiting', message: 'A sign-off is already waiting for this project.' } }) });
          }
          await new Promise((r) => setTimeout(r, 1500));
          return route.continue();
        });
        await signOff.click();
        const sentBeforeConfirm = sent.length;
        const confirm = page.getByTestId('risk-send-sign-off-confirm');
        await confirm.waitFor({ timeout: 10_000 });
        await confirm.click();
        const refusal = await page.getByTestId('risk-send-sign-off-error').innerText({ timeout: 10_000 });
        const stillOpen = await confirm.isVisible();
        refuse = false;
        await confirm.dblclick();
        await page.getByText('Sent Edit and send model v2 for sign-off').waitFor({ timeout: 30_000 }).catch(() => {});
        await page.unroute(SIGN_OFF);
        check(
          '24 Request sign-off asks first, shows a refusal in the dialog, and two presses send one review',
          sentBeforeConfirm === 0 && refusal.includes('already waiting') && stillOpen && sent.slice(1).length === 1 && new Set(sent).size === 2,
          { sentBeforeConfirm, refusal, stillOpen, sent },
        );
      }, page);

      await step('25 the Request sign-off button is disabled with its reason while a sign-off waits', async () => {
        await openHub();
        const disabled = await signOff.isDisabled();
        await signOff.locator('xpath=..').hover();
        const reason = await page.getByRole('tooltip').innerText({ timeout: 10_000 }).catch(() => '');
        check('25 the Request sign-off button is disabled with its reason while a sign-off waits', disabled && reason.includes('already waiting'), { disabled, reason });
        await page.screenshot({ path: join(SHOTS, 'sign-off-waiting-1440.png') });
      }, page);

      await step('30 on sample data the project page offers neither Edit project nor Request sign-off', async () => {
        await page.unrouteAll({ behavior: 'ignoreErrors' });
        // The page's own reply says sample, in this browser only: the buttons follow the reply, not the install.
        const HUB = `**/v1/risk/projects/${edited.id}/hub`;
        await page.route(HUB, async (route) => {
          const real = await route.fetch();
          const body = await real.json();
          if (body?.data && typeof body.data === 'object') body.data.source = 'sample';
          else body.source = 'sample';
          await route.fulfill({ response: real, body: JSON.stringify(body) });
        });
        await page.goto(`${consoleUrl}/risk/hub/${edited.id}`, { waitUntil: 'domcontentloaded' });
        // A sample project keeps the single Overview page, marked Sample data; the header is drawn once it is there.
        const seen = { rendered: await page.getByTestId('risk-hub').waitFor({ timeout: 60_000 }).then(() => true, () => false) };
        seen.sample = await page.getByText('Sample data', { exact: true }).isVisible();
        seen.edit = await page.getByTestId('risk-edit-project-open').count();
        seen.signOff = await signOff.count();
        await page.screenshot({ path: join(SHOTS, 'sample-no-edit-1440.png') });
        await page.unroute(HUB);
        check('30 on sample data the project page offers neither Edit project nor Request sign-off', seen.rendered && seen.sample && seen.edit === 0 && seen.signOff === 0, seen);
      }, page);

      await step('31 a member of the team without AI Risk sees no Edit project and no Request sign-off, at 1440 and 390', async () => {
        // Their own sign-in, in a browser of its own; their page errors are not Priya's (step 21).
        const memberErrors = [];
        const member = await consoleSignIn(browser, consoleUrl, MEMBER, PASSWORD, memberErrors);
        const seen = {};
        try {
          for (const w of [1440, 390]) {
            await member.setViewportSize({ width: w, height: w === 390 ? 844 : 1000 });
            await member.goto(`${consoleUrl}/risk/hub/${edited.id}?tab=overview`, { waitUntil: 'domcontentloaded' });
            await member.waitForLoadState('networkidle').catch(() => {});
            seen[w] = {
              hub: await member.getByTestId('risk-hub').count(),
              edit: await member.getByTestId('risk-edit-project-open').count(),
              signOff: await member.getByTestId('risk-send-sign-off').count(),
            };
            await member.screenshot({ path: join(SHOTS, `member-no-edit-${w}.png`) });
          }
        } finally {
          await member.context().close();
        }
        const ok = [1440, 390].every((w) => seen[w].hub === 0 && seen[w].edit === 0 && seen[w].signOff === 0);
        check('31 a member of the team without AI Risk sees no Edit project and no Request sign-off, at 1440 and 390', ok, seen);
      }, page);

      check('21 no page error', errors.length === 0, errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
);
finish();
