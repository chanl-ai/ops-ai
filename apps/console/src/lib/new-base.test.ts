import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createBaseWithFiles, madeOnce } from './new-base.ts';

const kb = { id: 'kb_1', name: 'Fees' };
const added = { sourceId: 's1', files: [{ fileId: 'f1', name: 'fees.md' }], run: { status: 'success', counts: { upserted: 1 } } };
const kbs = (over: Partial<{ create: () => Promise<typeof kb>; addDocuments: (id: string, ids: string[]) => Promise<typeof added> }> = {}) => {
  const calls: string[] = [];
  return {
    calls,
    create: async () => (calls.push('create'), over.create ? over.create() : kb),
    addDocuments: async (id: string, ids: string[]) => (calls.push(`add ${id} ${ids.join(',')}`), over.addDocuments ? over.addDocuments(id, ids) : added),
  };
};

test('a base whose files are refused still exists: the answer holds the base and why its files were not added', async () => {
  const api = kbs({ addDocuments: () => Promise.reject(new Error('broken.pdf is not a PDF.')) });
  assert.deepEqual(await createBaseWithFiles(api, {}, ['f1', 'f2']), { kb, addError: 'broken.pdf is not a PDF.' });
  assert.deepEqual(api.calls, ['create', 'add kb_1 f1,f2']);
});

test('a base that cannot be made is an error, and no file is sent', async () => {
  const api = kbs({ create: () => Promise.reject(new Error('A knowledge base with this name already exists.')) });
  await assert.rejects(createBaseWithFiles(api, {}, ['f1']), /already exists/);
  assert.deepEqual(api.calls, ['create']);
});

test('files that go in are returned with their run; no files, no add call', async () => {
  assert.deepEqual(await createBaseWithFiles(kbs(), {}, ['f1']), { kb, added });
  const none = kbs();
  assert.deepEqual(await createBaseWithFiles(none, {}, []), { kb });
  assert.deepEqual(none.calls, ['create']);
});

test('what was made once is kept for the retry of the step after it; a failed make keeps nothing', async () => {
  const kept: { current: string | null } = { current: null };
  let made = 0;
  await assert.rejects(madeOnce(kept, () => Promise.reject(new Error('down'))), /down/);
  assert.equal(kept.current, null);
  assert.equal(await madeOnce(kept, async () => `source ${++made}`), 'source 1');
  assert.equal(await madeOnce(kept, async () => `source ${++made}`), 'source 1');
  assert.equal(made, 1);
});
