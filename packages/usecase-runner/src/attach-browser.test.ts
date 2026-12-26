// A ui use case drives an already running Chrome when OPS_USECASE_CHROME_URL holds its DevTools address, and starts
// its own browser when the variable is unset. Driven through the harness's own chromium, as every ui script imports it.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync, mkdtempSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { chromium as playwrightChromium } from 'playwright';
import { runToItsEnd } from './script-run.ts';

const HARNESS = join(import.meta.dirname, 'harness.ts');
const CHROME_URL_VARIABLE = 'OPS_USECASE_CHROME_URL';

function freePort(): Promise<number> {
  return new Promise((done, fail) => {
    const server = createServer();
    server.once('error', fail);
    server.listen(0, '127.0.0.1', () => {
      const address = server.address();
      const port = typeof address === 'object' && address ? address.port : 0;
      server.close(() => done(port));
    });
  });
}

/**
 * Runs a ui script that opens one page titled `title`, then prints whether the Chrome at `chromeUrl` lists that page
 * while it is open. `pageScript` runs in the page; `chromeUrlInEnvironment` is what the script's environment holds.
 */
function runScript(
  chromeUrl: string,
  title: string,
  chromeUrlInEnvironment: string | undefined,
  pageScript = '',
): { code: number; out: string; listed: boolean } {
  const dir = mkdtempSync(join(tmpdir(), 'uc-attach-'));
  const file = join(dir, 'script.ts');
  const html = `<title>${title}</title><script>${pageScript}</script>`;
  writeFileSync(
    file,
    `import { check, chromium, finish } from ${JSON.stringify(HARNESS)};
const browser = await chromium.launch();
const page = await browser.newPage();
await page.setContent(${JSON.stringify(html)});
await page.waitForFunction(() => document.title === ${JSON.stringify(title)});
let listed = false;
const deadline = Date.now() + 3000;
while (!listed && Date.now() < deadline) {
  const targets = await (await fetch(${JSON.stringify(`${chromeUrl}/json/list`)})).json();
  listed = targets.some((target) => target.title === ${JSON.stringify(title)});
  if (!listed) await new Promise((next) => setTimeout(next, 100));
}
console.log('LISTED ' + listed);
check('the page opened', true);
await browser.close();
finish();
`,
  );
  const env = { ...process.env };
  delete env[CHROME_URL_VARIABLE];
  if (chromeUrlInEnvironment !== undefined) env[CHROME_URL_VARIABLE] = chromeUrlInEnvironment;
  const { code, out } = runToItsEnd(file, { env });
  return { code, out, listed: /^LISTED true$/m.test(out) };
}

test('a script drives the running Chrome the variable names, leaves it running, and is watched like a launched one', async () => {
  const port = await freePort();
  const chromeUrl = `http://127.0.0.1:${port}`;
  const running = await playwrightChromium.launch({ args: [`--remote-debugging-port=${port}`] });
  try {
    // Without the variable the script starts its own browser, so the running Chrome never lists its page.
    const own = runScript(chromeUrl, `own-${randomUUID()}`, undefined);
    assert.equal(own.code, 0, own.out);
    assert.equal(own.listed, false, `a script with no ${CHROME_URL_VARIABLE} opened its page in the running Chrome\n${own.out}`);

    const empty = runScript(chromeUrl, `empty-${randomUUID()}`, '');
    assert.equal(empty.code, 0, empty.out);
    assert.equal(empty.listed, false, `a script with an empty ${CHROME_URL_VARIABLE} opened its page in the running Chrome\n${empty.out}`);

    const attached = runScript(chromeUrl, `attached-${randomUUID()}`, chromeUrl);
    assert.equal(attached.code, 0, attached.out);
    assert.equal(attached.listed, true, `the script's page is not in the running Chrome at ${chromeUrl}\n${attached.out}`);

    // Closing the script's browser ends its connection, never a Chrome the script did not start.
    const version = await fetch(`${chromeUrl}/json/version`);
    assert.equal(version.ok, true, 'the running Chrome stopped answering after the script closed its browser');
    assert.equal(running.isConnected(), true, 'the running Chrome ended when the script closed its browser');

    // A page in the running Chrome that reads mock data fails the run, as in a launched browser.
    const mock = runScript(
      chromeUrl,
      `attached-${randomUUID()}`,
      chromeUrl,
      'console.warn("[ops-ai sample data] connect.get on /build/channels/mcp")',
    );
    assert.equal(mock.listed, true, mock.out);
    assert.equal(mock.code, 1, mock.out);
    assert.match(mock.out, /FAIL the page draws no sample data: \/build\/channels\/mcp: connect\.get/);
  } finally {
    await running.close();
  }
});

/** Starts a Chromium that answers DevTools on a free port, hands its address to `body`, and always closes it. */
async function withRunningChrome(args: string[], body: (chromeUrl: string) => Promise<void>): Promise<void> {
  const port = await freePort();
  const running = await playwrightChromium.launch({ args: [`--remote-debugging-port=${port}`, ...args] });
  try {
    await body(`http://127.0.0.1:${port}`);
  } finally {
    await running.close();
  }
}

