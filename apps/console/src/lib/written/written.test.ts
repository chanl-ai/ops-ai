import assert from 'node:assert/strict';
import { after, test } from 'node:test';

import { getSchema, resolveExtensions } from '@tiptap/core';
import { history, undo } from '@tiptap/pm/history';
import { DOMParser, Fragment, Slice } from '@tiptap/pm/model';
import { EditorState, TextSelection, type Transaction } from '@tiptap/pm/state';
import { addColumnAfter } from '@tiptap/pm/tables';

import type { EditReply, EditRequest, PageZones, Piece, StoredPiece, WrittenItem, Zone } from '../types/written.ts';
import { QueryClient } from '@tanstack/react-query';

import { lineLimits, pasteWithin } from './block-words.ts';
import { onApply } from './filled-box.ts';
import { incomingPlugin } from './incoming.ts';
import { flatLists } from './lists.ts';
import { keepSaid } from './keep-said.ts';
import { emptyZone } from './zones.ts';
import { blocksOf, contentOf } from './pieces.ts';
import { goBack } from './restore.ts';
import { DocumentSaver, headerRefused, type SaverState } from './saver.ts';
import { documentExtensions } from './schema.ts';

const extensions = resolveExtensions(documentExtensions());
const schema = getSchema(documentExtensions());
/** The editor's own rules for block keys and header rows, which run after every change. */
const plugins = extensions
  .filter((e) => e.name === 'blockKeys' || e.name === 'headerRow')
  .flatMap((e) => (e.config.addProseMirrorPlugins as unknown as (this: { options: unknown }) => EditorState['plugins']).call({ options: e.options }))
  .concat(incomingPlugin());

const words = (id: string, text: string): StoredPiece => ({ id, kind: 'text', text });

/** Closed at the end, so no save waits on its pause after the tests are done. */
const opened: DocumentSaver[] = [];
after(() => opened.forEach((s) => s.close()));

/** The files service as the contract describes it: the only fake. */
class Service {
  revision = 1;
  requests: EditRequest[] = [];
  inFlight = 0;
  mostInFlight = 0;
  next: (() => Promise<void> | void) | null = null;
  private made = 0;
  private answers = new Map<string, EditReply>();
  private touched = new Map<string, number>();
  title = 'Plan';
  private titled = 0;
  /** The next save is refused, as when another one got there first. */
  refusing = false;
  /** Times the whole document was asked for. */
  reads = 0;
  pieces: StoredPiece[];
  mayEdit: boolean;
  constructor(pieces: StoredPiece[], mayEdit = true) {
    this.pieces = pieces;
    this.mayEdit = mayEdit;
  }
  page: PageZones = { header: emptyZone(), footer: emptyZone(), firstHeader: emptyZone(), firstFooter: emptyZone(), differentFirstPage: false };
  /** The revision each zone was last written at. */
  private zoned = new Map<string, number>();
  item = (): WrittenItem => structuredClone({ id: 'doc-1', kind: 'document', title: this.title, revision: this.revision, pieces: this.pieces, mayEdit: this.mayEdit, page: this.page as WrittenItem['page'] });
  read = async () => {
    this.reads++;
    return this.item();
  };
  rename(title: string) {
    this.title = title;
    this.titled = ++this.revision;
  }
  /** What a save's answer and a refusal say moved: the parts others wrote since `since`, ours, and every id in order. */
  private moved(since: number, list: StoredPiece[], own: string[] = []) {
    const others = [...this.touched].filter(([id, at]) => at > since && !own.includes(id)).map(([id]) => id);
    const pieces: object[] = list.filter((p) => own.includes(p.id) || others.includes(p.id));
    if (this.titled > since) {
      others.push('title');
      pieces.push({ id: 'title', kind: 'title', title: this.title });
    }
    const zonedBy = [...this.zoned.values()].some((at) => at > since);
    if (zonedBy) {
      if (!own.includes('page')) others.push('page');
      pieces.push({ id: 'page', kind: 'page', page: this.page });
    }
    return { others, ids: list.map((p) => p.id), pieces: structuredClone(pieces) as StoredPiece[] };
  }
  send = async (request: EditRequest): Promise<EditReply> => {
    this.requests.push(structuredClone(request));
    this.mostInFlight = Math.max(this.mostInFlight, ++this.inFlight);
    try {
      const hook = this.next;
      this.next = null;
      await new Promise((r) => setTimeout(r, 2));
      const reply = this.apply(request);
      await hook?.();
      return reply;
    } finally {
      this.inFlight--;
    }
  };
  /** The same request again is the same save. */
  apply(request: EditRequest): EditReply {
    const said = JSON.stringify(request);
    if (this.answers.has(said)) return this.answers.get(said)!;
    const list = structuredClone(this.pieces);
    const changed: string[] = [];
    const stale = () => Object.assign(new Error('That piece was changed.'), { status: 409, code: 'stale_piece', details: { revision: this.revision, ...this.moved(request.baseRevision, this.pieces) } });
    if (this.refusing) {
      this.refusing = false;
      throw stale();
    }
    const place = (piece: StoredPiece, after: string) => {
      const at = after === 'start' ? 0 : list.findIndex((p) => p.id === after) + 1;
      if (at === 0 && after !== 'start') throw stale();
      list.splice(at, 0, piece);
    };
    for (const op of request.ops) {
      if (op.op === 'setPage') {
        // One zone written by two is refused; different zones merge.
        if (Object.keys(op.page).some((name) => (this.zoned.get(name) ?? 0) > request.baseRevision)) throw stale();
        this.page = { ...this.page, ...structuredClone(op.page) };
        Object.keys(op.page).forEach((name) => this.zoned.set(name, this.revision + 1));
        changed.push('page');
        continue;
      }
      if (op.op === 'insert') {
        const id = `new-${++this.made}`;
        place({ ...op.piece, id }, op.after);
        changed.push(id);
        continue;
      }
      // The saver never writes a fact's value, nor the theme.
      if (op.op === 'setField' || op.op === 'setTheme') throw stale();
      const at = list.findIndex((p) => p.id === op.id);
      if (at < 0 || (op.op !== 'move' && (this.touched.get(op.id) ?? 0) > request.baseRevision)) throw stale();
      const [old] = list.splice(at, 1);
      if (op.op === 'replace') list.splice(at, 0, { ...op.piece, id: op.id });
      if (op.op === 'move') place(old, op.after);
      changed.push(op.id);
    }
    this.pieces = list;
    this.revision++;
    changed.forEach((id) => this.touched.set(id, this.revision));
    const reply = { revision: this.revision, updatedAt: `saved-at-${this.revision}`, changed, ...this.moved(request.baseRevision, list, changed) };
    this.answers.set(said, reply);
    return structuredClone(reply);
  }
}

