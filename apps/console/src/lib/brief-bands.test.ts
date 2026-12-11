// The brief's list headings (Hand off when, Never) are string lists in the stored brief and bullet lines in the text
// editor; every band reports the mentions its text names, and the page needs the union.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { addSectionState, listToText, mergeMissing, textToList } from './brief-bands.ts';

test('a list reads back as the same items, mentions and punctuation untouched', () => {
  const items = ['Promise a refund before the review', 'Use @tool:close_account without @skill:verify_identity, ever.', 'Say - or * first: not a bullet'];
  assert.deepEqual(textToList(listToText(items)), items);
});

test('no items is no text and no text is no items', () => {
  assert.equal(listToText([]), '');
  assert.deepEqual(textToList(''), []);
  assert.deepEqual(textToList('\n  \n'), []);
});

test('typed bullets, numbers and plain lines each become one item, blanks and indents dropped', () => {
  assert.deepEqual(textToList('- one\n* two\n+ three\n1. four\n\n  - five\nsix'), ['one', 'two', 'three', 'four', 'five', 'six']);
});

test('the missing mentions of every band are merged, each once, and a band that reports none removes only its own', () => {
  const a = { kind: 'tool', id: 'x' } as const;
  const b = { kind: 'skill', id: 'y' } as const;
  const reports = { 'brief.purpose': [a], 'brief.never': [a, b] };
  assert.deepEqual(mergeMissing(reports), [a, b]);
  assert.deepEqual(mergeMissing({ ...reports, 'brief.never': [] }), [a]);
});

test('a list query that is switched off for the person does not read as loading', () => {
  // A query held back by a missing permission is pending forever but is not loading; reading it as loading keeps Add section on its spinner.
  const heldBack = { isLoading: false, isPending: true, isError: false, refetch: () => Promise.resolve() };
  assert.equal(addSectionState(heldBack).loading, false);
});