interface Tab {
  id: string;
  title: string;
  webSocketDebuggerUrl: string;
}

async function listedTabs(chromeUrl: string): Promise<Tab[]> {
  return (await (await fetch(`${chromeUrl}/json/list`)).json()) as Tab[];
}

/** Evaluates `expression` in a tab over its own DevTools socket, so reading the tab changes nothing about it. */
function evaluateInTab(tab: Tab, expression: string): Promise<unknown> {
  return new Promise((done, fail) => {
    const socket = new WebSocket(tab.webSocketDebuggerUrl);
    const timer = setTimeout(() => {
      socket.close();
      fail(new Error(`no answer from the tab for ${expression}`));
    }, 5000);
    socket.onopen = () => socket.send(JSON.stringify({ id: 1, method: 'Runtime.evaluate', params: { expression, returnByValue: true } }));
    socket.onerror = () => {
      clearTimeout(timer);
      fail(new Error(`the tab's DevTools socket failed for ${expression}`));
    };
    socket.onmessage = (message) => {
      const answer = JSON.parse(String(message.data)) as { id?: number; result?: { result?: { value?: unknown } } };
      if (answer.id !== 1) return;
      clearTimeout(timer);
      socket.close();
      done(answer.result?.result?.value);
    };
  });
}

/** Opens a tab in the running Chrome the way a person's tab is there: in its default context, before any script attaches. */
async function openPersonsTab(chromeUrl: string, title: string): Promise<Tab> {
  const tab = (await (await fetch(`${chromeUrl}/json/new?about:blank`, { method: 'PUT' })).json()) as Tab;
  await evaluateInTab(tab, `document.title = ${JSON.stringify(title)}`);
  return tab;
}

async function until(condition: () => boolean | Promise<boolean>, timeoutMs: number): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    if (await condition()) return true;
    if (Date.now() >= deadline) return false;
    await new Promise((next) => setTimeout(next, 50));
  }
}

const IMPORT_HARNESS = (names: string) => `import { ${names} } from ${JSON.stringify(HARNESS)};\n`;
/** Script source: resolves once the Chrome at `chromeUrl` lists a page titled `title`, for up to 3 s. */
const LISTED_IN = (chromeUrl: string, title: string) => `let listed = false;
const listedBy = Date.now() + 3000;
while (!listed && Date.now() < listedBy) {
  const targets = await (await fetch(${JSON.stringify(`${chromeUrl}/json/list`)})).json();
  listed = targets.some((target) => target.title === ${JSON.stringify(title)});
  if (!listed) await new Promise((next) => setTimeout(next, 100));
}
console.log('LISTED ' + listed);
`;

/**
 * Starts a ui script whose whole text is `source(dir)`, `dir` being a folder of its own; `exited` resolves with its
 * exit code and everything it printed.
 */
function startScript(source: (dir: string) => string, chromeUrlInEnvironment: string | undefined): { dir: string; exited: Promise<{ code: number | null; out: string }> } {
  const dir = mkdtempSync(join(tmpdir(), 'uc-attach-'));
  const file = join(dir, 'script.ts');
  writeFileSync(file, source(dir));
  const env = { ...process.env };
  delete env[CHROME_URL_VARIABLE];
  if (chromeUrlInEnvironment !== undefined) env[CHROME_URL_VARIABLE] = chromeUrlInEnvironment;
  const child = spawn(process.execPath, [file], { env, stdio: ['ignore', 'pipe', 'pipe'], timeout: 45_000, killSignal: 'SIGKILL' });
  let out = '';
  child.stdout.on('data', (chunk) => (out += String(chunk)));
  child.stderr.on('data', (chunk) => (out += String(chunk)));
  const exited = new Promise<{ code: number | null; out: string }>((done) => child.on('close', (code) => done({ code, out })));
  return { dir, exited };
}

const PREFERS_DARK = "matchMedia('(prefers-color-scheme: dark)').matches";