function open(service: Service, pauseMs = 60_000) {
  const item = service.item();
  let state = EditorState.create({ doc: schema.nodeFromJSON(contentOf(item.pieces)), plugins });
  const seen: SaverState[] = [];
  const said: object[] = [];
  const page = {
    get state() {
      return state;
    },
    dispatch(tr: Transaction) {
      state = state.apply(tr);
      if (tr.docChanged) saver.edited();
    },
  };
  const saver: DocumentSaver = new DocumentSaver({ item, sittingId: 'sitting-1', page, send: service.send, read: service.read, onState: (now) => seen.push(now), onSaid: (now) => said.push(now), pauseMs, longestMs: 60_000 });
  opened.push(saver);
  const start = (block: number) => {
    let at = 0;
    for (let i = 0; i < block; i++) at += state.doc.child(i).nodeSize;
    return at;
  };
  return {
    item,
    saver,
    seen,
    said,
    page,
    start,
    texts: () => blocksOf(state.doc).map((b) => (b.piece as { text: string }).text),
    /** Types at the end of a block, with the cursor there. */
    type(block: number, text: string) {
      const end = start(block) + state.doc.child(block).nodeSize - 1;
      const tr = state.tr.insertText(text, end);
      page.dispatch(tr.setSelection(TextSelection.create(tr.doc, end + text.length)));
    },
    /** Presses Enter at the end of a block, and types. */
    lineAfter(block: number, text: string) {
      const end = start(block) + state.doc.child(block).nodeSize - 1;
      page.dispatch(state.tr.split(end));
      this.type(block + 1, text);
    },
  };
}
const theTexts = (service: Service) => service.pieces.map((p) => (p as { text: string }).text);

test('an edit sends an operation for the piece it changed and for no other', async () => {
  const service = new Service([words('a', 'One'), words('b', 'Two'), words('c', 'Three')]);
  const doc = open(service);
  doc.type(1, ' more');
  assert.equal(await doc.saver.flush(), true);
  assert.deepEqual(service.requests[0], { baseRevision: 1, ops: [{ op: 'replace', id: 'b', piece: { kind: 'text', text: 'Two more' } }], sittingId: 'sitting-1' });

  // New lines come back under the ids the service gave them, so the next edit of one is an edit and no second insert.
  doc.lineAfter(0, 'First');
  doc.lineAfter(1, 'Second');
  await doc.saver.flush();
  assert.deepEqual(theTexts(service), ['One', 'First', 'Second', 'Two more', 'Three']);
  doc.type(2, '!');
  // The last block goes to the top.
  const { state } = doc.page;
  const last = state.doc.child(4);
  doc.page.dispatch(state.tr.delete(doc.start(4), doc.start(4) + last.nodeSize).insert(0, last));
  await doc.saver.flush();
  const second = service.pieces.find((p) => (p as { text: string }).text === 'Second!')!;
  assert.deepEqual(service.requests[2].ops, [
    { op: 'move', id: 'c', after: 'start' },
    { op: 'replace', id: second.id, piece: { kind: 'text', text: 'Second!' } },
  ]);
  assert.deepEqual(theTexts(service), ['Three', 'One', 'First', 'Second!', 'Two more']);
  assert.equal(service.requests.length, 3);
});

test('words typed in a document deleted meanwhile stay, and are stored once it is brought back', async () => {
  const service = new Service([words('a', 'One')]);
  const stored = service.send;
  let gone = true;
  service.send = async (request) => {
    if (gone) throw Object.assign(new Error('Deleted'), { status: 404, code: 'item_deleted' });
    return stored(request);
  };
  const doc = open(service);
  doc.type(0, ' more');
  assert.equal(await doc.saver.flush(), false);
  assert.deepEqual(doc.texts(), ['One more']);
  gone = false;
  assert.equal(await doc.saver.flush(), true);
  assert.deepEqual(theTexts(service), ['One more']);
});

test('an edit made during a save waits for it, and both are stored', async () => {
  const service = new Service([words('a', 'One')]);
  const doc = open(service);
  doc.type(0, ' two');
  const first = doc.saver.flush();
  doc.type(0, ' three');
  const second = doc.saver.flush();
  assert.deepEqual(await Promise.all([first, second]), [true, true]);
  assert.equal(service.mostInFlight, 1);
  assert.deepEqual(theTexts(service), ['One two three']);
});

