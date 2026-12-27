// runToItsEnd, by failure mode: a script that ignores the request to stop runs on past its limit; a script that prints
// more than Node's default buffer holds reads as one that never ran.
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { runToItsEnd } from './script-run.ts';

function script(source: string): { file: string; dir: string } {
  const dir = mkdtempSync(join(tmpdir(), 'script-run-'));
  const file = join(dir, 'script.mjs');
  writeFileSync(file, source);
  return { file, dir };
}

test('a script that ignores the request to stop ends at its limit', () => {
  // It would end by itself after 8 s, so a run that only asks shows as a late return and not as a hung test.
  const { file, dir } = script(`process.on('SIGTERM', () => {});\nsetTimeout(() => process.exit(0), 8000);\n`);
  try {
    const started = Date.now();
    assert.throws(() => runToItsEnd(file, { limitMs: 1500 }), /was stopped at its limit of 1500 ms/);
    const took = Date.now() - started;
    assert.ok(took < 6000, `returned after ${took} ms with a limit of 1500 ms`);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('a script that prints more than one megabyte is read to its end', () => {
  const { file, dir } = script(`process.stdout.write('x'.repeat(2_000_000));\nprocess.exitCode = 1;\n`);
  try {
    const { code, out } = runToItsEnd(file, { limitMs: 30_000 });
    assert.deepEqual([code, out.length], [1, 2_000_000]);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
