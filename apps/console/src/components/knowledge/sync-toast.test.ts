import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createBaseWithFiles } from '../../lib/new-base.ts';
import { addMessage, baseCreated } from './sync-toast.ts';

const run = (status: string, counts: Record<string, number>) => ({ status, counts });

test('files: counts in a fixed order, and a file that was sent but not added is named', () => {
  const said = addMessage({ what: 'files', into: 'Fees', added: 3, notAdded: ['broken.pdf'], run: run('running', { upserted: 2, reading: 1 }) });
  assert.deepEqual(said, { tone: 'warning', title: 'Added 3 files to Fees', description: '2 ready, 1 being read. Not added: broken.pdf.' });
});

test('files: a file the sync could not read is counted as failed, after skipped, and named', () => {
  const failed = { ...run('partial', { upserted: 1, skipped: 1, failed: 1 }), errors: [{ itemTitle: 'broken.pdf' }] };
  assert.deepEqual(addMessage({ what: 'files', into: 'Fees', added: 3, notAdded: [], run: failed }), { tone: 'warning', title: 'Added 3 files to Fees', description: '1 ready, 1 skipped, 1 failed: broken.pdf. The Documents tab says why.' });
  const unnamed = run('partial', { upserted: 2, failed: 1 });
  assert.equal(addMessage({ what: 'files', into: 'Fees', added: 3, notAdded: [], run: unnamed }).description, '2 ready, 1 failed. The Documents tab says which.');
});


test('files: the files already in the source are not counted against what was added', () => {
  assert.equal(addMessage({ what: 'files', into: 'Fees', added: 1, notAdded: [], run: run('success', { upserted: 1, unchanged: 1 }) }).description, '1 ready.');
  assert.equal(addMessage({ what: 'files', into: 'Fees', added: 2, notAdded: [], run: run('success', { upserted: 1, unchanged: 4 }) }).description, '1 ready, 1 skipped. The Documents tab says why.');
});

test('files: a queued run says every file is being read, never that any is ready', () => {
  assert.deepEqual(addMessage({ what: 'files', into: 'Fees', added: 2, notAdded: [], run: run('queued', {}) }), { tone: 'success', title: 'Added 2 files to Fees', description: '2 being read.' });
});

test('files: none added is an error that names them', () => {
  assert.deepEqual(addMessage({ what: 'files', into: 'Fees', added: 0, notAdded: ['broken.pdf'], run: run('failed', {}) }), { tone: 'error', title: 'No file was added to Fees', description: 'Not added: broken.pdf.' });
});

test('a page: ready, replaced, being read and unchanged each have their own words', () => {
  assert.deepEqual(addMessage({ what: 'page', title: 'Wire fees', outcome: 'created', status: 'indexed' }), { tone: 'success', title: 'Added Wire fees', description: 'Ready: agents can cite it now.' });
  assert.deepEqual(addMessage({ what: 'page', title: 'Wire fees', outcome: 'updated', status: 'indexed' }), { tone: 'success', title: 'Wire fees replaced', description: 'Ready: agents can cite it now.' });
  assert.deepEqual(addMessage({ what: 'page', title: 'Wire fees', outcome: 'queued' }), { tone: 'success', title: 'Added Wire fees', description: 'Being read: it is searchable when the rebuild of this knowledge base ends.' });
  assert.deepEqual(addMessage({ what: 'page', title: 'Wire fees', outcome: 'unchanged', status: 'indexed' }), { tone: 'info', title: 'Wire fees is unchanged', description: 'The text is the same as the saved page.' });
  assert.deepEqual(addMessage({ what: 'page', title: 'Wire fees', outcome: 'created', status: 'failed', error: 'No text.' }), { tone: 'error', title: 'Wire fees was saved but not indexed', description: 'No text.' });
});

