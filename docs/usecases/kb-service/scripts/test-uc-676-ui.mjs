// uc-676 typed text and pushed items become cited knowledge, ui layer: docs/usecases/kb-service/typed-text-and-pushed-
// items.md, story S6. Signed in through platform-service as James, a builder adds a typed text source in Add source and
// the agents' search returns the page. Lena, a chat-only member, then reads a cited answer: no way to the document she
// may not open, no request the knowledge routes refuse her, and no knowledge picker.
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { AGENTS_PORT, KB_PORT, PLATFORM_PORT, check, chromium, evidenceDir, finish, replyDone, shootBothWidths, videoToGif, withUiStack } from '@ops-ai/usecase-runner/harness';

const SHOTS = evidenceDir('676', 'uc');
mkdirSync(SHOTS, { recursive: true });
const kb = `http://127.0.0.1:${KB_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
// A chat-only member: chat_user in team_ops (services/platform-service/seed/people.json), no knowledge.view.
const LENA = 'l.brandt@harborpine.example';
const RAVI = 'r.menon@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const armed = (p) => (p.catch(() => undefined), p);
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const videos = mkdtempSync(join(tmpdir(), 'uc-676-video-'));
      const recording = Date.now();
      const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, recordVideo: { dir: videos, size: { width: 1440, height: 900 } } });
      const page = await context.newPage();
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill('northfield-demo');
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });

      const started = Date.now();
      await page.goto(`${consoleUrl}/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByRole('button', { name: 'New knowledge base' }).first().click({ timeout: 120_000 });
      await page.getByLabel('Name').fill(`Teller notes ${TAG}`);
      const made = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/knowledge-bases'), { timeout: 60_000 }));
      await page.getByTestId('kb-create').click();
      const kbId = (await (await made).json()).data.id;
      await page.waitForURL(`**/knowledge/${kbId}**`, { timeout: 60_000 });

      await page.getByTestId('kb-add-source').click({ timeout: 60_000 });
      await page.getByTestId('kb-add-apps').click();
      const add = page.getByTestId('add-source-wizard');
      await page.waitForTimeout(1000);
      await add.getByTestId('add-source-kind-text').click({ timeout: 60_000 });
      await page.waitForTimeout(800);
      await add.getByTestId('add-source-next').click();
      await add.getByTestId('add-source-name').fill(`Teller pages ${TAG}`);
      const fields = (await add.getByTestId('add-source-page-title').count()) + (await add.getByTestId('add-source-page-text').count());
      await add.getByTestId('add-source-page-title').fill('Night deposit');
      await add.getByTestId('add-source-page-text').fill('## Night deposit bags\n\nA night deposit bag is opened by two tellers before 9 am.');
      await page.waitForTimeout(1200);
      await add.getByTestId('add-source-next').click();
      await add.getByRole('heading', { name: 'Defaults applied' }).waitFor({ timeout: 30_000 });
      const noSchedule = (await add.getByRole('heading', { name: 'Schedule' }).count()) === 0;
      const access = (await add.getByTestId('add-source-access').textContent())?.trim();
      check('11 Typed text asks for a title and Markdown, its review offers no schedule and says who can read it', fields === 2 && noSchedule && access === 'Everyone on the team that uses this base', { fields, noSchedule, access });

      await page.waitForTimeout(1200);
      const creating = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().endsWith('/v1/sources'), { timeout: 60_000 }));
      const writing = armed(page.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/sources\/[^/]+\/items$/.test(r.url()), { timeout: 60_000 }));
      await add.getByTestId('add-source-create').click();
      const created = await creating;
      const written = await writing;
      const put = written ? (await written.json()).data : undefined;
      const source = created ? (await created.json()).data : undefined;
      check('12 Create and sync makes the source with team access, then writes the page into it, indexed', created?.status() === 201 && source?.access === 'team' && put?.outcome === 'created' && put?.item?.status === 'indexed', { created: created?.status(), access: source?.access, put });

      const H = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
      const found = (await (await fetch(`${kb}/v1/knowledge-bases/search`, { method: 'POST', headers: H, body: JSON.stringify({ kbIds: [kbId], question: 'night deposit bag tellers' }) })).json()).data;
      check('13 the base’s search returns the typed page', found?.passages?.some((p) => p.text.includes('two tellers')), found?.passages?.slice(0, 1));
      const listed = await page.getByRole('row', { name: /Teller pages .*Typed text/ }).waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('the base’s Sources tab lists the typed source', listed);
      await page.waitForTimeout(1200);
      const clipMs = Date.now() - started;
      const state = await context.storageState();
      await context.close();
      videoToGif(videos, 'knowledge', 'uc-676-typed-text', started - recording, clipMs);
      rmSync(videos, { recursive: true, force: true });

      // Stills of the same screens at both widths, from a second context signed in the same way.
      const still = await browser.newContext({ viewport: { width: 1440, height: 1000 }, storageState: state });
      const shots = await still.newPage();
      const baseUrl = `${consoleUrl}/knowledge/${kbId}?tab=sources`;
      await shootBothWidths(shots, 'knowledge', 'uc-676-base-after-sync', async () => {
        await shots.goto(baseUrl, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await shots.getByRole('row', { name: /Teller pages .*Typed text/ }).waitFor({ timeout: 60_000 });
      });
      await shootBothWidths(shots, 'knowledge', 'uc-676-add-typed-text', async () => {
        await shots.goto(baseUrl, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await shots.getByTestId('kb-add-source').click({ timeout: 60_000 });
        await shots.getByTestId('kb-add-apps').click();
        const wizard = shots.getByTestId('add-source-wizard');
        await wizard.getByTestId('add-source-kind-text').click({ timeout: 60_000 });
        await wizard.getByTestId('add-source-next').click();
        await wizard.getByTestId('add-source-page-title').fill('Cash handling');
        await wizard.getByTestId('add-source-page-text').fill('## Cash handling\n\nCount every drawer twice.');
      });
      // 18-20: Lena (chat-only) and Ravi (a viewer, the control) each ask in a thread on the agent's own bases
      // (kb_people); a chat user may not choose them. Each width loads the thread fresh, so 1440 checks the streamed
      // answer and 390 the thread as it reads back, with the citation open in the screenshot.
      for (const [who, email, reads] of [['chat-only', LENA, false], ['member', RAVI, true]]) {
        const headers = { Authorization: `Bearer ${await tokenFor(email)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
        const thread = (await (await fetch(`http://127.0.0.1:${AGENTS_PORT}/chat/threads`, { method: 'POST', headers, body: JSON.stringify({ agentId: 'ag_fraud', kbIds: [] }) })).json()).data?.id;
        check(`18 set-up: the ${who} person opens a chat with an agent that searches a knowledge base`, Boolean(thread), thread);
        const chatter = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
        const refused = [];
        chatter.on('pageerror', (e) => errors.push(e.message));
        chatter.on('response', (r) => r.status() === 403 && refused.push(`${r.request().method()} ${new URL(r.url()).pathname}`));
        await chatter.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await chatter.getByLabel('Email').fill(email);
        await chatter.getByLabel('Password').fill('northfield-demo');
        await chatter.getByRole('button', { name: /^Sign in/ }).first().click();
        await chatter.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
        for (const width of [1440, 390]) {
          await chatter.setViewportSize({ width, height: width === 390 ? 844 : 1000 });
          await chatter.goto(`${consoleUrl}/chat/${thread}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          const box = chatter.getByRole('textbox', { name: 'Message' });
          await box.waitFor({ timeout: 120_000 });
          if (width === 1440) {
            await box.fill('What is the daily wire limit for a personal account?');
            const sent = armed(chatter.waitForResponse((r) => r.request().method() === 'POST' && /\/v1\/threads\/[^/]+\/runs\/stream$/.test(r.url()), { timeout: 120_000 }));
            await chatter.getByRole('button', { name: 'Send', exact: true }).click();
            await replyDone(await sent, 60_000);
          }
          const marker = chatter.getByRole('button', { name: /^Citation 1: / }).last();
          await marker.click({ timeout: 60_000 });
          const passage = await chatter.getByRole('dialog').getByText(/limit/i).first().waitFor({ timeout: 15_000 }).then(() => true, () => false);
          const opens = await chatter.getByRole('dialog').getByRole('button', { name: /^Open (document|at)/ }).count();
          // A viewport shot leaves out the popover, drawn in a portal; a full-page shot keeps it beside the answer.
          await chatter.screenshot({ path: join(SHOTS, `uc-676-cited-${who}-${width}.png`), fullPage: true });
          await chatter.keyboard.press('Escape');
          // A Sources chip that opens its document is a button named Open <title>; a plain chip is not a button.
          const chips = await chatter.locator('div').filter({ has: chatter.getByText('Sources', { exact: true }) }).last().getByRole('button', { name: /^Open / }).count();
          await chatter.waitForTimeout(1500);
          if (reads) {
            check(`20 at ${width}: Ravi, a viewer, is offered the cited document, with no 403`, passage && opens === 1 && refused.length === 0, { passage, opens, chips, refused });
          } else {
            check(`18 at ${width}: Lena reads the cited passage with no Open document link and no 403`, passage && opens === 0 && chips === 0 && refused.length === 0, { passage, opens, chips, refused });
            // The more menu is where knowledge is chosen, so it is opened, and seen to hold its other items, first.
            await chatter.getByRole('button', { name: 'Chat actions' }).click({ timeout: 15_000 });
            const menu = await chatter.getByRole('menuitem', { name: 'Share' }).waitFor({ timeout: 15_000 }).then(() => true, () => false);
            const picker = await chatter.getByRole('menuitem', { name: /^(Add knowledge|Knowledge:)/ }).count();
            const menus = await chatter.getByRole('dialog').count();
            check(`19 at ${width}: no Add knowledge, so no empty knowledge menu`, menu && picker === 0 && menus === 0, { menu, picker, menus });
            await chatter.keyboard.press('Escape');
          }
        }
        await chatter.context().close();
      }
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
