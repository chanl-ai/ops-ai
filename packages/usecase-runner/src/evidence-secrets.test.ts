// Evidence goes on public pull requests. A secret the run knows (here, a password passed in the environment) typed into
// fields with neutral names, and sent in a URL, a header and a body, must be in none of the HAR, the trace or the logs the
// harness writes. Runs the harness's real write path in a child process against a local page, so removing the scrub calls
// from harness.ts makes it fail.
import assert from 'node:assert/strict';
import { execFile, execFileSync } from 'node:child_process';
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const CHECKOUT = resolve(fileURLToPath(new URL('.', import.meta.url)), '../../..');
const HARNESS = pathToFileURL(join(CHECKOUT, 'packages/usecase-runner/src/harness.ts')).href;
const SECRET = 'zebra-quartz-8841-secret-value';

const FIXTURE = `import { createServer } from 'node:http';
import { check, chromium, finish } from ${JSON.stringify(HARNESS)};
const server = createServer((_req, res) => res.writeHead(200, { 'content-type': 'text/html' }).end(
  '<h1>sign in</h1><input id="p"><label>Value<input></label>'));
await new Promise((done) => server.listen(0, '127.0.0.1', done));
const url = 'http://127.0.0.1:' + server.address().port + '/';
const browser = await chromium.launch();
try {
  const page = await (await browser.newContext()).newPage();
  await page.goto(url);
  await page.fill('#p', process.env.FIXTURE_PASSWORD);
  await page.getByLabel('Value').fill(process.env.FIXTURE_PASSWORD);
  await page.evaluate(async ([u, secret]) => {
    await fetch(u + 'api?q=' + secret, { method: 'POST', headers: { 'X-Custom': secret }, body: secret });
  }, [url, process.env.FIXTURE_PASSWORD]);
  console.log('typed ' + process.env.FIXTURE_PASSWORD);
  check('typed', true);
} finally {
  await browser.close();
  server.close();
}
finish();
`;

/** Every text a zip holds, and the plain files as they are, so one search covers the HAR, the trace and the logs. */
function textOf(dir: string): string {
  const paths = readdirSync(dir, { recursive: true, withFileTypes: true })
    .filter((e) => e.isFile() && !e.name.endsWith('.webm'))
    .map((e) => join(e.parentPath, e.name));
  return paths
    .map((p) =>
      p.endsWith('.zip')
        ? execFileSync('python3', ['-I', '-c', 'import sys,zipfile\nz=zipfile.ZipFile(sys.argv[1])\nprint("".join(z.read(n).decode("utf8","replace") for n in z.namelist()))', p], { encoding: 'utf8' })
        : readFileSync(p, 'utf8'),
    )
    .join('\n');
}

test('a secret the run knows is in none of the HAR, trace or logs, whatever the field is called', async () => {
  const root = mkdtempSync(join(tmpdir(), 'ucsecret-'));
  try {
    const script = join(root, 'fixture.mjs');
    writeFileSync(script, FIXTURE);
    const evidence = join(root, 'evidence');
    const out = await new Promise<string>((done) =>
      execFile('node', [script], { env: { ...process.env, OPS_EVIDENCE_DIR: evidence, FIXTURE_PASSWORD: SECRET }, timeout: 120_000 }, (_e, stdout, stderr) => done(`${stdout}\n${stderr}`)),
    );
    assert.match(out, /PASS typed/);
    const kept = textOf(evidence);
    assert.match(kept, /Frame/, 'the trace was written');
    assert.match(kept, /"entries"/, 'the HAR was written');
    assert.equal(kept.includes(SECRET), false, 'the secret is still in the evidence');
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