test('a push source waits for items and is never said to sync', () => {
  const said = addMessage({ what: 'source', name: 'Rates feed', pushed: true, syncing: false, approval: { state: 'none' } });
  assert.deepEqual(said, { tone: 'success', title: 'Rates feed created', description: 'Waiting for items: it has no sync of its own.' });
  assert.doesNotMatch(`${said.title} ${said.description}`, /sync (started|is under way)/);
});

test('a site: the first sync is under way, and steps that wait for approval are said to wait', () => {
  assert.deepEqual(addMessage({ what: 'source', name: 'Help site', pushed: false, syncing: true, approval: { state: 'none' } }), { tone: 'success', title: 'Help site created', description: 'The first sync is under way.' });
  assert.deepEqual(addMessage({ what: 'source', name: 'Help site', pushed: false, syncing: true, approval: { state: 'waiting', reason: 'Over the monthly limit.' } }), {
    tone: 'warning',
    title: 'Help site created',
    description: 'The first sync is under way. Its AI steps are waiting for approval: Over the monthly limit.',
  });
  assert.deepEqual(addMessage({ what: 'source', name: 'Help site', pushed: false, syncing: true, approval: { state: 'approved' } }), { tone: 'success', title: 'Help site created', description: 'The first sync is under way, with its AI steps approved.' });
  assert.deepEqual(addMessage({ what: 'source', name: 'Help site', pushed: false, syncing: false, approval: { state: 'none' } }), { tone: 'info', title: 'Help site created', description: 'No sync has started: press Sync now on the source.' });
});

test('a new base: created is said first, then what became of its files; files that were not added do not undo it', () => {
  const read = { ...run('partial', { upserted: 1, failed: 1 }), errors: [{ itemTitle: 'broken.pdf' }] };
  assert.deepEqual(addMessage({ what: 'base', name: 'Fees', files: { added: 2, notAdded: [], run: read } }), { tone: 'warning', title: 'Created Fees', description: '1 ready, 1 failed: broken.pdf.' });
  assert.deepEqual(addMessage({ what: 'base', name: 'Fees', addError: 'broken.pdf is not a PDF.' }), { tone: 'warning', title: 'Created Fees', description: 'Its files were not added: broken.pdf is not a PDF. Add them again on the Documents tab.' });
  assert.deepEqual(addMessage({ what: 'base', name: 'Fees' }), { tone: 'success', title: 'Created Fees', description: 'Add documents or a source; the first index build starts then.' });
});

test('files added to a source whose sync could not start wait for the next one; no sync is said to run', () => {
  const said = addMessage({ what: 'files', into: 'Branch files', added: 2, notAdded: [], run: null });
  assert.deepEqual(said, { tone: 'info', title: 'Added 2 files to Branch files', description: '2 waiting for the next sync.' });
});

test('a base made with 51 files, one more than one request adds: it is made, the refusal is said and Documents opens', async () => {
  const kbs = {
    create: async () => ({ id: 'kb1', name: 'Fees' }),
    addDocuments: async (_id: string, ids: string[]) => {
      if (ids.length > 50) throw new Error('At most 50 files can be added at once.');
      return { files: ids, run: run('succeeded', { upserted: ids.length }) };
    },
  };
  const said = baseCreated(await createBaseWithFiles(kbs, {}, Array.from({ length: 51 }, (_, n) => `file_${n}`)));
  assert.equal(said.tab, 'documents');
  assert.deepEqual(addMessage(said.added), { tone: 'warning', title: 'Created Fees', description: 'Its files were not added: At most 50 files can be added at once. Add them again on the Documents tab.' });
});

test('a base made with files that were read opens Documents and counts the ones that failed, for Try again', async () => {
  const read = { ...run('partial', { upserted: 1, failed: 1 }), errors: [{ itemTitle: 'broken.pdf' }] };
  const said = baseCreated({ kb: { name: 'Fees' }, added: { files: ['a', 'b'], run: read } });
  assert.deepEqual([said.tab, said.failed], ['documents', 1]);
  assert.equal(baseCreated({ kb: { name: 'Fees' } }).tab, 'sources');
});
