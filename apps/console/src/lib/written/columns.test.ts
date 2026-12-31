import assert from 'node:assert/strict';
import { test } from 'node:test';

import { getSchema, resolveExtensions } from '@tiptap/core';
import { EditorState, TextSelection, type Transaction } from '@tiptap/pm/state';

import type { EditReply, EditRequest, StoredPiece, WrittenItem } from '../types/written.ts';
import { emptyColumns } from './commands.ts';
import { goesWithTheirs, incoming, shown } from './merge.ts';
import { changes, heldOf, type Held, type Placed } from './ops.ts';
import { blocksOf, contentOf, sameOf } from './pieces.ts';
import { DocumentSaver } from './saver.ts';
import { documentExtensions } from './schema.ts';

const schema = getSchema(documentExtensions());
/** The editor's own rule for block keys, which runs after every change. */
const blockKeys = resolveExtensions(documentExtensions())
  .filter((e) => e.name === 'blockKeys')
  .flatMap((e) => (e.config.addProseMirrorPlugins as unknown as (this: { options: unknown }) => EditorState['plugins']).call({ options: e.options }));
const text = (id: string, words: string, within?: [string, number]) => ({ id, kind: 'text', text: words, ...(within ? { parent: within[0], column: within[1] } : {}) }) as StoredPiece;
/** A part before, three columns with the middle one empty, and a part after. */
const PARTS: StoredPiece[] = [text('a', 'Before'), { id: 'c', kind: 'columns', attrs: { widths: [34, 33, 33] } } as StoredPiece, text('l', 'Left', ['c', 0]), text('r', 'Right', ['c', 2]), text('z', 'After')];

const opened = (pieces: StoredPiece[]) => EditorState.create({ doc: schema.nodeFromJSON(contentOf(pieces)) });
const stored = (pieces: StoredPiece[]): Held[] => pieces.map((p) => heldOf(p, (piece) => sameOf(schema, piece)));
const placed = (state: EditorState, held: Held[]): Placed[] => blocksOf(state.doc).map((b) => ({ ...b, id: held.some((h) => h.id === b.key) ? b.key : null }));
const typed = (state: EditorState, after: string, words: string) => {
  let at = 0;
  state.doc.descendants((node, pos) => void (node.isText && node.text === after && (at = pos + node.nodeSize)));
  return state.apply(state.tr.insertText(words, at));
};
const send = (state: EditorState, held: Held[]) => changes(held, placed(state, held), new Set());

/** The state with the cursor at the end of the words given. */
const at = (state: EditorState, words: string) => {
  let pos = 0;
  state.doc.descendants((node, from) => void (node.isText && node.text === words && (pos = from + node.nodeSize)));
  return state.apply(state.tr.setSelection(TextSelection.create(state.doc, pos)));
};

test('a save gives a second block of one key its own, so no words are written over others', async () => {
  // No plugin that would give the key out first: this is the saver's own check.
  let state = EditorState.create({ doc: schema.nodeFromJSON(contentOf(PARTS)) });
  const sent: EditRequest[] = [];
  const page = {
    get state() {
      return state;
    },
    dispatch(tr: Transaction) {
      state = state.apply(tr);
      if (tr.docChanged) saver.edited();
    },
  };
  const service = async (request: EditRequest) => {
    sent.push(request);
    return { revision: 2, version: 1, changed: ['n1'], pieces: [], others: [] } as unknown as EditReply;
  };
  const item = { pieces: PARTS, revision: 1, version: 1, mayEdit: true } as unknown as WrittenItem;
  const saver: DocumentSaver = new DocumentSaver({ item, sittingId: 's', page, send: service, read: async () => assert.fail('no read'), pauseMs: 60_000, longestMs: 60_000 });
  page.dispatch(state.tr.split(at(state, 'Right').selection.from - 3));
  // A pasted paragraph comes with no key at all, and a block without one is named by no merge.
  page.dispatch(state.tr.insert(at(state, 'Left').selection.from + 1, schema.nodes.paragraph.create(null, schema.text('pasted'))));
  const keys = blocksOf(state.doc).map((b) => b.key);
  await saver.flush();
  saver.close();
  assert.ok(keys.every((key) => key) && new Set(keys).size === keys.length, keys.join(' '));
  assert.deepEqual(sent[0]!.ops.map((o) => [o.op, 'id' in o ? o.id : '']).filter(([op]) => op === 'replace'), [['replace', 'r']]);
  assert.equal(sent[0]!.ops.filter((o) => o.op === 'insert').length, 2);
});

test('empty columns from Add, saved, then typed in and saved again, keep every word where it was typed', async () => {
  const before = [text('a', 'Before')];
  let state = EditorState.create({ doc: schema.nodeFromJSON(contentOf(before)), plugins: blockKeys });
  const sent: EditRequest[] = [];
  const page = {
    get state() {
      return state;
    },
    dispatch(tr: Transaction) {
      state = state.apply(tr);
      if (tr.docChanged) saver.edited();
    },
  };
  // The service names what it stored in the order it was asked for.
  const ids = [['p'], ['q', 's'], []];
  const service = async (request: EditRequest) => {
    sent.push(request);
    return { revision: sent.length + 1, version: 1, changed: ids[sent.length - 1], pieces: [], others: [] } as unknown as EditReply;
  };
  const item = { pieces: before, revision: 1, version: 1, mayEdit: true } as unknown as WrittenItem;
  const saver: DocumentSaver = new DocumentSaver({ item, sittingId: 's', page, send: service, read: async () => assert.fail('no read'), pauseMs: 60_000, longestMs: 60_000 });
  page.dispatch(state.tr.insert(state.doc.content.size, schema.nodeFromJSON(emptyColumns(2))));
  await saver.flush();
  const inColumn = (column: number) => {
    const found: number[] = [];
    state.doc.descendants((node, pos) => void (node.type.name === 'column' && found.push(pos + 2)));
    return found[column]!;
  };
  page.dispatch(state.tr.insertText('one', inColumn(0)));
  page.dispatch(state.tr.insertText('two', inColumn(1)));
  await saver.flush();
  page.dispatch(state.tr.insertText(' more', inColumn(1) + 3));
  await saver.flush();
  saver.close();
  assert.deepEqual(
    sent.map((request) => request.ops.map((o) => [o.op, 'id' in o ? o.id : '', 'piece' in o ? ((o.piece as { text?: string }).text ?? '') : ''])),
    [[['insert', '', '']], [['insert', '', 'one'], ['insert', '', 'two']], [['replace', 's', 'two more']]],
  );
});

