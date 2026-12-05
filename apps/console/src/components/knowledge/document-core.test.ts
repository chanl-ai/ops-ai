import assert from 'node:assert/strict';
import { test } from 'node:test';

import { documentCore } from './document-core.ts';

const base = { status: 'indexed', error: null, errorClass: null, held: undefined, excludedBy: undefined, duplicateOf: null, versionStatus: 'current', supersededBy: undefined } as const;

// The sheet and the full page both draw their notices and their access sentence from this one model, so one document
// reads the same in either.
test('a document that failed to read says why in plain words and offers a retry', () => {
  const core = documentCore({ ...base, status: 'failed', error: 'The file is password protected.', errorClass: 'parse' });
  assert.deepEqual(core.notices.map((n) => [n.kind, n.title, n.retry]), [['failed', 'The file is password protected.', true]]);
  assert.match(core.notices[0].body, /Parse error\. .*sync the source/);
});

test('a document that read fine has no notice and no retry', () => {
  assert.deepEqual(documentCore(base).notices, []);
});

test('a refusal reads as one plain sentence and never carries the error text', () => {
  const said = documentCore.refusal(403, 'Traceback (most recent call last): File "x.py", line 3');
  assert.equal(said, 'You do not have access to this document. Ask a member of the team that owns it, or switch to that team.');
  assert.ok(!said.includes('Traceback'));
  assert.equal(documentCore.refusal(404, 'x'), said);
});
