// The list is how people see which walks ran and how long ago; these are the ways it can mislead.
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { saveRun } from './stories.ts';
import { formatList, type IndexRow } from './usecase-index.ts';

const NOW = Date.parse('2026-12-09T12:00:00Z');
const daysAgo = (d: number) => new Date(NOW - d * 86_400_000).toISOString();
const row = (id: string, layers: IndexRow['layers']): IndexRow => ({ id, area: 'agents-service', title: id, layers, doc: '' });
const PASS = { passed: ['1 a'], failed: [] };

test('a pass over seven days old reads old, a fresh pass ok, and a failure stays FAILED however old', () => {
  const root = mkdtempSync(join(tmpdir(), 'uclist-'));
  process.env.OPS_EVIDENCE_DIR = join(root, 'evidence');
  saveRun(root, { id: 'uc-901', layer: 'ui', at: daysAgo(2), exit: 0, checks: PASS });
  saveRun(root, { id: 'uc-902', layer: 'ui', at: daysAgo(9), exit: 0, checks: PASS });
  saveRun(root, { id: 'uc-903', layer: 'ui', at: daysAgo(30), exit: 1, checks: { passed: [], failed: ['1 a'] } });
  const out = formatList(root, [row('uc-901', ['ui']), row('uc-902', ['ui']), row('uc-903', ['ui']), row('uc-904', ['ui'])], undefined, NOW);
  assert.match(out, /uc-901 .* ui ok 2d$/m);
  assert.match(out, /uc-902 .* ui old 9d$/m);
  assert.match(out, /uc-903 .* ui FAILED 30d$/m);
  assert.match(out, /uc-904 .* not run$/m);
  assert.match(out, /4 use cases; runs: 1 ok, 1 FAILED, 1 old .*, 1 not run/);
  delete process.env.OPS_EVIDENCE_DIR;
});

test('LAYER=ui lists only use cases with a ui script, only their ui run, and the last screen walk of each console', () => {
  const root = mkdtempSync(join(tmpdir(), 'uclist-'));
  const evidence = join(root, 'evidence');
  process.env.OPS_EVIDENCE_DIR = evidence;
  saveRun(root, { id: 'uc-911', layer: 'api', at: daysAgo(1), exit: 1, checks: { passed: [], failed: ['1 a'] } });
  saveRun(root, { id: 'uc-911', layer: 'ui', at: daysAgo(1), exit: 0, checks: PASS });
  mkdirSync(evidence, { recursive: true });
  const walk = (origin: string, failed: number) => JSON.stringify({ at: daysAgo(0), origin, commit: 'abc1234', routes: ['/tools'], pages: 4, failed, failing: failed ? ['/tools admin 1440'] : [], report: 'r.md' });
  writeFileSync(join(evidence, 'screen-walks.jsonl'), `${walk('http://localhost:3016', 3)}\n{"cut short\n${walk('http://localhost:3016', 1)}\n`);
  const out = formatList(root, [row('uc-911', ['api', 'ui']), row('uc-912', ['api'])], 'ui', NOW);
  assert.match(out, /uc-911 .* ui ok 1d$/m);
  assert.doesNotMatch(out, /uc-912|api FAILED/);
  const walks = out.split('\n').filter((l) => l.startsWith('screen walk'));
  assert.deepEqual(walks.length, 1);
  assert.match(walks[0], /localhost:3016 .* 4 pages, 1 failed \(\/tools admin 1440\)/);
  delete process.env.OPS_EVIDENCE_DIR;
});
