import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

// The panel has no renderer in these tests, so its wiring is read from its source: it draws what `panelView` decided
// and decides nothing of its own, which is what the view's tests in lib/sync-progress.test.ts then prove.
const panel = readFileSync(new URL('./source-sync-progress.tsx', import.meta.url), 'utf8');

test('the Sync panel takes its state, button, files and note from panelView and from nowhere else', () => {
  assert.match(panel, /const view = panelView\(\{ pending: runs\.isPending, failed: runs\.isError && !runs\.data, asked, run, source: \{ itemsFailed: s\.itemsFailed, canEdit: s\.canEdit, revoked: s\.status === 'revoked' \} \}\)/);
  for (const own of ['syncProgress(', 'tryAgain(', 'failedFiles(', 'if (runs.isPending)', 'if (runs.isError']) assert.ok(!panel.includes(own), `the panel decides ${own} itself`);
});

test('loading, error, the button and the note are each drawn from the view', () => {
  assert.match(panel, /if \(view\.state === 'loading'\)[\s\S]{0,200}sync-progress-loading/);
  assert.match(panel, /if \(view\.state === 'error'\)[\s\S]{0,300}sync-progress-error/);
  assert.match(panel, /view\.button === 'hidden' \? undefined : \([\s\S]{0,260}sync-try-again/);
  assert.match(panel, /\{view\.note\}/);
  assert.match(panel, /data-state=\{view\.state\}/);
});
