import assert from 'node:assert/strict';
import { test } from 'node:test';

import { documentHref } from './document-href.ts';

// The passage number is the piece's number on the document's pieces tab, counted from 1.
test('a link to a found passage names its page and its passage, and a link without one is unchanged', () => {
  const [path, query] = documentHref('doc_1', 2, 4).split('?');
  assert.equal(path, '/data/knowledge/documents/doc_1');
  assert.deepEqual(Object.fromEntries(new URLSearchParams(query)), { page: '2', piece: '4' });

  assert.equal(documentHref('doc_1'), '/data/knowledge/documents/doc_1');
  assert.equal(documentHref('doc_1', 2), '/data/knowledge/documents/doc_1?page=2');
});
