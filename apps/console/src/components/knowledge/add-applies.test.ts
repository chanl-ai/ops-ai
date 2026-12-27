import assert from 'node:assert/strict';
import { test } from 'node:test';

import { appliesLine } from './add-applies.ts';

const source = (type: string, collection: string, strategies: string[]) => ({ source: { type, collection, ingest: { strategies } } });
const base = (strategies: string[], attached: ReturnType<typeof source>[] = []) => ({ sourceDefaults: { strategies }, attached });

test('a base with one files source names that source’s split and collection', () => {
  assert.equal(appliesLine(base(['fixed'], [source('file', 'Pricing', ['structure', 'clean'])]), 'file'), 'Split at headings, in collection Pricing.');
});

test('a base with no source of the kind yet names the split a new source gets, and no collection', () => {
  assert.equal(appliesLine(base(['fixed'], [source('text', 'Pages', ['structure'])]), 'file'), 'Fixed-size splitting.');
});

test('two sources of the kind: the line cannot say which collection, so it names none', () => {
  assert.equal(appliesLine(base(['structure'], [source('file', 'A', ['structure']), source('file', 'B', ['fixed'])]), 'file'), 'Split at headings.');
});

test('a page reads the typed text source, not the files source', () => {
  assert.equal(appliesLine(base(['structure'], [source('file', 'Documents', ['fixed']), source('text', 'Pages', ['structure'])]), 'text'), 'Split at headings, in collection Pages.');
});

test('steps with neither split named say so without inventing one', () => {
  assert.equal(appliesLine(base(['clean']), 'file'), 'Split as the knowledge base’s settings say.');
});