test('a change made elsewhere appears and leaves the unsaved text and the cursor alone', async () => {
  const service = new Service([words('a', 'One'), words('b', 'Two'), words('c', 'Three')]);
  const doc = open(service);
  doc.type(1, ' unsaved');
  const cursor = doc.page.state.selection.$from.parentOffset;
  service.apply({ baseRevision: 1, sittingId: 'other', ops: [{ op: 'replace', id: 'a', piece: { kind: 'text', text: 'One, longer now' } }, { op: 'move', id: 'c', after: 'start' }, { op: 'insert', after: 'a', piece: { kind: 'text', text: 'Added' } }] });
  doc.saver.receive(service.item());
  assert.deepEqual(doc.texts(), ['Three', 'One, longer now', 'Added', 'Two unsaved']);
  assert.equal(doc.page.state.selection.$from.parent.textContent, 'Two unsaved');
  assert.equal(doc.page.state.selection.$from.parentOffset, cursor);
  await doc.saver.flush();
  assert.deepEqual(service.requests[0].ops.map((o) => o.op), ['replace']);

  // Saved elsewhere just before this save: what the reply does not show is read before anything else is sent.
  doc.type(3, '!');
  service.apply({ baseRevision: 9, sittingId: 'other', ops: [{ op: 'replace', id: 'c', piece: { kind: 'text', text: 'Changed again' } }] });
  await doc.saver.flush();
  assert.deepEqual(doc.texts(), ['Changed again', 'One, longer now', 'Added', 'Two unsaved!']);
  assert.deepEqual(theTexts(service), doc.texts());
});

test('typing while a reply writes to the same part and to another keeps the words and the cursor', async () => {
  const service = new Service([words('a', 'One'), words('b', 'Two'), words('c', 'Three')]);
  const doc = open(service);
  doc.type(1, ' mine');
  const cursor = () => [doc.page.state.selection.$from.parent.textContent, doc.page.state.selection.$from.parentOffset];
  const at = cursor();
  const reply = (id: string, text: string) => ({ op: 'replace' as const, id, piece: { kind: 'text' as const, text } });
  service.apply({ baseRevision: 1, sittingId: 'reply', ops: [reply('b', 'Two, rewritten'), reply('c', 'Three, rewritten')] });
  doc.saver.receive(service.item());
  assert.deepEqual(doc.texts(), ['One', 'Two mine', 'Three, rewritten']);
  assert.deepEqual(cursor(), at);
  // Typing carries on where it was, and the reply's words for that part wait for the person.
  doc.type(1, ' still');
  assert.equal(await doc.saver.flush(), false);
  assert.deepEqual(doc.texts(), ['One', 'Two mine still', 'Three, rewritten']);
  assert.deepEqual(theTexts(service), ['One', 'Two, rewritten', 'Three, rewritten']);
  assert.deepEqual(doc.saver.state.conflicts.map((c) => c.theirs), [words('b', 'Two, rewritten')]);
});

test('words being typed stay when a save’s answer or a refusal brings another person’s change', async () => {
  for (const refusing of [false, true]) {
    const service = new Service([words('a', 'One'), words('b', 'Two'), words('c', 'Three')]);
    const doc = open(service);
    doc.type(2, ' mine');
    service.apply({ baseRevision: 1, sittingId: 'other', ops: [{ op: 'replace', id: 'a', piece: { kind: 'text', text: 'One theirs' } }, { op: 'insert', after: 'a', piece: { kind: 'text', text: 'Added' } }] });
    service.rename('Their plan');
    service.refusing = refusing;
    const saving = doc.saver.flush();
    // Typed while the save is on its way, so these words are only on the page when the answer lands.
    doc.type(2, ' still');
    assert.equal(await saving, true);
    const expected = ['One theirs', 'Added', 'Two', 'Three mine still'];
    assert.deepEqual(doc.texts(), expected);
    assert.deepEqual(theTexts(service), expected);
    assert.equal(doc.page.state.selection.$from.parent.textContent, 'Three mine still');
    assert.deepEqual(doc.said, [{ title: 'Their plan' }]);
    // All of it came with the answers: a whole read would hide an answer that was not taken.
    assert.equal(service.reads, 0);
  }
});

test('a piece changed in both places keeps both until the person chooses', async () => {
  for (const which of ['mine', 'theirs'] as const) {
    const service = new Service([words('a', 'One'), words('b', 'Two')]);
    const doc = open(service);
    doc.type(0, ' mine');
    doc.type(1, ' mine');
    service.apply({ baseRevision: 1, sittingId: 'other', ops: [{ op: 'replace', id: 'a', piece: { kind: 'text', text: 'One theirs' } }] });
    assert.equal(await doc.saver.flush(), false);
    assert.equal(doc.saver.state.status, 'stale');
    assert.deepEqual(doc.saver.state.conflicts.map((c) => c.theirs), [words('a', 'One theirs')]);
    assert.deepEqual(doc.texts(), ['One mine', 'Two mine']);
    // The other piece is stored meanwhile, and nothing of theirs is written over.
    assert.deepEqual(theTexts(service), ['One theirs', 'Two mine']);
    doc.saver.choose('a', which);
    assert.equal(await doc.saver.flush(), true);
    assert.deepEqual(theTexts(service), [`One ${which}`, 'Two mine']);
    assert.deepEqual(doc.texts(), theTexts(service));
  }
});

test('a save that fails says so, keeps the text, and is retried as the same request', async () => {
  const service = new Service([words('a', 'One')]);
  const doc = open(service);
  doc.lineAfter(0, 'New');
  // The service stores it, and the answer is lost.
  service.next = () => {
    throw new TypeError('Failed to fetch');
  };
  assert.equal(await doc.saver.flush(), false);
  assert.equal(doc.saver.state.status, 'failed');
  doc.type(1, ' text');
  assert.deepEqual(doc.texts(), ['One', 'New text']);
  assert.equal(await doc.saver.flush(), true);
  assert.deepEqual(service.requests[1], service.requests[0]);
  assert.deepEqual(theTexts(service), ['One', 'New text']);
  assert.equal(doc.saver.state.status, 'saved');
});

