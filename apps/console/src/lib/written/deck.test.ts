import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import type { Layout, Piece, StoredPiece } from '../types/written.ts';
import { merged, slidesOf, type DeckSlide } from './deck.ts';

// The service's own layouts, so the page and the service cannot come to disagree about a place.
const LAYOUTS = (JSON.parse(readFileSync(new URL('../../../../../packages/ops_document_model/slide-layouts.json', import.meta.url), 'utf8')) as Layout[]).map((l) => ({ ...l, dark: l.dark ?? false }));

const heading = (words: string): Piece => ({ kind: 'heading', level: 1, text: words });
const points = (...items: string[]): Piece => ({ kind: 'list', ordered: false, items });

/** Three stored slides: a, b and c, each with a title and points. */
const stored = (change: (pieces: Record<string, unknown>[]) => void = () => {}) => {
  const pieces = ['a', 'b', 'c'].map((id) => ({ kind: 'slide', id, layout: 'message', notes: `Notes ${id}`, elements: [{ ...heading(`Title ${id}`), id: `${id}1`, slot: 'title' }, { ...points('One', 'Two'), id: `${id}2`, slot: 'points' }] }));
  change(pieces);
  return { pieces: pieces as unknown as StoredPiece[] };
};
const base = () => slidesOf(stored(), LAYOUTS);
const slide = (key: string, title: string): DeckSlide => ({ key, layout: 'message', parts: { title: heading(title) }, notes: '' });
const edit = (slides: DeckSlide[], key: string, change: Partial<DeckSlide>) => slides.map((s) => (s.key === key ? { ...s, ...change } : s));

test('two people in different places keep both changes; in the same place the person chooses', () => {
  const was = base();
  const mine = edit(was, 'a', { parts: { ...was[0].parts, title: heading('Mine') } });
  const theirs = edit(was, 'a', { parts: { ...was[0].parts, points: points('Theirs') }, notes: 'Theirs' });
  const both = merged(was, mine, theirs);
  assert.deepEqual([both.slides[0].parts, both.slides[0].notes, both.clashes], [{ title: heading('Mine'), points: points('Theirs') }, 'Theirs', []]);
  const same = merged(was, mine, edit(was, 'a', { parts: { ...was[0].parts, title: heading('Theirs') } }));
  assert.deepEqual([same.slides[0].parts.title, same.clashes.map((c) => c.key)], [heading('Mine'), ['a']]);
});

test('slides one side added, moved or deleted are joined, and a changed one is not lost to a delete', () => {
  const was = base();
  const [a, b, c] = was;
  const mine = [a, slide('n', 'Mine'), b, c];
  assert.deepEqual(merged(was, mine, [c, a, b]).slides.map((s) => s.key), ['c', 'a', 'n', 'b']);
  assert.deepEqual(merged(was, mine, [a, c]).slides.map((s) => s.key), ['a', 'n', 'c']);
  const typed = edit(was, 'b', { notes: 'Typed' });
  assert.deepEqual(merged(was, typed, [a, c]).slides.map((s) => s.key), ['a', 'b', 'c']);
  // Undo of a delete: back from after it to before it, with what was typed elsewhere since.
  const since = edit([a, c], 'c', { notes: 'Since' });
  const back = merged([a, c], since, was).slides;
  assert.deepEqual(back.map((s) => [s.key, s.notes]), [['a', 'Notes a'], ['b', 'Notes b'], ['c', 'Since']]);
});
