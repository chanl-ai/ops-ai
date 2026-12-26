// A ui use case fails when a page it opens reads the console's mock beside real services, unless the script declares
// that page as sample data. Driven through the harness's own chromium, as every ui script imports it.
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { runToItsEnd } from './script-run.ts';

const HARNESS = join(import.meta.dirname, 'harness.ts');

/** Runs one ui script that opens a page reading sample data. */
function runScript(body: string, limitMs?: number): { code: number; out: string } {
  const dir = mkdtempSync(join(tmpdir(), 'uc-sample-'));
  const file = join(dir, 'script.ts');
  writeFileSync(
    file,
    `import { check, chromium, expectSampleData, expectSampleDataOn, finish } from ${JSON.stringify(HARNESS)};
const browser = await chromium.launch();
const page = await browser.newPage();
${body}
await page.setContent('<script>console.warn("[ops-ai sample data] lookups.get on *"); console.warn("[ops-ai sample data] connect.get on /build/channels/mcp")</script>');
await page.waitForTimeout(300);
check('the page opened', true);
await browser.close();
finish();
`,
  );
  return runToItsEnd(file, { limitMs });
}

test('a page that reads mock data fails the run, and a declared one does not', () => {
  const undeclared = runScript('');
  assert.equal(undeclared.code, 1, undeclared.out);
  assert.match(undeclared.out, /FAIL the page draws no sample data: \/build\/channels\/mcp: connect\.get/);
  // The shell's reads on every page are reported elsewhere, never as a page's failure.
  assert.doesNotMatch(undeclared.out, /lookups\.get/);

  const declared = runScript("expectSampleData('/build/channels');");
  assert.equal(declared.code, 0, declared.out);
});

test('a page declared with expectSampleDataOn covers that page only, not the pages under it', () => {
  const exact = runScript("expectSampleDataOn('/build/channels');");
  assert.equal(exact.code, 1, exact.out);
  assert.match(exact.out, /FAIL the page draws no sample data: \/build\/channels\/mcp: connect\.get/);
  const own = runScript("expectSampleDataOn('/build/channels/mcp');");
  assert.equal(own.code, 0, own.out);
});

test('a script stopped at its limit is reported as stopped, never as a check that failed', () => {
  assert.throws(() => runScript('', 1), /the script was stopped at its limit of 1 ms: no check failed/);
});

test('a script that crashed is reported as ended by its signal, not as too slow', () => {
  assert.throws(() => runScript("process.kill(process.pid, 'SIGKILL');\nawait new Promise(() => {});"), (e: Error) => {
    assert.match(e.message, /the script was ended by SIGKILL: no check failed/);
    assert.doesNotMatch(e.message, /too slow/);
    return true;
  });
});