test('a letter typed in any kind of piece leaves every other stored field as it was', async () => {
  const held = { toConfirm: ['Acme'], origin: { documentId: 'd', pieceId: 'p', version: 2, changedSince: false } };
  const all = [
    { kind: 'heading', level: 2, text: 'Heading', attrs: { align: 'center' } },
    { kind: 'text', text: 'Words', attrs: { style: 'callout', align: 'right' } },
    { kind: 'list', ordered: false, items: ['one', 'two'], attrs: { levels: [0, 1] } },
    // `boldFirst` stands for a setting added after this console was built.
    { kind: 'table', title: 'T', sourceNote: 'S', columns: ['A', 'B'], rows: [['1', '2']], attrs: { columnWidths: [40, 60], align: ['left', 'right'], totalRow: true, boldFirst: true } },
    { kind: 'chart', type: 'bar', categories: ['Q1'], series: [{ name: 'Units', values: [1] }], title: 'T', unit: 'U', sourceNote: 'S', target: { value: 2, label: 'Plan' }, attrs: { labels: true, height: 40, later: 1 } },
    { kind: 'image', fileId: 'file-1', alt: 'A bridge', attrs: { width: 50, align: 'left', caption: 'Span' } },
    { kind: 'figures', items: [{ value: '1', label: 'A', note: 'n' }, { value: '2', label: 'B', note: '' }] },
    { kind: 'facts', rows: [['Name', 'Alder']] },
    { kind: 'signature', parties: [{ for: 'For', name: 'N', role: 'R' }] },
    { kind: 'pageBreak' },
  ].map((p) => ({ ...p, ...held })) as unknown as Piece[];
  // Where a copy came from is the service's to say and to keep, so the editor never sends it.
  const written = (piece: Piece) => Object.fromEntries(Object.entries(piece).filter(([name]) => name !== 'origin'));
  for (const piece of all) {
    const service = new Service([{ ...piece, id: 'p' }]);
    const doc = open(service);
    if (piece.kind === 'pageBreak') {
      assert.deepEqual(blocksOf(doc.page.state.doc)[0].piece, written(piece));
      continue;
    }
    let words = 0;
    doc.page.state.doc.descendants((node, pos) => {
      if (!words && node.isTextblock) words = pos + 1;
    });
    doc.page.dispatch(piece.kind === 'image' ? doc.page.state.tr.setNodeAttribute(0, 'alt', `§${piece.alt}`) : doc.page.state.tr.insertText('§', words));
    await doc.saver.flush();
    const sent = (service.requests[0].ops[0] as { piece: Piece }).piece;
    assert.deepEqual(JSON.parse(JSON.stringify(sent).replace('§', '')), written(piece), piece.kind);
  }

  // What the person clears is sent as cleared: a title left out, and settings with nothing set as none.
  const service = new Service([{ ...all[3], id: 't' }, { ...all[4], id: 'c' }]);
  const cleared = open(service);
  const table = cleared.page.state.doc.child(0);
  cleared.page.dispatch(cleared.page.state.tr.delete(2, 2 + table.child(0).content.size));
  let chart = 0;
  cleared.page.state.doc.descendants((node, pos) => {
    if (node.type.name === 'chart') chart = pos;
  });
  const { attrs: _off, ...data } = cleared.page.state.doc.nodeAt(chart)!.attrs.data as { attrs: object };
  cleared.page.dispatch(cleared.page.state.tr.setNodeAttribute(chart, 'data', data));
  await cleared.saver.flush();
  const [first, second] = service.requests[0].ops.map((o) => (o as unknown as { piece: { title?: string; attrs?: object } }).piece);
  assert.deepEqual([first.title, second.attrs], [null, {}]);
  // One save, and nothing after it.
  assert.equal(cleared.saver.state.status, 'saved');
  assert.equal(await cleared.saver.flush(), true);
  assert.equal(service.requests.length, 1);

  // A chart deleted and brought back by undo keeps its title, unit, note and target.
  const before = open(new Service([{ ...all[4], id: 'c' }])).page.state.doc;
  let undone = EditorState.create({ doc: before, plugins: [...plugins, history()] });
  const run = (tr: Transaction) => (undone = undone.apply(tr));
  run(undone.tr.replaceWith(0, before.child(0).nodeSize, schema.nodes.paragraph.create()));
  undo(undone, run);
  assert.deepEqual(blocksOf(undone.doc).map((b) => b.piece), [written(all[4])]);

  // A table copied and pasted: what the copy puts on the page is what the paste reads.
  const copied = open(new Service([{ ...all[3], id: 't' }]));
  const block = copied.page.state.doc.child(0);
  const [, marks] = schema.nodes.tableBlock.spec.toDOM!(block) as unknown as [string, Record<string, string>];
  const cellsOf = (...texts: string[]) => el('tr', {}, ...texts.map((t) => el('td', {}, el('p', {}, t))));
  const html = el('div', {}, el('div', marks, el('div', { 'data-table-title': '' }, 'T'), el('table', {}, el('tbody', {}, cellsOf('A', 'B'), cellsOf('1', '2'))), el('div', { 'data-table-note': '' }, 'S')));
  const slice = DOMParser.fromSchema(schema).parseSlice(html as never);
  copied.page.dispatch(copied.page.state.tr.replaceWith(copied.page.state.doc.content.size, copied.page.state.doc.content.size, slice.content));
  assert.deepEqual(blocksOf(copied.page.state.doc).map((b) => b.piece), [written(all[3]), written(all[3])]);

  // A column more, and the settings with one entry a column no longer fit.
  const doc = open(new Service([{ ...all[3], id: 't' }]));
  let cell = 0;
  doc.page.state.doc.descendants((node, pos) => {
    if (!cell && node.type.name === 'tableHeader') cell = pos + 2;
  });
  doc.page.dispatch(doc.page.state.tr.setSelection(TextSelection.create(doc.page.state.doc, cell)));
  addColumnAfter(doc.page.state, doc.page.dispatch);
  assert.deepEqual((blocksOf(doc.page.state.doc)[0].piece as { attrs: object }).attrs, { totalRow: true, boldFirst: true });
});

