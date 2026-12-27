// A person's password must never reach a command line (any local process can read it with ps) or an error line
// (run.mjs prints it and writes it to result.json). It goes to the bridge in the environment only.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { callPython } from './bridge.mjs';

const SECRET = 'S3CRET-not-a-real-password';

test("a person's password goes to the bridge in its environment, never on its command line or in an error", () => {
  const dir = mkdtempSync(join(tmpdir(), 'uc-bridge-'));
  const seen = join(dir, 'seen.json');
  // A stand-in for python: records what it was given, echoes the password on stderr as a crash would, and fails.
  const fake = join(dir, 'fake.mjs');
  writeFileSync(fake, `import { readFileSync, writeFileSync } from 'node:fs';
let stdin = ''; try { stdin = readFileSync(0, 'utf8'); } catch {}
writeFileSync(${JSON.stringify(seen)}, JSON.stringify({ argv: process.argv.slice(2), stdin, env: process.env.UC_PW_JAMES }));
process.stderr.write('Traceback: sign_in failed for ' + process.env.UC_PW_JAMES + ' ' + process.argv.slice(2).join(' ') + '\\n');
process.exit(1);
`);
  const args = { console: 'http://localhost:3016', people: { James: { email: 'james@example.com', password: SECRET, team: 't' } } };
  let error;
  try { callPython('me', args, { py: process.execPath, script: fake, cwd: dir, flags: [] }); } catch (e) { error = e; }
  assert.ok(error, 'the bridge failed, so the call throws');
  assert.ok(!String(error.message).includes(SECRET), `the error names the password: ${error.message}`);
  const got = JSON.parse(readFileSync(seen, 'utf8'));
  assert.ok(!got.argv.join(' ').includes(SECRET), `the command line holds the password: ${got.argv.join(' ')}`);
  assert.ok(!got.stdin.includes(SECRET), 'the standard input holds the password');
  assert.equal(got.env, SECRET, 'the bridge reads the password from its environment');
});
