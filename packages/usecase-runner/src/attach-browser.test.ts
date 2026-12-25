// A ui use case drives an already running Chrome when OPS_USECASE_CHROME_URL holds its DevTools address, and starts
// its own browser when the variable is unset. Driven through the harness's own chromium, as every ui script imports it.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { chromium as playwrightChromium } from 'playwright';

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
): { code: number | null; out: string; listed: boolean } {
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
  const r = spawnSync(process.execPath, [file], { encoding: 'utf8', timeout: 60_000, env });
  const out = `${r.stdout}${r.stderr}`;
  return { code: r.status, out, listed: /^LISTED true$/m.test(out) };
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