test('a tab open before a script attached keeps its colour scheme while the script runs and stays open after it', async () => {
  // The switch makes every tab of the running Chrome prefer the dark colour scheme, as a person's Chrome in dark mode does.
  await withRunningChrome(['--blink-settings=preferredColorScheme=0'], async (chromeUrl) => {
    const title = `a-persons-tab-${randomUUID()}`;
    const tab = await openPersonsTab(chromeUrl, title);
    assert.equal(await evaluateInTab(tab, PREFERS_DARK), true, 'the tab does not prefer dark before any script attached, so this test would prove nothing');

    // The script opens a page of its own, says it is attached, and stays attached until it is released.
    const script = startScript(
      (dir) => `${IMPORT_HARNESS('chromium')}import { existsSync, writeFileSync } from 'node:fs';
const browser = await chromium.launch();
const page = await browser.newPage();
await page.setContent('<title>the script page</title>');
writeFileSync(${JSON.stringify(join(dir, 'attached'))}, '');
const releasedBy = Date.now() + 20000;
while (!existsSync(${JSON.stringify(join(dir, 'release'))}) && Date.now() < releasedBy) await new Promise((next) => setTimeout(next, 50));
await browser.close();
`,
      chromeUrl,
    );
    let during: unknown;
    try {
      const attached = await until(() => existsSync(join(script.dir, 'attached')), 30_000);
      if (attached) during = await evaluateInTab(tab, PREFERS_DARK);
    } finally {
      writeFileSync(join(script.dir, 'release'), '');
    }
    const ended = await script.exited;
    assert.equal(ended.code, 0, ended.out);
    assert.equal(during, true, 'the tab that was already open stopped preferring dark while a script was attached to its Chrome');
    assert.equal(await evaluateInTab(tab, PREFERS_DARK), true, 'the tab that was already open no longer prefers dark after the script ended');
    assert.equal((await listedTabs(chromeUrl)).some((listed) => listed.id === tab.id && listed.title === title), true, 'the tab that was already open is gone after the script ended');
  });
});

test('a script attached to a running Chrome is slowed by the slowMo it asks for', async () => {
  // slowMo waits after each action on a page (a reload, a click, a navigation), never after a read such as page.title().
  await withRunningChrome([], async (chromeUrl) => {
    const script = startScript(
      () => `${IMPORT_HARNESS('chromium')}const browser = await chromium.launch({ slowMo: 400 });
const page = await browser.newPage();
const started = Date.now();
await page.reload();
await page.reload();
await page.reload();
console.log('ELAPSED ' + (Date.now() - started));
await browser.close();
`,
      chromeUrl,
    );
    const ended = await script.exited;
    assert.equal(ended.code, 0, ended.out);
    const elapsed = Number(/^ELAPSED (\d+)$/m.exec(ended.out)?.[1] ?? Number.NaN);
    assert.ok(elapsed >= 800, `three reloads at slowMo 400 took ${elapsed} ms attached; each should wait 400 ms`);
  });
});

test('a script that throws, or exits with its page open, leaves the running Chrome up and takes its page with it', async () => {
  await withRunningChrome([], async (chromeUrl) => {
    const endings = { throws: `throw new Error('the script failed');`, exits: `process.exit(1);` };
    for (const [how, ending] of Object.entries(endings)) {
      const title = `${how}-${randomUUID()}`;
      const script = startScript(
        () => `${IMPORT_HARNESS('chromium')}const browser = await chromium.launch();
const page = await browser.newPage();
await page.setContent(${JSON.stringify(`<title>${title}</title>`)});
${LISTED_IN(chromeUrl, title)}${ending}
`,
        chromeUrl,
      );
      const ended = await script.exited;
      assert.match(ended.out, /^LISTED true$/m, `the script that ${how} never had its page in the running Chrome\n${ended.out}`);
      // Exactly 1: a script ended by a signal has no code at all, which is not 0 either.
      assert.equal(ended.code, 1, ended.out);
      assert.equal((await fetch(`${chromeUrl}/json/version`)).ok, true, `the running Chrome stopped answering after a script that ${how}`);
      const gone = await until(async () => !(await listedTabs(chromeUrl)).some((listed) => listed.title === title), 3000);
      assert.equal(gone, true, `the page of a script that ${how} is still open in the running Chrome`);
    }
  });
});

test("ownPage is the page the script opened last, never a tab that was already open in the running Chrome", async () => {
  await withRunningChrome([], async (chromeUrl) => {
    const persons = `a-persons-tab-${randomUUID()}`;
    await openPersonsTab(chromeUrl, persons);
    // Prints what ownPage answers before the script opened a page, after browser.newPage(), and after a page in a
    // context of its own.
    const source = () => `${IMPORT_HARNESS('chromium, ownPage')}const browser = await chromium.launch();
console.log('NONE ' + (ownPage(browser) === undefined));
const first = await browser.newPage();
await first.setContent('<title>the-scripts-first-page</title>');
console.log('FIRST ' + (await ownPage(browser)?.title()));
const second = await (await browser.newContext()).newPage();
await second.setContent('<title>the-scripts-second-page</title>');
console.log('SECOND ' + (await ownPage(browser)?.title()));
await browser.close();
`;
    for (const [where, chromeUrlInEnvironment] of [['attached to a running Chrome', chromeUrl], ['in a browser of its own', undefined]] as const) {
      const ended = await startScript(source, chromeUrlInEnvironment).exited;
      assert.equal(ended.code, 0, `a script ${where} could not ask for its own page\n${ended.out}`);
      assert.doesNotMatch(ended.out, new RegExp(persons), `a script ${where} was given a tab it did not open`);
      assert.match(ended.out, /^NONE true$/m, `a script ${where} that opened no page was given one\n${ended.out}`);
      assert.match(ended.out, /^FIRST the-scripts-first-page$/m, ended.out);
      assert.match(ended.out, /^SECOND the-scripts-second-page$/m, ended.out);
    }
  });
});
