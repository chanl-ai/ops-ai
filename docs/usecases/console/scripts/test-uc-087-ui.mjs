// uc-087 a banker finds, starts and continues chats, ui layer: docs/usecases/console/chat-find-start-continue.md.
// Scripted model only; signed in through platform-service as James. Slow and failed replies are made in the browser
// (a held or refused request), never in the console or the services, so the states shown are the real ones.
import { AGENTS_PORT, PLATFORM_PORT, check, chromium, finish, withUiStack, replyDone } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const JAMES = 'j.richardson@harborpine.example';
const LONG = 'What is the daily wire limit for a personal account opened by a minor in Saskatchewan?';
const RAIL_PAGE = 30;
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: 'northfield-demo' }) })).json()).data.token;
const armed = (p) => (p.catch(() => undefined), p);
const MESSAGES = /\/v1\/threads\/[^/]+\/runs\/stream$/;
// A reply streams; wait for its end, but never past 60 s, so a stream that stays open cannot hang the run.
const settled = async (p) => {
  const res = await p;
  await replyDone(res, 60_000);
};

await withUiStack(
  async (consoleUrl) => {
    const J = { Authorization: `Bearer ${await tokenFor(JAMES)}`, 'X-Team-Id': 'team_ops', 'Content-Type': 'application/json' };
    const thread = async (id) => (await (await fetch(`${agents}/chat/threads/${id}`, { headers: J })).json()).data;
    const assistants = async (id) => (await thread(id)).messages.filter((m) => m.role === 'assistant').map((m) => m.id);

    const browser = await chromium.launch();
    try {
      const page = await (await browser.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
      const errors = [];
      page.on('pageerror', (e) => errors.push(e.message));
      await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByLabel('Email').fill(JAMES);
      await page.getByLabel('Password').fill('northfield-demo');
      await page.getByRole('button', { name: /^Sign in/ }).first().click();
      await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });

      // Empty: nobody has chatted yet. The chats column starts folded on the chat home; Show chats opens it.
      await page.goto(`${consoleUrl}/chat`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('chat-list-open').click({ timeout: 60_000 });
      const column = page.getByTestId('chat-list-column');
      const empty = await column.getByText('No chats yet. Ask something to start one.').waitFor({ timeout: 60_000 }).then(() => true, () => false);
      check('with no chats the chats column says so', empty);

      // Start from the chat home: the first message creates the thread and is sent.
      const agent = (await (await fetch(`${agents}/chat/agents`, { headers: J })).json()).data[0];
      const prompt = 'What are your opening hours?';
      const home = page.getByTestId('home-start');
      const sent = armed(page.waitForResponse((r) => r.request().method() === 'POST' && MESSAGES.test(r.url()), { timeout: 120_000 }));
      await home.getByRole('textbox', { name: 'Message' }).fill(prompt);
      await home.getByRole('button', { name: 'Send', exact: true }).click({ timeout: 60_000 });
      await settled(sent);
      await page.waitForURL(/\/chat\/th_/, { timeout: 60_000 }).catch(() => undefined);
      const tid = new URL(page.url()).pathname.split('/').pop();
      const regenerate = page.getByRole('button', { name: 'Regenerate' });
      const answered = await regenerate.waitFor({ timeout: 60_000 }).then(() => true, () => false);
      const stored = tid?.startsWith('th_') ? await thread(tid) : null;
      check('a first message from the chat home starts a thread and is answered', answered && stored?.messages[0]?.content === prompt && stored.messages.length === 2, { prompt, tid, messages: stored?.messages.map((m) => `${m.role}: ${m.content.slice(0, 60)}`) });
      check('the chats column closes once a chat is started', (await column.count()) === 0 && (await page.getByTestId('chat-list-open').isVisible()));

      // Regenerate: the answer is replaced, not added.
      const before = await assistants(tid);
      const again = armed(page.waitForResponse((r) => r.request().method() === 'POST' && MESSAGES.test(r.url()), { timeout: 60_000 }));
      await regenerate.click();
      await settled(again);
      await regenerate.waitFor({ timeout: 60_000 }).catch(() => undefined);
      const after = await assistants(tid);
      check('regenerate replaces the answer with a new one', after.length === 1 && before.length === 1 && after[0] !== before[0], { before, after });

      // Slow: the request is held; the thread shows the agent working and offers Stop, which hands the composer back.
      let held = 0;
      await page.route(MESSAGES, async (route) => {
        held += 1;
        await new Promise((r) => setTimeout(r, 6_000));
        await route.continue().catch(() => undefined);
      });
      const box = page.getByRole('textbox', { name: 'Message' });
      await box.fill('Is anyone there?');
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      const stop = page.getByRole('button', { name: 'Stop', exact: true });
      const working = await stop.waitFor({ timeout: 3_000 }).then(() => true, () => false);
      const thinking = await page.getByText(/Thinking…|Searching .*…/).first().isVisible().catch(() => false);
      // By keyboard: from the message box, Tab until Stop has the focus, then Space.
      const focus = () => page.evaluate(() => document.activeElement?.getAttribute('aria-label') ?? document.activeElement?.tagName);
      await box.focus();
      for (let i = 0; i < 12 && (await focus()) !== 'Stop'; i += 1) await page.keyboard.press('Tab');
      const onStop = await focus();
      if (working) await page.keyboard.press('Space');
      // Stop before the run is named is kept and cancels the run once it starts, so the question is stored with a
      // stopped reply and Send comes back when that reply ends.
      const back = await page.getByRole('button', { name: 'Send', exact: true }).waitFor({ timeout: 20_000 }).then(() => true, () => false);
      const focusAfter = await focus();
      const afterStop = (await thread(tid)).messages;
      check('a slow reply shows the agent working with Stop, and Stop pressed with the keyboard ends the reply and leaves the focus in the message box', held === 1 && working && thinking && onStop === 'Stop' && back && focusAfter === 'Message' && afterStop.length === 4 && afterStop[2].content === 'Is anyone there?', { held, working, thinking, onStop, back, focusAfter, afterStop: afterStop.map((m) => `${m.role}: ${String(m.content).slice(0, 40)}`) });

      // The same with a mouse: one click on Stop, then no key and no click until the reply has ended.
      await box.fill('Still nobody there?');
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      const mouseStop = await stop.waitFor({ timeout: 3_000 }).then(() => true, () => false);
      if (mouseStop) await stop.click();
      const backAgain = await page.getByRole('button', { name: 'Send', exact: true }).waitFor({ timeout: 20_000 }).then(() => true, () => false);
      const focusAfterMouse = await focus();
      const clicked = (await thread(tid)).messages;
      check('Stop pressed with the mouse ends the reply and leaves the focus in the message box', held === 2 && mouseStop && backAgain && focusAfterMouse === 'Message' && clicked.length === 6 && clicked[4].content === 'Still nobody there?' && clicked[5].stopped === true, { held, mouseStop, backAgain, focusAfterMouse, clicked: clicked.map((m) => `${m.role}: ${String(m.content).slice(0, 40)}, stopped ${m.stopped}`) });
      await page.unroute(MESSAGES);

      // Error: the send is refused; the typed message is kept with Retry, and Retry sends it.
      await page.route(MESSAGES, (route) => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'model_unavailable', message: 'No model is configured.', status: 503 } }) }));
      await box.fill('Check my limits');
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      const banner = page.getByText('Your message wasn’t sent');
      const refused = await banner.waitFor({ timeout: 15_000 }).then(() => true, () => false);
      const reason = refused ? await page.getByText('No model is configured.').isVisible() : false;
      await page.unroute(MESSAGES);
      const retried = armed(page.waitForResponse((r) => r.request().method() === 'POST' && MESSAGES.test(r.url()) && r.status() === 200, { timeout: 60_000 }));
      if (refused) await page.getByRole('button', { name: 'Retry', exact: true }).click();
      await settled(retried);
      await page.getByText('Check my limits').last().waitFor({ timeout: 30_000 }).catch(() => undefined);
      const afterRetry = await thread(tid);
      check('a refused send shows why and keeps the message, and Retry sends it', refused && reason && afterRetry.messages.length === 8 && afterRetry.messages[6].content === 'Check my limits', { refused, reason, messages: afterRetry.messages.length });

      // The chats column pages by cursor as it scrolls, and search runs on the server: the oldest thread, past the first page, is found by
      // words in its question that its title does not show.
      const make = async () => (await (await fetch(`${agents}/chat/threads`, { method: 'POST', headers: J, body: JSON.stringify({ agentId: agent.id, kbIds: [] }) })).json()).data.id;
      const oldest = await make();
      await (await fetch(`${agents}/chat/threads/${oldest}/messages`, { method: 'POST', headers: { ...J, Accept: 'text/event-stream' }, body: JSON.stringify({ content: LONG }) })).text();
      for (let i = 0; i < RAIL_PAGE + 2; i++) await make();
      const total = (await (await fetch(`${agents}/chat/threads?pageSize=1`, { headers: J })).json()).data.pagination.total;
      const searches = [];
      page.on('request', (r) => r.url().includes('/v1/threads?') && new URL(r.url()).searchParams.get('search') && searches.push(new URL(r.url()).searchParams.get('search')));
      await page.goto(`${consoleUrl}/chat`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('chat-list-open').click({ timeout: 60_000 });
      const ROWS = '[data-testid="chat-list-column"] a[href^="/chat/th_"]';
      const rows = page.locator(ROWS);
      await rows.first().waitFor({ timeout: 60_000 });
      // The page opens on the console's saved query cache (lib/query-cache.ts), which holds only the chat made in the
      // browser, since the rest were made by API; the first page replaces it a moment later. Count once exactly one
      // page and its more link are drawn: a count taken earlier sees the cached row, one taken later may include page 2.
      await page.waitForFunction(([sel, n]) => document.querySelectorAll(sel).length === n && !!document.querySelector('[data-testid="chat-list-more"]'), [ROWS, RAIL_PAGE], { timeout: 60_000 }).catch(() => undefined);
      const first = await rows.count();
      const more = column.getByTestId('chat-list-more');
      const offered = await more.waitFor({ timeout: 15_000 }).then(() => true, () => false);
      const searched = armed(page.waitForResponse((r) => r.url().includes('/v1/threads?') && new URL(r.url()).searchParams.get('search') === 'saskatchewan', { timeout: 30_000 }));
      await column.getByRole('textbox', { name: 'Search chats' }).fill('saskatchewan');
      // The list keeps its rows on screen while the search is asked (keepPreviousData), so wait for the answer.
      await searched.catch(() => undefined);
      await page.waitForFunction(([sel, href]) => { const els = document.querySelectorAll(sel); return els.length === 1 && els[0].getAttribute('href') === href; }, [ROWS, `/chat/${oldest}`], { timeout: 15_000 }).catch(() => undefined);
      const found = await rows.evaluateAll((els) => els.map((e) => e.getAttribute('href')));
      const title = (await thread(oldest)).title;
      check('search runs on the server and finds a question its title does not show, past the first page', found.length === 1 && found[0] === `/chat/${oldest}` && !/saskatchewan/i.test(title) && searches.includes('saskatchewan'), { found, title, searches, first });
      await column.getByRole('textbox', { name: 'Search chats' }).fill('');
      await page.waitForFunction(([sel, n]) => document.querySelectorAll(sel).length === n, [ROWS, RAIL_PAGE], { timeout: 15_000 }).catch(() => undefined);
      // Scrolling the end of the list into view reads the next page.
      for (let i = 0; i < 5 && (await rows.count()) < total; i++) {
        await more.scrollIntoViewIfNeeded().catch(() => undefined);
        await page.waitForTimeout(1_000);
      }
      await page.waitForFunction(([sel, n]) => document.querySelectorAll(sel).length === n, [ROWS, total], { timeout: 15_000 }).catch(() => undefined);
      const all = await rows.evaluateAll((els) => els.map((e) => e.getAttribute('href')));
      check('the chats column shows a page of chats and reads the next as it scrolls, with no chat twice', first === RAIL_PAGE && offered && all.length === total && new Set(all).size === total && (await more.count()) === 0, { first, offered, shown: all.length, unique: new Set(all).size, total });

      // Error: the list cannot load; the column says so on a button that tries again, and it loads.
      await page.route('**/v1/threads?*', (route) => (route.request().method() === 'GET' ? route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ success: false, error: { code: 'internal', message: 'Something went wrong.', status: 500 } }) }) : route.continue()));
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.getByTestId('chat-list-open').click({ timeout: 60_000 });
      const failed = await column.getByText(/Couldn’t load chats/).waitFor({ timeout: 60_000 }).then(() => true, () => false);
      await page.unroute('**/v1/threads?*');
      if (failed) await column.getByRole('button', { name: 'Couldn’t load chats. Try again' }).click();
      const recovered = await rows.first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('a list that cannot load says so on a button that tries again, and it loads', failed && recovered, { failed, recovered });

      // Loading: until the person's teams are read the shell draws a frame in the page's place. On a chat page that frame is as
      // tall as the chat page that replaces it, or the screen jumps when the page arrives. The teams read is held in the
      // browser, as the slow reply above is, so the frame stays up while its height is read; then the hold is released and the
      // loaded chat layout's height is read at the same viewport. The frame is the chat's own, or the table page skeleton's
      // wrapper when a chat route is given that one; neither on screen is a failure, never a skipped cell.
      const TEAMS = (u) => u.pathname.endsWith('/v1/teams');
      const FRAME = '[data-testid="chat-loading"], [data-testid="page-skeleton"]';
      const cells = [];
      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        await page.setViewportSize({ width, height });
        for (const route of ['/chat', `/chat/${tid}`]) {
          let release;
          const held = new Promise((r) => (release = r));
          let holds = 0;
          const hold = async (r) => {
            holds += 1;
            await held;
            await r.continue().catch(() => undefined);
          };
          await page.route(TEAMS, hold);
          // Never rejects: a teams read that does not come leaves `holds` at 0, which fails the check below with the cell named.
          const asked = page.waitForRequest((r) => TEAMS(new URL(r.url())), { timeout: 60_000 }).then(() => true, () => false);
          await page.goto(`${consoleUrl}${route}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await asked;
          const frame = page.locator(FRAME).first();
          const drawn = await frame.waitFor({ timeout: 30_000 }).then(() => true, () => false);
          const waiting = drawn ? await frame.evaluate((el) => ({ kind: el.dataset.testid, height: (el.dataset.testid === 'page-skeleton' ? el.parentElement : el).getBoundingClientRect().height })) : null;
          release();
          // The chat layout is read once its height has held for half a second. The page re-draws as its flags and lists arrive,
          // and an element read in between was already replaced: a detached element reports 0, which the first run saw.
          const loaded = await page
            .waitForFunction(
              () => {
                const h = document.querySelector('[data-middle-column]')?.parentElement?.getBoundingClientRect().height ?? 0;
                const seen = window.__layoutSeen;
                if (!h || !seen || seen.h !== h) {
                  window.__layoutSeen = { h, at: performance.now() };
                  return false;
                }
                return performance.now() - seen.at >= 500 ? h : false;
              },
              undefined,
              { timeout: 60_000, polling: 'raf' },
            )
            .then((handle) => handle.jsonValue(), () => null);
          await page.unroute(TEAMS, hold);
          const cell = { route: route === '/chat' ? '/chat' : '/chat/<thread>', width, holds, frame: waiting?.kind ?? 'none', loading: waiting?.height ?? null, loaded };
          console.log(`  loading frame ${cell.route} at ${width}: ${cell.frame} ${cell.loading === null ? 'not drawn' : `${Math.round(cell.loading)}px`}, loaded chat layout ${loaded === null ? 'not drawn' : `${Math.round(loaded)}px`}, teams reads held ${holds}`);
          cells.push(cell);
        }
      }
      await page.setViewportSize({ width: 1440, height: 1000 });
      const jumps = cells.filter((c) => c.holds < 1 || c.loading === null || c.loaded === null || Math.abs(c.loading - c.loaded) > 2);
      check(
        'while a chat page loads, the frame the console draws is as tall as the chat page that replaces it, on a new chat and an open one, at 1440 and 390 wide',
        cells.length === 4 && jumps.length === 0,
        cells.map((c) => `${c.route} at ${c.width}: ${c.frame} ${c.loading === null ? 'not drawn' : `${Math.round(c.loading)}px`} against ${c.loaded === null ? 'not drawn' : `${Math.round(c.loaded)}px`} (held ${c.holds})`).join('; '),
      );

      // Enter while a reply runs: the reply is a real one the scripted model holds. The next message is typed meanwhile, and
      // Enter leaves both alone; once the reply has ended Enter sends the message. Last, in the conversation still open.
      const HELD = 'What can you help me with? (hold 10 seconds)';
      const NEXT = 'And what else can you do?';
      const start = (await thread(tid)).messages.length;
      let posts = 0;
      const countPosts = (r) => r.method() === 'POST' && MESSAGES.test(r.url()) && (posts += 1);
      page.on('request', countPosts);
      await box.fill(HELD);
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      const running = await stop.waitFor({ timeout: 10_000 }).then(() => true, () => false);
      await box.fill(NEXT);
      await box.press('Enter');
      const stillOffered = running && (await stop.waitFor({ state: 'hidden', timeout: 3_000 }).then(() => false, () => true));
      const keptWhileRunning = await box.inputValue();
      await page.getByRole('button', { name: 'Send', exact: true }).waitFor({ timeout: 60_000 }).catch(() => undefined);
      const keptAfter = await box.inputValue();
      const postsBefore = posts;
      const reply = (await thread(tid)).messages.slice(start);
      const whole = reply.length === 2 && reply[0].content === HELD && !!reply[1].content && !reply[1].stopped && !reply[1].running;
      const nextSent = armed(page.waitForResponse((r) => r.request().method() === 'POST' && MESSAGES.test(r.url()), { timeout: 15_000 }));
      await box.press('Enter');
      await settled(nextSent).catch(() => undefined);
      const emptied = (await box.inputValue()) === '';
      const now = (await thread(tid)).messages.slice(start);
      const nextOnce = now.length === 4 && now[2].content === NEXT && now[3].role === 'assistant' && !!now[3].content && !now[3].stopped && !now[3].running;
      page.off('request', countPosts);
      check(
        'Enter while a reply runs leaves the reply and the typed message alone, and Enter once it has ended sends the message, answered once',
        running && stillOffered && keptWhileRunning === NEXT && keptAfter === NEXT && postsBefore === 1 && whole && posts === 2 && emptied && nextOnce,
        { running, stillOffered, keptWhileRunning, keptAfter, postsBefore, posts, emptied, messages: now.map((m) => `${m.role}${m.stopped ? ' (stopped)' : ''}: ${String(m.content).slice(0, 50)}`) },
      );

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
