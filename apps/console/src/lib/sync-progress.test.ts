import assert from 'node:assert/strict';
import { test } from 'node:test';

import { failedFiles, NAMED_WHEN_ENDED, NOT_READ_AGAIN, panelView, SKIPS_UNCHANGED, syncProgress, tryAgain } from './sync-progress.ts';

const run = (status: string, counts: Record<string, number> = {}, more: Record<string, unknown> = {}) => ({ status, counts, errors: [], ...more });

test('a source that never ran says so, and one whose last run ended clean says nothing is running', () => {
  assert.deepEqual(syncProgress(null, 0), { kind: 'never' });
  assert.deepEqual(syncProgress(run('success', { listed: 4, upserted: 4 }), 0), { kind: 'idle' });
  assert.deepEqual(syncProgress(run('skipped'), 0), { kind: 'idle' });
});

test('a queued run is waiting, never drawn as running', () => {
  assert.deepEqual(syncProgress(run('queued', {}, { waiting: 'worker' }), 0), { kind: 'waiting' });
  assert.deepEqual(syncProgress(run('queued', {}, { nextTryAt: '2026-12-25T10:00:00Z', retryReason: 'The site answered 503.' }), 3), { kind: 'waiting' });
});

test('a running run with a known total says how far it is', () => {
  assert.deepEqual(syncProgress(run('running', { total: 40, checked: 10, failed: 1 }), 0), { kind: 'running', line: '10 of 40 items checked, 1 failed', percent: 25 });
  assert.deepEqual(syncProgress(run('running', { total: 1, checked: 1 }), 0), { kind: 'running', line: '1 of 1 item checked, 0 failed', percent: 100 });
});

test('a running run that is still listing has no percentage: not 0, not a division by nothing', () => {
  assert.deepEqual(syncProgress(run('running', { listed: 12 }), 0), { kind: 'running', line: '12 items listed so far, 0 failed', percent: null });
  assert.deepEqual(syncProgress(run('running', { total: 0, checked: 0 }), 0), { kind: 'running', line: '0 items listed so far, 0 failed', percent: null });
  assert.deepEqual(syncProgress(run('running', { total: 5, checked: 9 }), 0), { kind: 'running', line: '9 of 5 items checked, 0 failed', percent: 100 });
});

test('a run that failed outright says why, from the error that names no item, else the first one', () => {
  const listing = { phase: 'list', errorClass: 'auth', message: 'The site answered 401.' };
  assert.deepEqual(syncProgress(run('failed', {}, { errors: [{ itemTitle: 'a.pdf', phase: 'parse', errorClass: 'parse', message: 'No text.' }, listing] }), 0), { kind: 'failed', reason: 'The site answered 401.' });
  assert.deepEqual(syncProgress(run('failed', {}, { errors: [{ itemTitle: 'a.pdf', phase: 'parse', errorClass: 'parse', message: 'No text.' }] }), 1), { kind: 'failed', reason: 'No text.' });
  assert.deepEqual(syncProgress(run('failed', {}, { retryReason: 'The worker stopped.' }), 0), { kind: 'failed', reason: 'The worker stopped.' });
  assert.deepEqual(syncProgress(run('failed'), 0), { kind: 'failed', reason: null });
});

test('files that failed are said whatever the last run was, since a later clean run does not read them again', () => {
  assert.deepEqual(syncProgress(run('partial', { listed: 3, failed: 1 }), 1), { kind: 'failures' });
  assert.deepEqual(syncProgress(run('success', { listed: 3 }), 2), { kind: 'failures' });
  assert.deepEqual(syncProgress(run('cancelled'), 2), { kind: 'failures' });
  assert.deepEqual(syncProgress(run('cancelled'), 0), { kind: 'idle' });
});

test('Try again is offered for failures to a person who may change the source, and to nobody else', () => {
  assert.equal(tryAgain({ kind: 'failures' }, { canEdit: true, revoked: false }), 'offer');
  assert.equal(tryAgain({ kind: 'failed', reason: null }, { canEdit: true, revoked: false }), 'offer');
  assert.equal(tryAgain({ kind: 'failures' }, { canEdit: false, revoked: false }), 'hidden');
  assert.equal(tryAgain({ kind: 'failed', reason: 'x' }, { canEdit: false, revoked: false }), 'hidden');
});

test('Try again is not offered while a run is going or waiting, when nothing failed, or when the connection is revoked', () => {
  for (const p of [{ kind: 'running', line: '', percent: null }, { kind: 'waiting' }, { kind: 'idle' }, { kind: 'never' }] as const) assert.equal(tryAgain(p, { canEdit: true, revoked: false }), 'hidden');
  assert.equal(tryAgain({ kind: 'failures' }, { canEdit: true, revoked: true }), 'blocked');
});

