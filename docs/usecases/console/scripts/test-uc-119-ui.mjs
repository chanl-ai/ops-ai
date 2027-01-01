// uc-119 a bank page shows the full chat through the loader and the embed app, ui layer:
// docs/usecases/console/embedded-chat-on-a-bank-page.md. The stack runs with platform sign-in and the embed app;
// this script serves the bank's intranet page (which mints sessions on its own server with the deployment's mint key)
// and a page on an origin the deployment does not list, then drives them in a browser. Each check stands alone.
import { mkdirSync, writeFileSync } from 'node:fs';
import { createServer, request as httpRequest } from 'node:http';
import { join } from 'node:path';
import { createGunzip } from 'node:zlib';

import { AGENTS_PORT, PLATFORM_PORT, check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const HOST_PORT = 4621;
const OTHER_PORT = 4622;
const HOST = `http://127.0.0.1:${HOST_PORT}`;
const OTHER = `http://127.0.0.1:${OTHER_PORT}`;
const PASSWORD = 'northfield-demo';
const HOLD = 'call place_wire_hold {"wireId": "W-1", "action": "hold", "hours": 24, "reason": "Unusual payee"}';
const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const as = (token, team) => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': team, 'Content-Type': 'application/json' });

async function step(name, body) {
  try {
    return await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
    return undefined;
  }
}

/** The bank's intranet page: the loader, a server route that mints the session with the mint key, and a frame from another origin. */
function bankPage(embedUrl, dep, tenant, mintKey) {
  const html = (signedOut) => `<!doctype html><html><body><h1>Harbor & Pine intranet</h1>
<script src="${embedUrl}/embed/v1.js" async></script>
<script>
  window.events = []; window.signIns = 0;
  function start() {
    for (const e of ['ready', 'open', 'close', 'message', 'signed-out', 'error']) OpsChat.on(e, (p) => events.push([e, p ?? null]));
    OpsChat.init({
      deployment: ${JSON.stringify(dep)},
      tenant: ${JSON.stringify(tenant)},
      getSession: async () => ${signedOut ? 'null' : "(await (await fetch('/session', { method: 'POST' })).json())"},
      onSignIn: () => { window.signIns++; },
    });
  }
  window.OpsChat ? start() : addEventListener('ops-chat:load', start);
</script>
<iframe id="other" src="${OTHER}/forge.html" style="width:1px;height:1px"></iframe>
</body></html>`;
  return createServer(async (req, res) => {
    if (req.url === '/session' && req.method === 'POST') {
      const r = await fetch(`${agents}/v1/widget-deployments/${dep}/sessions`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${mintKey}`, 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: 'teller@bank.example', name: 'Tara Teller', origin: HOST }),
      });
      res.writeHead(r.ok ? 200 : 502, { 'Content-Type': 'application/json' });
      return res.end(r.ok ? JSON.stringify((await r.json()).data) : '{}');
    }
    res.writeHead(200, { 'Content-Type': 'text/html' });
    res.end(html(req.url.includes('signedOut')));
  });
}

/** Another origin: a frame on the bank page that tries to sign the chat out, and a page of its own that frames the chat. */
function otherPage(embedUrl, dep, tenant) {
  return createServer((req, res) => {
    res.writeHead(200, { 'Content-Type': 'text/html' });
    if (req.url === '/forge.html') return res.end(`<!doctype html><script>window.forge = () => { for (let i = 0; i < parent.frames.length; i++) parent.frames[i].postMessage({ type: 'ops-chat:identify', session: null }, '*'); };</script>`);
    res.end(`<!doctype html><iframe id="chat" src="${embedUrl}/embed/${dep}?tenant=${tenant}"></iframe>`);
  });
}

/** Asks for a reply as a browser does, compressed if the host will, and says when its text came: ms after the ask. */
const timeReply = (url, origin, session, content) =>
  new Promise((done, fail) => {
    const start = Date.now();
    const texts = [];
    const req = httpRequest(url, { method: 'POST', headers: { 'X-Widget-Session': session, Origin: origin, 'Content-Type': 'application/json', Accept: 'text/event-stream', 'Accept-Encoding': 'gzip' } }, (res) => {
      const encoding = res.headers['content-encoding'] ?? 'none';
      const body = encoding === 'gzip' ? res.pipe(createGunzip()) : res;
      let rest = '';
      body.setEncoding('utf8');
      body.on('data', (piece) => {
        const lines = (rest + piece).split('\n');
        rest = lines.pop();
        for (const line of lines) if (/"type":\s*"text"/.test(line)) texts.push(Date.now() - start);
      });
      body.on('end', () => done({ status: res.statusCode, encoding, cache: res.headers['cache-control'], pieces: texts.length, first: texts[0], last: texts.at(-1), end: Date.now() - start }));
      body.on('error', fail);
    });
    req.on('error', fail);
    req.end(JSON.stringify({ content }));
  });

const listen = (server, port) => new Promise((r) => server.listen(port, '127.0.0.1', () => r(server)));

await withUiStack(
  async (consoleUrl, stack) => {
    const embedUrl = stack.embedUrl;
    const J = as(await tokenFor('j.richardson@harborpine.example'), 'team_ops');
    const made = await (await fetch(`${agents}/v1/widget-deployments`, { method: 'POST', headers: J, body: JSON.stringify({ name: 'Intranet desk', agentId: 'ag_fraud', origins: [HOST] }) })).json();
    if (!made.data) throw new Error(`setup: deployment: ${JSON.stringify(made).slice(0, 300)}`);
    const dep = made.data.id;
    const key = await (await fetch(`${agents}/v1/widget-deployments/${dep}/keys`, { method: 'POST', headers: J, body: JSON.stringify({ name: 'Intranet server' }) })).json();
    if (!key.data) throw new Error(`setup: mint key: ${JSON.stringify(key).slice(0, 300)}`);
    const tenant = key.data.secret.split('.')[1];
    const servers = [await listen(bankPage(embedUrl, dep, tenant, key.data.secret), HOST_PORT), await listen(otherPage(embedUrl, dep, tenant), OTHER_PORT)];

    const browser = await chromium.launch();
    try {
      const page = await (await browser.newContext({ viewport: { width: 1280, height: 900 } })).newPage();
      const errors = [];
      page.on('pageerror', (e) => errors.push(e.message));
      const consoleErrors = [];
      page.on('console', (m) => m.type() === 'error' && consoleErrors.push(m.text().slice(0, 300)));
      const threadPosts = [];
      // The session the loader handed the chat, as its requests carry it.
      let session;
      page.on('request', (r) => (session = r.headers()['x-widget-session'] ?? session));
      const widgetCalls = [];
      page.on('response', (r) => r.url().includes('/v1/widget/') && widgetCalls.push(`${r.request().method()} ${new URL(r.url()).pathname.split('/').slice(4).join('/')} ${r.status()}`));
      page.on('request', (r) => r.method() === 'POST' && /\/v1\/widget\/[^/]+\/threads$/.test(r.url()) && threadPosts.push(r.url()));
      await page.goto(`${HOST}/`, { waitUntil: 'domcontentloaded' });
      await page.waitForFunction(() => window.OpsChat && document.querySelector('[data-ops-chat]'), null, { timeout: 60_000 });
      await page.evaluate(() => OpsChat.open());
      const chatFrame = page.frameLocator('[data-ops-chat] iframe, iframe[title="Chat"]');
      const frame = async () => {
        for (let i = 0; i < 240; i++) {
          const f = page.frames().find((x) => x.url().startsWith(`${embedUrl}/embed/${dep}`));
          if (f) return f;
          await page.waitForTimeout(250);
        }
        throw new Error('the chat frame never loaded');
      };
      void chatFrame;
      const chat = await frame();

      // 1. The chat opens signed in, with the agent's greeting, and no thread exists until the first message.
      await step('1 the chat opens signed in and makes no thread until the first message', async () => {
        await chat.getByTestId('embed-welcome').waitFor({ timeout: 120_000 });
        const footer = await chat.getByTestId('embed-footer').innerText();
        const ready = await page.waitForFunction(() => window.events.some(([e]) => e === 'ready'), null, { timeout: 30_000 }).then(() => true, () => false);
        check('1 the chat opens signed in and makes no thread until the first message', ready && footer.includes('Tara Teller') && threadPosts.length === 0, { footer, threadPosts });
      });

      // 2. The first message makes the thread; the hold stops at the console's approval card, with no buttons.
      await step('2 a drafted hold shows the approval card waiting, with no buttons', async () => {
        const box = chat.getByRole('textbox', { name: 'Message' });
        await box.fill(HOLD);
        await chat.getByRole('button', { name: 'Send', exact: true }).click();
        const shown = await chat.getByTestId('approval-waiting-on').waitFor({ timeout: 120_000 }).then(() => true, () => false);
        if (!shown) {
          mkdirSync(evidenceDir('119'), { recursive: true });
          writeFileSync(join(evidenceDir('119'), 'chat.html'), await chat.content());
        }
        if (!shown) throw new Error(`no approval card; the chat reads: ${(await chat.locator('body').innerText()).slice(-600)}; console: ${consoleErrors.join(' | ').slice(0, 600)}; calls: ${widgetCalls.join(', ')}`);
        const buttons = await chat.getByRole('button', { name: /^(Approve|Reject)/ }).count();
        const attach = await chat.getByTestId('chat-attach').count();
        // A visitor may not read the task, so the step does not name the team that decides.
        const steps = await chat.locator('[data-testid="widget"][data-shape="steps"] li').evaluateAll((rows) => rows.map((li) => `${li.querySelector('svg[aria-label]')?.getAttribute('aria-label') ?? ''} | ${li.textContent.trim()}`));
        for (const [width, height] of [[1440, 1000], [390, 844]]) {
          await page.setViewportSize({ width, height });
          await page.screenshot({ path: join(evidenceDir('119'), `waiting-step-${width}.png`) });
        }
        await page.setViewportSize({ width: 1280, height: 720 });
        check('2b the plan step waits for a reviewer, drawn waiting as the console draws it', steps.some((s) => /^Waiting \| .*: waiting for a reviewer to approve$/.test(s)) && !steps.some((s) => s.startsWith('Failed')), steps);
        check('2 a drafted hold shows the approval card waiting, with no buttons', threadPosts.length === 1 && buttons === 0 && attach === 0, { threadPosts: threadPosts.length, buttons, attach });
      });

      // 3. An approver decides it in Human Tasks; the widget conversation shows the hold placed.
      await step('3 after Human Tasks approves, the widget conversation carries on', async () => {
        const tid = await chat.evaluate((d) => sessionStorage.getItem(`ops-chat:${d}:thread`), dep);
        const O = as(await tokenFor('m.okafor@harborpine.example'), 'team_ops');
        const up = await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/step-up`, { method: 'POST', headers: O, body: JSON.stringify({ password: PASSWORD }) })).json();
        const decided = await fetch(`${agents}/reviews/${tid}/decision`, { method: 'POST', headers: O, body: JSON.stringify({ decision: 'approved', stepUpToken: up.data?.token }) });
        await page.reload({ waitUntil: 'domcontentloaded' });
        await page.waitForFunction(() => window.OpsChat && document.querySelector('[data-ops-chat]'), null, { timeout: 60_000 });
        await page.evaluate(() => OpsChat.open());
        const again = await frame();
        const placed = await again.getByText(/approved|placed|in place/i).first().waitFor({ timeout: 120_000 }).then(() => true, () => false);
        check('3 after Human Tasks approves, the widget conversation carries on', decided.status === 200 && placed, { decided: decided.status, body: decided.status === 200 ? '' : await decided.text() });
      });

      // 4. A frame from another origin posts a sign-out to every frame on the page; the chat ignores it.
      await step('4 a forged sign-out from another frame is ignored', async () => {
        const current = page.frames().find((x) => x.url().startsWith(`${embedUrl}/embed/${dep}`));
        await page.frames().find((x) => x.url().startsWith(OTHER)).evaluate(() => window.forge());
        await page.waitForTimeout(800);
        const stillIn = await current.getByRole('textbox', { name: 'Message' }).isVisible();
        check('4 a forged sign-out from another frame is ignored', stillIn && !(await page.evaluate(() => window.events.some(([e]) => e === 'signed-out'))));
      });

      // 5. The host page cannot read the transcript: the frame is another origin and the loader's root is closed.
      await step('5 the host page cannot read the transcript', async () => {
        const read = await page.evaluate(() => {
          const root = document.querySelector('[data-ops-chat]');
          let doc = null;
          try {
            doc = document.querySelector('iframe[title="Chat"]')?.contentDocument ?? null;
          } catch {
            doc = null;
          }
          return { shadow: root?.shadowRoot ?? null, doc: !!doc, text: document.body.innerText, events: JSON.stringify(window.events) };
        });
        check('5 the host page cannot read the transcript', read.shadow === null && !read.doc && !read.text.includes('W-1') && !read.events.includes('W-1'), { doc: read.doc, events: read.events.slice(0, 200) });
      });

      // 8. The website chat has no route to cancel a run, so its Stop closes the stream and the composer is back.
      await step('8 Stop in the website chat', async () => {
        const current = page.frames().find((x) => x.url().startsWith(`${embedUrl}/embed/${dep}`));
        await current.getByRole('textbox', { name: 'Message' }).fill('What can you help me with? (hold 20 seconds)');
        await current.getByRole('button', { name: 'Send', exact: true }).click();
        const stop = current.getByRole('button', { name: 'Stop', exact: true });
        await stop.waitFor({ timeout: 30_000 });
        // The run is named by the reply's first frame.
        await page.waitForTimeout(3_000);
        // By keyboard: from the message box, Tab until Stop has the focus, then Space.
        const focus = () => current.evaluate(() => document.activeElement?.getAttribute('aria-label') ?? document.activeElement?.tagName);
        await current.getByRole('textbox', { name: 'Message' }).focus();
        for (let i = 0; i < 12 && (await focus()) !== 'Stop'; i += 1) await page.keyboard.press('Tab');
        const onStop = await focus();
        await page.keyboard.press('Space');
        const sendBack = await current.getByRole('button', { name: 'Send', exact: true }).waitFor({ timeout: 8_000 }).then(() => true, () => false);
        const stops = await stop.count();
        const focusAfter = await focus();
        // The run was not cancelled and still holds the chat, so a message sent now is refused, and must not be lost.
        const NEXT = 'And how do I reach you?';
        await current.getByRole('textbox', { name: 'Message' }).fill(NEXT);
        await current.getByRole('button', { name: 'Send', exact: true }).click({ timeout: 5_000 }).catch(() => undefined);
        const retry = await current.getByRole('button', { name: 'Retry', exact: true }).waitFor({ timeout: 10_000 }).then(() => true, () => false);
        const kept = await current.getByText(NEXT, { exact: true }).count();
        check('8 Stop pressed with the keyboard in the website chat closes the reply, offers Send again and leaves the focus in the message box, and a message refused while the run goes on keeps its text and Retry', onStop === 'Stop' && sendBack && stops === 0 && focusAfter === 'Message' && retry && kept === 1, { onStop, sendBack, stops, focusAfter, retry, kept });
      });

      // 9. The message arrives though its connection drops. The browser answers the first read from before it was stored,
      // so Retry is offered; by then the reply is being written. The website chat cannot follow a run, only read again.
      await step('9 Retry on a message that arrived', async () => {
        const current = page.frames().find((x) => x.url().startsWith(`${embedUrl}/embed/${dep}`));
        await current.getByRole('button', { name: 'Chat menu' }).click();
        await current.getByTestId('embed-new-conversation').click();
        await current.getByTestId('embed-welcome').waitFor({ timeout: 30_000 });
        const SENDS = /\/v1\/widget\/[^/]+\/threads\/[^/]+\/messages$/;
        const READS = /\/v1\/widget\/[^/]+\/threads\/[^/]+$/;
        const ARRIVED = 'What can you help me with? (hold 20 seconds)';
        let [posts, early, stored] = [0, true, []];
        const reads = [];
        await page.route(SENDS, async (route) => {
          posts += 1;
          if (posts > 1) return route.continue();
          route.fetch().catch(() => undefined);
          await page.waitForTimeout(3_000);
          return route.abort('connectionreset');
        });
        // Read as the page reads: a request the script made itself would not come from a page, and is refused.
        let made;
        const seeAnswer = async (r) => {
          const [method, path] = [r.request().method(), new URL(r.url()).pathname];
          if (method === 'POST' && /\/threads$/.test(path)) made = await r.json().catch(() => undefined);
          if (method !== 'GET' || !READS.test(path)) return;
          stored = (await r.json().catch(() => ({}))).data?.messages ?? [];
          reads.push([r.status(), stored.length]);
        };
        page.on('response', seeAnswer);
        await page.route(READS, (route) => (route.request().method() === 'GET' && early && made ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(made) }) : route.continue()));
        await current.getByRole('textbox', { name: 'Message' }).fill(ARRIVED);
        await current.getByRole('button', { name: 'Send', exact: true }).click();
        const retry = current.getByRole('button', { name: 'Retry', exact: true });
        const offered = await retry.waitFor({ timeout: 20_000 }).then(() => true, () => false);
        early = false;
        await retry.click({ timeout: 5_000 }).catch(() => undefined);
        const text = () => stored.findLast((m) => m.role === 'assistant' && !m.running)?.content ?? '';
        for (let i = 0; i < 120 && !text(); i++) await page.waitForTimeout(500);
        const answered = !!text() && (await current.getByText(text(), { exact: true }).first().waitFor({ timeout: 10_000 }).then(() => true, () => false));
        const questions = await current.getByText(ARRIVED, { exact: true }).count();
        const answers = text() ? await current.getByText(text(), { exact: true }).count() : 0;
        const kept = [stored.filter((m) => m.role === 'user').length, stored.filter((m) => m.role === 'assistant').length];
        const waiting = await current.getByRole('button', { name: 'Stop', exact: true }).count();
        const says = await current.getByTestId('send-failed').innerText().catch(() => '');
        await page.unroute(SENDS);
        await page.unroute(READS);
        page.off('response', seeAnswer);
        check('9 Retry on a message that did arrive sends nothing: the website chat shows the question once and its one reply once that is written, without a reload', offered && posts === 1 && answered && questions === 1 && answers === 1 && kept.join() === '1,1' && waiting === 0, { offered, posts, answered, questions, answers, stored: kept, waiting, reads, says });
      });

      // 10. A reply written over eight seconds: its first words reach the page long before its last ones, through the embed
      // host as an install runs it and a browser that takes compressed answers. Measured against the reply's own length.
      await step('10 a reply shows as it is written', async () => {
        const current = page.frames().find((x) => x.url().startsWith(`${embedUrl}/embed/${dep}`));
        await current.getByRole('textbox', { name: 'Message' }).fill('What can you help me with? (over 8 seconds)');
        const sent = Date.now();
        await current.getByRole('button', { name: 'Send', exact: true }).click();
        const stop = current.getByRole('button', { name: 'Stop', exact: true });
        await stop.waitFor({ timeout: 10_000 });
        const written = [];
        const reply = current.getByTestId('embed-chat');
        const before = (await reply.innerText()).length;
        while (await stop.isVisible()) {
          const length = (await reply.innerText()).length;
          if (length > before + 20 && length !== written.at(-1)?.[1]) written.push([Date.now() - sent, length]);
          await page.waitForTimeout(100);
        }
        const shown = { first: written[0]?.[0], end: Date.now() - sent, sizes: written.length };
        const ask = async (base) => {
          const headers = { 'X-Widget-Session': session, Origin: embedUrl, 'Content-Type': 'application/json' };
          const thread = await (await fetch(`${base}/v1/widget/${dep}/threads`, { method: 'POST', headers, body: '{}' })).json();
          return timeReply(`${base}/v1/widget/${dep}/threads/${thread.data.id}/messages`, embedUrl, session, 'What can you help me with? (over 8 seconds)');
        };
        const [direct, hosted] = await Promise.all([ask(agents), ask(embedUrl)]);
        const early = (r) => r.first < r.end / 2;
        console.log(`first words and end, ms: chat ${shown.first} ${shown.end}, direct ${direct.first} ${direct.end}, host ${hosted.first} ${hosted.end}`);
        check('10 a reply shows in the website chat as it is written, its first words before half its time has passed, through a host that compresses its answers', early(shown) && shown.sizes > 3 && early(direct) && early(hosted) && hosted.pieces > 3, { shown, direct, hosted });
      });

      // 11. Enter while a reply runs: the reply goes on and the next message waits in the box; once it has ended Enter sends it.
      await step('11 Enter while a reply runs', async () => {
        const current = page.frames().find((x) => x.url().startsWith(`${embedUrl}/embed/${dep}`));
        const HELD = 'What can you help me with? (hold 10 seconds)';
        const NEXT = 'And what else can you do?';
        const tid = await current.evaluate((d) => sessionStorage.getItem(`ops-chat:${d}:thread`), dep);
        const messages = async () => {
          const res = await fetch(`${agents}/v1/widget/${dep}/threads/${tid}`, { headers: { 'X-Widget-Session': session, Origin: embedUrl } });
          if (!res.ok) throw new Error(`reading the conversation: ${res.status} ${(await res.text()).slice(0, 200)}`);
          return (await res.json()).data.messages;
        };
        const start = (await messages()).length;
        let posts = 0;
        const countPosts = (r) => r.method() === 'POST' && /\/v1\/widget\/[^/]+\/threads\/[^/]+\/messages$/.test(r.url()) && (posts += 1);
        page.on('request', countPosts);
        const box = current.getByRole('textbox', { name: 'Message' });
        const stop = current.getByRole('button', { name: 'Stop', exact: true });
        const send = current.getByRole('button', { name: 'Send', exact: true });
        await box.fill(HELD);
        await send.click();
        await stop.waitFor({ timeout: 10_000 });
        await box.fill(NEXT);
        await box.press('Enter');
        const stillOffered = await stop.waitFor({ state: 'hidden', timeout: 3_000 }).then(() => false, () => true);
        const keptWhileRunning = await box.inputValue();
        await send.waitFor({ timeout: 60_000 });
        const keptAfter = await box.inputValue();
        const postsBefore = posts;
        const reply = (await messages()).slice(start);
        const whole = reply.length === 2 && reply[0].content === HELD && !!reply[1].content && !reply[1].stopped && !reply[1].running;
        await box.press('Enter');
        const nextRan = await stop.waitFor({ timeout: 10_000 }).then(() => true, () => false);
        await send.waitFor({ timeout: 60_000 });
        const emptied = (await box.inputValue()) === '';
        const now = (await messages()).slice(start);
        const nextOnce = now.length === 4 && now[2].content === NEXT && now[3].role === 'assistant' && !!now[3].content && !now[3].stopped && !now[3].running;
        page.off('request', countPosts);
        check(
          '11 Enter while a reply runs leaves the reply and the typed message alone, and Enter once it has ended sends the message, answered once',
          stillOffered && keptWhileRunning === NEXT && keptAfter === NEXT && postsBefore === 1 && whole && posts === 2 && emptied && nextOnce,
          { stillOffered, keptWhileRunning, keptAfter, postsBefore, posts, nextRan, emptied, messages: now.map((m) => `${m.role}${m.stopped ? ' (stopped)' : ''}${m.running ? ' (running)' : ''}: ${String(m.content).slice(0, 50)}`) },
        );
      });

      // 6. Signed out, the chat shows Sign in, which runs the page's own login.
      await step('6 signed out, Sign in runs the page login', async () => {
        const out = await (await browser.newContext()).newPage();
        out.on('pageerror', (e) => errors.push(`signed out: ${e.message}`));
        await out.goto(`${HOST}/?signedOut=1`, { waitUntil: 'domcontentloaded' });
        await out.waitForFunction(() => window.OpsChat && document.querySelector('[data-ops-chat]'), null, { timeout: 60_000 });
        await out.evaluate(() => OpsChat.open());
        let f;
        for (let i = 0; i < 240 && !f; i++) {
          f = out.frames().find((x) => x.url().startsWith(`${embedUrl}/embed/${dep}`));
          if (!f) await out.waitForTimeout(250);
        }
        await f.getByTestId('embed-signed-out').waitFor({ timeout: 120_000 });
        await f.getByRole('button', { name: 'Sign in' }).click();
        const ran = await out.waitForFunction(() => window.signIns === 1, null, { timeout: 15_000 }).then(() => true, () => false);
        check('6 signed out, Sign in runs the page login', ran);
      });

      // 7. Only listed pages may frame the chat: the page's CSP names the bank origin for it, and the console's own for
      // its Preview, and nobody for another.
      await step('7 the chat page allows framing only by the listed page', async () => {
        const url = `${embedUrl}/embed/${dep}?tenant=${tenant}`;
        const listed = (await fetch(url, { headers: { Referer: `${HOST}/` } })).headers.get('content-security-policy');
        const other = (await fetch(url, { headers: { Referer: `${OTHER}/` } })).headers.get('content-security-policy');
        const ancestors = `frame-ancestors ${HOST} ${new URL(consoleUrl).origin}`;
        check('7 the chat page allows framing only by the listed page', listed === ancestors && other === "frame-ancestors 'none'", { listed, other });
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
      for (const s of servers) s.close();
    }
  },
  { platform: true, embed: 'built' },
);

finish();