test('a field stops at its limit, and a part the service refuses does not stop the others being saved', async () => {
  const tile = { value: '1', label: 'A', note: '' };
  const service = new Service([{ id: 'g', kind: 'figures', items: [tile, tile] }, words('a', 'One')]);
  const doc = open(service);
  let value = 0;
  doc.page.state.doc.descendants((node, pos) => {
    if (!value && node.type.name === 'figureValue') value = pos + 1 + node.content.size;
  });
  const stored = () => (blocksOf(doc.page.state.doc)[0].piece as { items: { value: string }[] }).items[0].value;

  // 41 characters do not go in by typing, and a paste is cut to what fits.
  doc.page.dispatch(doc.page.state.tr.insertText('x'.repeat(40), value));
  assert.equal(stored(), '1');
  // The page is told the limit, so what was typed does not vanish without a word.
  const told: number[] = [];
  const watched = EditorState.create({ doc: doc.page.state.doc, plugins: [lineLimits((limit) => told.push(limit))] });
  watched.apply(watched.tr.insertText('x'.repeat(40), value));
  assert.deepEqual(told, [40]);
  doc.page.dispatch(doc.page.state.tr.setSelection(TextSelection.create(doc.page.state.doc, value)));
  // Undo after a cut paste gives back what stood before it, and keeps the typing just before.
  let undone = EditorState.create({ doc: doc.page.state.doc, selection: TextSelection.create(doc.page.state.doc, value), plugins: [...plugins, history()] });
  const run = (tr: Transaction) => (undone = undone.apply(tr));
  const long = new Slice(Fragment.from(schema.text('y'.repeat(60))), 0, 0);
  run(undone.tr.insertText('2'));
  const before = undone.doc;
  run(pasteWithin(undone, long)!.tr);
  undo(undone, run);
  assert.ok(undone.doc.eq(before));

  const pasted = pasteWithin(doc.page.state, long)!;
  assert.equal(pasted.limit, 40);
  doc.page.dispatch(pasted.tr);
  assert.equal(stored(), `1${'y'.repeat(39)}`);

  // Words that are over all the same, against a service that stores a call whole or not at all.
  const apply = service.apply.bind(service);
  service.apply = (request) => {
    const at = request.ops.findIndex((o) => 'piece' in o && o.piece.kind === 'figures' && o.piece.items.some((i) => i.value.length > 40));
    if (at >= 0) throw Object.assign(new Error('Refused.'), { status: 422, code: 'invalid_piece', details: { piece: `ops[${at}] (replace) (figures)`, reason: 'items.0.value: String should have at most 40 characters' } });
    return apply(request);
  };
  doc.page.dispatch(doc.page.state.tr.insertText('z', value).setMeta('fromElsewhere', true));
  doc.type(1, ' two');
  assert.equal(await doc.saver.flush(), false);
  assert.equal((service.pieces[1] as { text: string }).text, 'One two');
  assert.equal(doc.saver.state.status, 'stale');
  assert.deepEqual(doc.saver.state.refused.map((r) => [r.key, r.why]), [['g', 'Too long: 40 characters at most.']]);
  assert.equal(stored().length, 41);
  const sent = service.requests.length;
  await doc.saver.flush();
  assert.equal(service.requests.length, sent);

  // Once it reads differently it is sent again.
  const from = value;
  doc.page.dispatch(doc.page.state.tr.delete(from, from + 2));
  assert.equal(await doc.saver.flush(), true);
  assert.equal(doc.saver.state.status, 'saved');
  assert.equal((service.pieces[0] as { items: { value: string }[] }).items[0].value.length, 39);
});

test('a refusal that names no part still saves the others, and a lost answer or a 500 sets nothing aside', async () => {
  const service = new Service([words('a', 'One'), words('b', 'Two'), words('c', 'Three')]);
  const doc = open(service);
  const apply = service.apply.bind(service);
  let failing: Error | null = null;
  service.apply = (request) => {
    if (failing) throw failing;
    if (request.ops.some((o) => 'piece' in o && (o.piece as { text: string }).text.includes('bad'))) throw Object.assign(new Error('Refused.'), { status: 422 });
    return apply(request);
  };
  [0, 1, 2].forEach((block) => doc.type(block, block === 1 ? ' bad' : ' good'));

  for (const error of [new TypeError('Failed to fetch'), Object.assign(new Error('Broke.'), { status: 500 })]) {
    failing = error;
    assert.equal(await doc.saver.flush(), false);
    assert.deepEqual([doc.saver.state.status, doc.saver.state.refused], ['failed', []]);
  }
  assert.deepEqual(service.requests[1], service.requests[0]);
  assert.equal(service.requests[1].ops.length, 3);

  failing = null;
  assert.equal(await doc.saver.flush(), false);
  assert.deepEqual(theTexts(service), ['One good', 'Two', 'Three good']);
  assert.deepEqual(doc.saver.state.refused, [{ key: 'b', why: 'Refused.' }]);
  assert.equal(doc.saver.state.status, 'stale');
});

