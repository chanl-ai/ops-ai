// The two ways a run's verdict could lie: a result file left by an earlier run, and a run in which no story ran.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { readFresh, exitCode, neverRan, storiesFrom } from './results.mjs';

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

// Playwright marks a test ok when its outcome is "skipped", and the outcome is "skipped" for a test with no result
// and for one whose last result was interrupted; neither ran its Then lines.
test('a story that never ran or was interrupted reads as broken, and the run does not pass', () => {
  const spec = (results) => ({ suites: [{ title: 'f.feature', file: 'f.feature', suites: [{ title: 'Signing in',
    specs: [{ title: 'James signs in', ok: true, tests: [{ annotations: [], results }] }] }] }] });
  for (const results of [[], [{ status: 'interrupted', steps: [] }]]) {
    const stories = storiesFrom(spec(results), { layer: 'api', url: 'http://localhost:3016' });
    assert.equal(stories[0].status, 'broken', JSON.stringify(results));
    assert.notEqual(exitCode(stories), 0);
  }
  const passed = storiesFrom(spec([{ status: 'passed', steps: [] }]), { layer: 'api', url: 'x' });
  assert.equal(passed[0].status, 'works');
});

test('a story that no layer can drive is named, not passed over', () => {
  const row = (story, layer, status) => ({ feature: 'Chat', story, layer, status });
  const rows = [row('asks', 'api', 'not available'), row('asks', 'ui', 'not available'), row('reads', 'api', 'works'),
    row('reads', 'ui', 'not available')];
  assert.deepEqual(neverRan(rows), ['Chat / asks']);
});