test('the files a run failed on are named once each with the reason, and an error that names no file is not a file', () => {
  const errors = [
    { itemId: 'i1', itemTitle: 'broken.pdf', phase: 'parse', errorClass: 'parse', message: 'The PDF asks for a password.' },
    { phase: 'list', errorClass: 'fetch', message: 'The folder could not be listed.' },
    { itemId: 'i1', itemTitle: 'broken.pdf', phase: 'store', errorClass: 'parse', message: 'Nothing to store.' },
    { itemId: 'i2', itemTitle: null, phase: 'get', errorClass: 'fetch', message: null },
  ];
  assert.deepEqual(failedFiles(run('partial', { failed: 2 }, { errors })), [
    { key: 'i1', id: 'i1', name: 'broken.pdf', reason: 'The PDF asks for a password.', errorClass: 'parse' },
    { key: 'i2', id: 'i2', name: 'i2', reason: null, errorClass: 'fetch' },
  ]);
  assert.deepEqual(failedFiles(null), []);
  assert.deepEqual(failedFiles(run('failed', {}, { errors: [errors[1]] })), []);
});

const broken = { itemId: 'itm_1', itemTitle: 'broken.pdf', message: 'The file asks for a password.' };
const builder = { itemsFailed: 1, canEdit: true, revoked: false };
const seen = (r: ReturnType<typeof run> | null, source = builder, read: { pending?: boolean; failed?: boolean } = {}) => panelView({ pending: false, failed: false, run: r, source, ...read });

test('a retry or a full run that is queued or running says the files are named when it ends, never that it did not read them', () => {
  for (const trigger of ['retry', 'full'])
    for (const status of ['queued', 'running']) {
      const view = seen(run(status, { total: 1, checked: 0 }, { trigger }));
      assert.equal(view.note, NAMED_WHEN_ENDED, `${trigger} ${status}`);
      assert.deepEqual(view.files, []);
    }
});

test('a Sync now, scheduled or settings run that is going skips unchanged failed files, so it never claims to read them again', () => {
  for (const trigger of ['manual', 'schedule', 'settings', undefined])
    for (const status of ['queued', 'running']) {
      const view = seen(run(status, { total: 4, checked: 1 }, trigger ? { trigger } : {}));
      assert.equal(view.note, SKIPS_UNCHANGED, `${trigger} ${status}`);
      assert.doesNotMatch(view.note ?? '', /again/);
    }
});

test('a run that ended without naming the failed files says it did not read them again, and one that names them says nothing', () => {
  assert.equal(seen(run('success', { listed: 2, unchanged: 2 })).note, NOT_READ_AGAIN);
  assert.equal(seen(run('partial', { failed: 1 }, { errors: [broken] })).note, null);
  assert.equal(seen(run('success'), { ...builder, itemsFailed: 0 }).note, null);
});

test('a person who may not change the source sees the failed file and no Try again', () => {
  const ended = run('partial', { failed: 1 }, { errors: [broken] });
  const viewer = seen(ended, { ...builder, canEdit: false });
  assert.equal(viewer.button, 'hidden');
  assert.equal(viewer.state, 'failures');
  assert.deepEqual(viewer.files.map((f) => f.name), ['broken.pdf']);
  assert.equal(seen(ended).button, 'offer');
  assert.equal(seen(run('failed', {}, { errors: [{ message: 'The site refused the sign-in.' }] }), { ...builder, canEdit: false }).button, 'hidden');
});

test('while the newest run is being read the panel is loading: no state, no note and no Try again from an empty read', () => {
  const view = seen(null, builder, { pending: true });
  assert.deepEqual([view.state, view.button, view.note], ['loading', 'hidden', null]);
});

test('a read that failed with nothing held is an error, never the words of a source that has not synced', () => {
  const view = seen(null, builder, { failed: true });
  assert.deepEqual([view.state, view.button, view.note], ['error', 'hidden', null]);
  // A later read that fails keeps showing the run already held.
  assert.equal(seen(run('partial', { failed: 1 }, { errors: [broken] })).state, 'failures');
});

test('a sync that was asked for and has not answered shows as waiting over the last ended run, and as running once that run is read', () => {
  const ended = seen(run('success', { listed: 2 }), { ...builder, itemsFailed: 0 });
  assert.equal(ended.state, 'idle');
  const asked = (r: ReturnType<typeof run> | null) => panelView({ pending: false, failed: false, asked: true, run: r, source: builder });
  assert.deepEqual([asked(run('success')).state, asked(run('success')).button], ['waiting', 'hidden']);
  assert.equal(asked(null).state, 'waiting');
  assert.equal(asked(run('running', { total: 4, checked: 1 })).state, 'running');
});