test('a part refused for want of room is sent again once there is room, and a moved part is never only removed', async () => {
  const three = () => [words('a', 'One'), words('b', 'Two'), words('c', 'Three')];
  /** Refuses a call that would leave more than `most` parts, naming no operation, as a full document does. */
  const roomFor = (service: Service, most: () => number) => {
    const apply = service.apply.bind(service);
    service.apply = (request) => {
      const after = service.pieces.length + request.ops.filter((o) => o.op === 'insert').length - request.ops.filter((o) => o.op === 'delete').length;
      if (after > most()) throw Object.assign(new Error('No room.'), { status: 422, code: 'item_too_large' });
      return apply(request);
    };
  };
  const paragraph = (text: string) => schema.nodes.paragraph.create(null, schema.text(text));
  const add = (doc: ReturnType<typeof open>, text: string) => doc.page.dispatch(doc.page.state.tr.insert(doc.page.state.doc.content.size, paragraph(text)));
  const remove = (doc: ReturnType<typeof open>, block: number) => doc.page.dispatch(doc.page.state.tr.delete(doc.start(block), doc.start(block) + doc.page.state.doc.child(block).nodeSize));

  // The save that follows another change sends it again, with nobody asking.
  const full = new Service(three());
  roomFor(full, () => 3);
  const typing = open(full, 5);
  add(typing, 'Four');
  await new Promise((done) => setTimeout(done, 40));
  assert.equal(typing.saver.state.status, 'stale');
  remove(typing, 1);
  await new Promise((done) => setTimeout(done, 40));
  assert.deepEqual(theTexts(full), ['One', 'Three', 'Four']);
  assert.equal(typing.saver.state.status, 'saved');

  // So does asking for a save, when the cause went away with nothing changed here.
  const later = new Service(three());
  let most = 3;
  roomFor(later, () => most);
  const asking = open(later);
  add(asking, 'Four');
  assert.equal(await asking.saver.flush(), false);
  most = 4;
  assert.equal(await asking.saver.flush(), true);
  assert.deepEqual(theTexts(later), ['One', 'Two', 'Three', 'Four']);

  // A part moved by cut and paste, whose copy is refused, stays stored where it was.
  const moved = new Service(three());
  const apply = moved.apply.bind(moved);
  moved.apply = (request) => {
    if (request.ops.some((o) => o.op === 'insert')) throw Object.assign(new Error('Not checked yet.'), { status: 422, code: 'bad_picture' });
    return apply(request);
  };
  const cutting = open(moved);
  remove(cutting, 1);
  add(cutting, 'Two');
  assert.equal(await cutting.saver.flush(), false);
  assert.deepEqual(theTexts(moved), ['One', 'Two', 'Three']);

  // A service that refuses everything is not asked for ever.
  const never = new Service([words('a', 'One')]);
  never.apply = () => {
    throw Object.assign(new Error('Not checked yet.'), { status: 422, code: 'bad_picture' });
  };
  const many = open(never);
  for (let i = 0; i < 30; i++) add(many, `Part ${i}`);
  assert.equal(await many.saver.flush(), false);
  assert.deepEqual([never.requests.length, many.saver.state.status], [21, 'failed']);
});

const paragraphs = (count: number, word: string) => Array.from({ length: count }, (_, i) => schema.nodes.paragraph.create(null, schema.text(`${word} ${i}`)));
const lines = (count: number, word: string) => Array.from({ length: count }, (_, i) => words(`p${i}`, `${word} ${i}`));
/** Holds the service to its limits: the operations of one call, and the parts of one document. */
function limited(service: Service) {
  const apply = service.apply.bind(service);
  service.apply = (request) => {
    if (request.ops.length > 5000) throw Object.assign(new Error('ops: List should have at most 5000 items'), { status: 400, code: 'validation_failed' });
    const after = service.pieces.length + request.ops.filter((o) => o.op === 'insert').length - request.ops.filter((o) => o.op === 'delete').length;
    if (after > 5000) throw Object.assign(new Error('No room.'), { status: 422, code: 'item_too_large' });
    return apply(request);
  };
  return service;
}

test('more changes than one call takes are sent in several calls, and all are stored', async () => {
  const service = limited(new Service(lines(2600, 'Old')));
  const doc = open(service);
  doc.page.dispatch(doc.page.state.tr.replaceWith(0, doc.page.state.doc.content.size, paragraphs(2600, 'New')));
  assert.equal(await doc.saver.flush(), true);
  assert.deepEqual(theTexts(service), Array.from({ length: 2600 }, (_, i) => `New ${i}`));
});

test('a paste too large to store holds back only what was pasted, and the other changes are stored', async () => {
  const full = (service: Service, over: (request: EditRequest) => boolean) => {
    const apply = service.apply.bind(service);
    service.apply = (request) => {
      if (over(request)) throw Object.assign(new Error('No room.'), { status: 422, code: 'item_too_large' });
      return apply(request);
    };
  };
  const service = new Service([words('a', 'One'), words('b', 'Two')]);
  full(service, (request) => request.ops.filter((o) => o.op === 'insert').length > 50);
  const doc = open(service);
  doc.page.dispatch(doc.page.state.tr.insertText('!', doc.start(0) + 4));
  doc.page.dispatch(doc.page.state.tr.insert(doc.page.state.doc.content.size, paragraphs(200, 'Line')));
  doc.page.dispatch(doc.page.state.tr.insertText('?', doc.start(1) + 4));
  assert.equal(await doc.saver.flush(), false);
  assert.deepEqual(theTexts(service), ['One!', 'Two?']);
  assert.equal(doc.page.state.doc.childCount, 202);
  assert.equal(doc.saver.state.refused.length, 200);
  assert.equal(doc.saver.state.full, true);
  assert.equal(doc.saver.state.detail, 'What you added is not saved: the document would be too large. Remove some of it.');

  // The same where the room is taken by many parts made longer: the small change beside them is stored.
  const many = new Service(Array.from({ length: 26 }, (_, i) => words(`p${i}`, `Part ${i}`)));
  full(many, (request) => JSON.stringify(request.ops).length > 5_000);
  const long = open(many);
  for (let i = 25; i > 0; i--) long.page.dispatch(long.page.state.tr.insertText('x'.repeat(500), long.start(i) + 1));
  long.page.dispatch(long.page.state.tr.insertText('!', long.start(0) + 1));
  assert.equal(await long.saver.flush(), false);
  assert.equal(theTexts(many)[0], '!Part 0');
  assert.equal(theTexts(many)[1], 'Part 1');
});

