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

test('a document that is gone, not yours or failed to load says one plain sentence each, never the server text', () => {
  const gone = documentCore.refusal(404);
  const denied = documentCore.refusal(403);
  const failed = documentCore.refusal(500);
  assert.equal(new Set([gone, denied, failed]).size, 3);
  assert.match(gone, /not found.*deleted/);
  assert.match(denied, /do not have access.*switch to that team/);
  assert.match(failed, /Try again/);
  for (const said of [gone, denied, failed]) assert.doesNotMatch(said, /\bitem\b|Traceback/i);
  assert.match(documentCore.refusal(404, 'knowledge base'), /This knowledge base was not found/);
});

test('only a PDF or a picture is drawn as pages', () => {
  assert.equal(documentCore.drawn('application/pdf'), true);
  assert.equal(documentCore.drawn('image/png'), true);
  assert.equal(documentCore.drawn('application/vnd.openxmlformats-officedocument.wordprocessingml.document'), false);
});

// A Word file, deck or sheet without drawn pages says a page preview is not available, in one wording.
test('a file that is not drawn says a page preview is not available, by kind', () => {
  const word = documentCore.undrawn('application/vnd.openxmlformats-officedocument.wordprocessingml.document');
  assert.match(word, /page preview is not available for this Word file/);
  assert.match(documentCore.undrawn('application/vnd.openxmlformats-officedocument.presentationml.presentation'), /page preview is not available for this deck/);
  assert.match(documentCore.undrawn('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'), /page preview is not available for spreadsheets yet/);
  assert.match(documentCore.undrawn('text/markdown'), /page preview is not available/);
});

test('a claim opens the paragraph holding its words, and waits for its page rather than pick one from the page before', () => {
  const page2 = [{ id: 'p2.m0', text: 'Replay after an  outage is tested\nevery quarter.' }];
  assert.deepEqual(documentCore.claimTarget(page2, 'replay after an outage is tested every quarter', true), { state: 'wait' });
  assert.deepEqual(documentCore.claimTarget(page2, 'replay after an outage is tested every quarter', false), { state: 'found', id: 'p2.m0' });
  assert.deepEqual(documentCore.claimTarget(page2, 'words the page does not hold', false), { state: 'none' });
});

test('a superseded version says which version replaced it and that only dated questions find it', () => {
  const core = documentCore({ ...base, versionStatus: 'superseded', supersededBy: 'v3' });
  assert.deepEqual(core.notices.map((n) => [n.kind, n.title, n.retry]), [['superseded', 'Superseded by v3', false]]);
  assert.match(core.notices[0].body, /as of a date/);
});