/** The state once what the service now has is brought in, and the words each part of the columns shows. */
const takenIn = (state: EditorState, base: StoredPiece[], next: StoredPiece[]) => {
  const change = incoming(stored(base), stored(next), placed(state, stored(base)), new Map());
  const after = state.apply(shown(state, change));
  const inColumns: string[] = [];
  after.doc.forEach((node) => void (node.type.name === 'columns' && node.forEach((column) => column.forEach((part) => void (part.textContent && inColumns.push(part.textContent))))));
  return { change, after, inColumns };
};

test('columns deleted here come back whole when a part in them was changed, added or moved elsewhere', () => {
  const state = opened(PARTS);
  let from = 0;
  let to = 0;
  state.doc.forEach((node, pos) => void (node.type.name === 'columns' && ([from, to] = [pos, pos + node.nodeSize])));
  const deleted = state.apply(state.tr.delete(from, to));
  const [a, c, l, r, z] = PARTS as [StoredPiece, StoredPiece, StoredPiece, StoredPiece, StoredPiece];
  const elsewhere: [string, StoredPiece[], string[]][] = [
    ['changed', [a, c, l, text('r', 'Right theirs', ['c', 2]), z], ['Left', 'Right theirs']],
    ['added', [a, c, l, text('m', 'Middle now', ['c', 1]), r, z], ['Left', 'Middle now', 'Right']],
    ['moved', [a, c, l, text('r', 'Right', ['c', 1]), z], ['Left', 'Right']],
    ['widths', [a, { id: 'c', kind: 'columns', attrs: { widths: [40, 30, 30] } } as StoredPiece, l, r, z], ['Left', 'Right']],
    ['moved in', [c, text('a', 'Before', ['c', 1]), l, r, z], ['Left', 'Before', 'Right']],
  ];
  for (const [how, next, words] of elsewhere) {
    // A part moved in from outside is still on this page.
    const { after, inColumns } = takenIn(deleted, PARTS, next);
    assert.deepEqual(inColumns, words, how);
    assert.deepEqual(send(after, stored(next)).ops, [], `${how}: the next save takes nothing away`);
  }
});

const row = (widths: number[]) => ({ id: 'c', kind: 'columns', attrs: { widths } }) as StoredPiece;

test('a column removed elsewhere stays while words typed here are in it, and the person is asked', () => {
  const base = [row([34, 33, 33]), text('l', 'Left', ['c', 0]), text('m', 'Middle', ['c', 1])];
  let state = opened(base);
  let third = 0;
  state.doc.descendants((node, pos) => void (node.type.name === 'column' && !node.textContent && (third = pos + 2)));
  state = state.apply(state.tr.insertText('typed here', third));
  const next = [row([50, 50]), base[1]!, base[2]!];
  const { change, after, inColumns } = takenIn(state, base, next);
  assert.deepEqual(inColumns, ['Left', 'Middle', 'typed here']);
  assert.deepEqual([...change.conflicts.keys()], ['c']);
  assert.equal(goesWithTheirs(after.doc, change.conflicts.get('c')!), 'Use theirs removes the third column and the words in it.');
  // Until the person chooses, nothing is sent to a column the service does not have.
  const held = stored(next);
  assert.deepEqual(changes(held, placed(after, held), new Set(['c'])).ops, []);
  // Kept: the column is made again first, and the words go into it.
  assert.deepEqual(changes(held, placed(after, held), new Set()).ops.map((o) => o.op), ['replace', 'insert']);
});

test('columns deleted elsewhere stay whole while words typed here are in them, and keeping mine stores every part', () => {
  const base = [row([50, 50]), text('l', 'Left', ['c', 0]), text('m', 'Untouched', ['c', 0]), text('r', 'Right', ['c', 1])];
  const next = [text('z', 'After')];
  const { change, after, inColumns } = takenIn(typed(opened(base), 'Left', ' mine'), base, next);
  assert.deepEqual(inColumns, ['Left mine', 'Untouched', 'Right']);
  assert.equal(goesWithTheirs(after.doc, change.conflicts.get('c')!), 'Use theirs removes these columns and the words in them.');
  const held = stored(next);
  const ops = changes(held, placed(after, held), new Set()).ops;
  for (const words of ['Left mine', 'Untouched', 'Right']) assert.match(JSON.stringify(ops), new RegExp(`"${words}"`));
});

test('a column removed here comes back for words someone else wrote in it', () => {
  const base = [row([34, 33, 33]), text('l', 'Left', ['c', 0]), text('m', 'Middle', ['c', 1])];
  // The empty third column taken away here.
  const state = opened([row([50, 50]), base[1]!, base[2]!]);
  const next = [...base, text('t', 'Written there', ['c', 2])];
  const { after, inColumns } = takenIn(state, base, next);
  assert.deepEqual(inColumns, ['Left', 'Middle', 'Written there']);
  assert.deepEqual(send(after, stored(next)).ops, []);
});