/** As much of a browser's element as the editor's paste reader asks for. */
function el(name: string, attrs: Record<string, string> = {}, ...children: (string | object)[]) {
  const nodes = children.map((c) => (typeof c === 'string' ? { nodeType: 3, nodeName: '#text', nodeValue: c } : c)) as Record<string, unknown>[];
  nodes.forEach((n, i) => (n.nextSibling = nodes[i + 1] ?? null));
  return {
    nodeType: 1,
    nodeName: name.toUpperCase(),
    childNodes: nodes,
    children: nodes.filter((n) => n.nodeType === 1),
    textContent: nodes.map((n) => n.nodeValue ?? n.textContent).join(''),
    firstChild: nodes[0] ?? null,
    nextSibling: null as unknown,
    style: { length: 0, getPropertyValue: () => '' },
    getAttribute: (a: string) => attrs[a] ?? null,
    hasAttribute: (a: string) => a in attrs,
    matches: (selector: string) =>
      selector.split(',').some((one) => {
        const [, tag, rest] = /^\s*([\w-]*)(.*)$/.exec(one)!;
        return (!tag || tag === name) && [...rest.matchAll(/\[([\w-]+)[^\]]*\]/g)].every(([, a]) => a in attrs);
      }),
    querySelector: () => null,
  };
}

test('a pasted table, picture or link from the web brings no HTML and no address of a picture', async () => {
  const service = new Service([words('a', 'One')]);
  const doc = open(service);
  const pasted = el(
    'div',
    {},
    el('table', {}, el('tbody', {}, el('tr', {}, el('td', { colspan: '2' }, el('p', {}, 'Merged'), el('p', {}, el('strong', {}, 'twice')))), el('tr', {}, el('td', {}, '<i>a</i>'), el('td', { style: 'color:red' }, 'b')))),
    el('p', {}, 'See ', el('img', { src: 'https://example.com/x.png', alt: 'x' }), el('a', { href: 'https://example.com' }, 'site'), el('a', { href: 'javascript:void 0' }, ' here')),
    el('figure', { 'data-file-id': 'https://example.com/x.png' }),
  );
  const slice = DOMParser.fromSchema(schema).parseSlice(pasted as never);
  const { state } = doc.page;
  doc.page.dispatch(state.tr.replaceWith(state.doc.content.size, state.doc.content.size, slice.content));
  await doc.saver.flush();
  const sent = service.requests[0].ops.map((o) => (o as { piece: Piece }).piece).reverse();
  assert.deepEqual(sent, [
    { kind: 'table', columns: ['Merged\n**twice**', ''], rows: [['<i>a</i>', 'b']] },
    { kind: 'text', text: 'See [site](https://example.com) here' },
  ]);
});

/** A paragraph as Word copies one list item, its mark in the spans Word puts around it. */
const wordItem = (list: string, level: number, mark: string, text: string) =>
  `<p class=MsoListParagraph style='mso-list:${list} level${level} lfo1'><![if !supportLists]><span style='mso-list:Ignore'>${mark}<span style='font:7.0pt "Times New Roman"'>&nbsp;&nbsp; </span></span><![endif]>${text}</p>`;

test('a list pasted from Word stays numbered or bulleted, with its levels and without the typed marks', () => {
  // The browser's own parser, as far as this HTML needs it: the text outside the tags, with the spaces Word writes.
  const parsed = (html: string) => ({ body: { textContent: html.split('<').map((part, i) => (i ? part.slice(part.indexOf('>') + 1) : part)).join('').replaceAll('&nbsp;', '\u00a0') } });
  const before = globalThis.DOMParser;
  globalThis.DOMParser = class { parseFromString = parsed; } as never;
  try {
    const pasted = [wordItem('l0', 1, '<b>1</b>.', 'Call the client'), wordItem('l0', 2, 'a)', 'Note the time'), wordItem('l1', 1, '·', 'Card'), wordItem('l1', 2, 'o', 'Statement')].join('');
    assert.equal(
      flatLists(pasted),
      '<ol><li data-level="0"><p>Call the client</p></li><li data-level="1"><p>Note the time</p></li></ol><ul><li data-level="0"><p>Card</p></li><li data-level="1"><p>Statement</p></li></ul>',
    );
  } finally {
    globalThis.DOMParser = before;
  }
});

test('a reader who may not edit sends nothing and still sees what changes', async () => {
  const service = new Service([words('a', 'One')], false);
  const doc = open(service);
  doc.type(0, ' more');
  await doc.saver.flush();
  assert.equal(service.requests.length, 0);

  const reader = open(service);
  service.apply({ baseRevision: 1, sittingId: 'other', ops: [{ op: 'replace', id: 'a', piece: { kind: 'text', text: 'New' } }] });
  reader.saver.receive(service.item());
  assert.deepEqual(reader.texts(), ['New']);
});

const zone = (left: string): Zone => ({ ...emptyZone(), left: [[{ kind: 'text', text: left }]] });

