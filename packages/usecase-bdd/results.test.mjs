// The two ways a run's verdict could lie: a result file left by an earlier run, and a run in which no story ran.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { readFresh, exitCode } from './results.mjs';

test('a result file written before this run started is refused, not read', () => {
  const dir = mkdtempSync(join(tmpdir(), 'uc-results-'));
  const raw = join(dir, 'raw-api.json');
  writeFileSync(raw, JSON.stringify({ suites: [{ title: 'old', specs: [] }] }));
  const startedAfter = Date.now() + 60_000;
  assert.equal(readFresh(raw, startedAfter), null);
  assert.deepEqual(readFresh(raw, 0)?.suites?.[0]?.title, 'old');
});

test('a run where no story worked or broke exits non-zero', () => {
  const skipped = [{ status: 'not run' }, { status: 'not available' }];
  assert.notEqual(exitCode([]), 0);
  assert.notEqual(exitCode(skipped), 0);
  assert.equal(exitCode([{ status: 'works' }, ...skipped]), 0);
  assert.equal(exitCode([{ status: 'works' }, { status: 'broken' }]), 1);
});