test('a header changed elsewhere keeps what was typed and writes over nothing until the person chooses', async () => {
  const service = new Service([words('a', 'One')]);
  const doc = open(service);
  service.apply({ baseRevision: 1, sittingId: 'other', ops: [{ op: 'setPage', page: { header: zone('Theirs') } }] });
  doc.saver.setPage({ header: zone('Mine') });
  assert.equal(await doc.saver.flush(), false);
  assert.equal(doc.saver.state.pageClash, true);
  assert.deepEqual(doc.saver.state.page, { header: zone('Mine') });
  assert.deepEqual(service.page.header, zone('Theirs'));
  doc.saver.choosePage('mine');
  assert.equal(await doc.saver.flush(), true);
  assert.deepEqual(service.page.header, zone('Mine'));

  // Only the zone changed in both places waits: the footer typed beside it is stored, and "theirs" keeps it.
  service.apply({ baseRevision: service.revision, sittingId: 'other', ops: [{ op: 'setPage', page: { header: zone('Theirs again') } }] });
  doc.saver.setPage({ header: zone('Mine again'), footer: zone('Foot') });
  assert.equal(await doc.saver.flush(), false);
  assert.deepEqual([service.page.header, service.page.footer], [zone('Theirs again'), zone('Foot')]);
  assert.deepEqual(doc.saver.state.page, { header: zone('Mine again') });
  doc.saver.choosePage('theirs');
  assert.equal(await doc.saver.flush(), true);
  assert.deepEqual(service.page.footer, zone('Foot'));
});

test('a header that could not be saved stays typed, says so, and is sent again', async () => {
  const service = new Service([words('a', 'One')]);
  const doc = open(service);
  doc.saver.setPage({ footer: zone('Page one') });
  service.next = () => {
    throw new TypeError('Failed to fetch');
  };
  assert.equal(await doc.saver.flush(), false);
  assert.equal(doc.saver.state.status, 'failed');
  assert.deepEqual(doc.saver.state.page, { footer: zone('Page one') });
  assert.equal(await doc.saver.flush(), true);
  assert.deepEqual(service.page.footer, zone('Page one'));

  // Typed back to what was stored while a save of something else is on its way: that is still sent.
  doc.saver.setPage({ footer: zone('Page two') });
  service.next = () => doc.saver.setPage({ footer: zone('Page one') });
  await doc.saver.flush();
  await doc.saver.flush();
  assert.deepEqual(service.page.footer, zone('Page one'));

  // Refused by the service: kept, told in words of our own, and sent once, not round and round.
  const sent = service.requests.length;
  const apply = service.apply.bind(service);
  service.apply = (request) => {
    if (JSON.stringify(request).includes('Too much')) throw Object.assign(new Error('page.header.left: List should have at most 3 items after validation, not 4'), { status: 422, code: 'invalid_piece' });
    return apply(request);
  };
  doc.saver.setPage({ header: zone('Too much') });
  assert.equal(await doc.saver.flush(), false);
  assert.equal(service.requests.length, sent + 1);
  assert.equal(doc.saver.state.detail, 'The header or footer is not saved. Each place takes 3 lines at most.');
  // Each limit says itself, not the one picture it was not about.
  const why = (said: string) => headerRefused(new Error(said)).slice('The header or footer is not saved. '.length);
  assert.equal(why('page.header.left.0: List should have at most 10 items after validation, not 11'), 'One line holds too many pieces: 10 at most. Use less bold and italic, or fewer fields.');
  assert.equal(why('page.header.left.0.0.text.text: String should have at most 500 characters'), 'Its text is too long: 500 characters at most.');
  assert.equal(why('page.header: a header or footer holds one picture'), 'It holds one picture.');
  assert.equal(why('page.header.left.0.0: Field required'), 'It can’t be saved as it is.');
  assert.ok(doc.saver.state.page);

  // One zone refused does not hold back the others sent with it.
  doc.saver.setPage({ footer: zone('Kept') });
  assert.equal(await doc.saver.flush(), false);
  assert.deepEqual(service.page.footer, zone('Kept'));
  assert.deepEqual(doc.saver.state.page, { header: zone('Too much') });
});

test('a box filled on opening writes over nothing changed since, unless the person says so again', () => {
  const [shown, mine, theirs] = [{ alt: 'Office' }, { alt: 'Head office' }, { alt: 'The office in May' }];
  assert.equal(onApply(shown, shown, theirs), 'nothing');
  assert.equal(onApply(shown, mine, theirs), 'changedElsewhere');
  assert.equal(onApply(shown, mine, shown), 'write');
  // The second Apply, after the box has said so.
  assert.equal(onApply(theirs, mine, theirs), 'write');
});

test('a read that left before a save does not bring back the header that was replaced', async () => {
  const qc = new QueryClient();
  const queryKey = ['item'];
  qc.setQueryData(queryKey, { header: 'Old' });
  let answer = (_: object) => {};
  const read = qc.fetchQuery({ queryKey, queryFn: () => new Promise<object>((r) => (answer = r)), staleTime: 0 });
  keepSaid(qc, queryKey, { header: 'New' });
  await new Promise((r) => setTimeout(r));
  answer({ header: 'Old' });
  await read.catch(() => {});
  assert.deepEqual(qc.getQueryData(queryKey), { header: 'New' });
  qc.clear();
});

test('going back stores what is typed first, and does not go back when that fails', async () => {
  const service = new Service([words('a', 'One')]);
  const doc = open(service);
  doc.type(0, ' typed');
  const held: string[][] = [];
  const restore = async () => {
    held.push(theTexts(service));
    return 'restored';
  };
  assert.equal(await goBack(() => doc.saver.flush(), restore), 'restored');
  assert.deepEqual(held, [['One typed']]);

  assert.equal(await goBack(async () => false, restore), null);
  assert.equal(held.length, 1);
});
