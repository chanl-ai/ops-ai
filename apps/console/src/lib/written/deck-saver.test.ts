import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { DeckRequest, EditReply, Layout, Piece, StoredSlide, WrittenItem } from '../types/written.ts';
import type { DeckSlide } from './deck.ts';
import { DeckSaver } from './deck-saver.ts';

const LAYOUT = { id: 'message', name: 'Points', dark: false, slots: [{ id: 'title', kinds: ['heading'], x: 0, y: 0, w: 100, h: 10, size: 30 }, { id: 'points', kinds: ['list'], x: 0, y: 20, w: 100, h: 60, size: 22, items: 2 }] } as unknown as Layout;
const heading = (text: string): Piece => ({ kind: 'heading', level: 1, text });

/** A deck as files-service keeps it: whole slides and their parts, each with an id, and one revision for each save. */
class Service {
  revision = 1;
  made = 0;
  slides: StoredSlide[] = ['a', 'b'].map((id) => ({ kind: 'slide', id, layout: 'message', elements: [{ ...heading(id), id: `${id}1`, slot: 'title' }] }) as StoredSlide);
  /** Slides others changed, by the revision that did. */
  changedBy = new Map<string, number>();
  requests: DeckRequest[] = [];
  read = async () => structuredClone({ id: 'd', kind: 'deck', title: 'Deck', revision: this.revision, version: this.revision, mayEdit: true, pieces: this.slides }) as unknown as WrittenItem;
  other(id: string, text: string) {
    this.revision += 1;
    this.changedBy.set(id, this.revision);
    this.slides = this.slides.map((s) => (s.id === id ? { ...s, elements: s.elements.map((e) => ({ ...e, text })) as StoredSlide['elements'] } : s));
  }
  send = async (request: DeckRequest): Promise<EditReply> => {
    this.requests.push(structuredClone(request));
    for (const op of request.ops) {
      const of = this.slides.find((s) => 'id' in op && (s.id === op.id || s.elements.some((e) => e.id === op.id)));
      if (of && (this.changedBy.get(of.id) ?? 0) > request.baseRevision) throw Object.assign(new Error('stale'), { status: 409, code: 'stale_piece' });
    }
    this.revision += 1;
    for (const op of request.ops) {
      if (op.op === 'insert') {
        const id = `new${++this.made}`;
        const at = op.after === 'start' ? 0 : this.slides.findIndex((s) => s.id === op.after) + 1;
        this.slides.splice(at, 0, { ...op.piece, id, elements: op.piece.elements.map((e, i) => ({ ...e, id: `${id}-${i}` })) } as StoredSlide);
      } else if (op.op === 'replace' && op.piece.kind !== 'slide') {
        const { piece } = op;
        this.slides = this.slides.map((s) => ({ ...s, elements: s.elements.map((e) => (e.id === op.id ? ({ ...piece, id: e.id } as typeof e) : e)) }));
      } else assert.fail(`not in this service: ${op.op}`);
    }
    return { revision: this.revision, changed: [], others: [], ids: this.slides.map((s) => s.id), pieces: [] } as unknown as EditReply;
  };
}

const open = async (service: Service) => new DeckSaver({ item: await service.read(), layouts: [LAYOUT], sittingId: 's', send: (r) => service.send(r), read: () => service.read(), wait: 1_000_000 });
const titled = (saver: DeckSaver, key: string, text: string) => saver.change(saver.state().slides.map((s) => (s.key === key ? { ...s, parts: { ...s.parts, title: heading(text) } } : s)));
const titles = (slides: { parts: DeckSlide['parts'] }[]) => slides.map((s) => (s.parts.title as { text: string }).text);
const stored = (service: Service) => service.slides.map((s) => (s.elements[0] as unknown as { text: string }).text);

test('a new slide keeps its key once stored, so what is typed while it is saved goes to the same slide', async () => {
  const service = new Service();
  const saver = await open(service);
  const send = service.send;
  // Typed after the first save has left.
  service.send = async (request) => {
    service.send = send;
    const reply = await send(request);
    titled(saver, 'mine', 'Typed later');
    return reply;
  };
  const [a, b] = saver.state().slides;
  saver.change([a, { key: 'mine', layout: 'message', parts: { title: heading('New') }, notes: '' }, b]);
  assert.equal(await saver.flush(), true);
  assert.deepEqual(stored(service), ['a', 'Typed later', 'b']);
  assert.deepEqual(service.requests[1].ops, [{ op: 'replace', id: 'new1-0', piece: { ...heading('Typed later'), slot: 'title' } }]);
  assert.deepEqual(saver.state().slides.map((s) => s.key), ['a', 'mine', 'b']);
  saver.close();
});

test('a save whose answer was lost adds no second slide', async () => {
  const service = new Service();
  const saver = await open(service);
  const send = service.send;
  service.send = async (request) => {
    await send(request);
    service.send = send;
    throw new Error('Failed to fetch');
  };
  saver.change([{ key: 'mine', layout: 'message', parts: { title: heading('New') }, notes: '' }, ...saver.state().slides]);
  assert.equal(await saver.flush(), false);
  assert.equal(saver.state().status, 'failed');
  assert.equal(await saver.flush(), true);
  assert.deepEqual(stored(service), ['New', 'a', 'b']);
  assert.deepEqual(saver.state().slides.map((s) => s.key), ['mine', 'a', 'b']);
  saver.close();
});

test('another person’s change is joined; in the same place nothing is stored until the person chooses', async () => {
  const service = new Service();
  const saver = await open(service);
  service.other('a', 'Theirs');
  titled(saver, 'b', 'Mine');
  assert.equal(await saver.flush(), true);
  assert.deepEqual(titles(saver.state().slides), ['Theirs', 'Mine']);

  service.other('b', 'Theirs too');
  titled(saver, 'b', 'Mine again');
  assert.equal(await saver.flush(), false);
  assert.deepEqual([saver.state().status, saver.state().clashes.map((c) => c.key), stored(service)], ['stale', ['b'], ['Theirs', 'Theirs too']]);
  saver.choose('b', 'mine');
  assert.equal(await saver.flush(), true);
  assert.deepEqual(stored(service), ['Theirs', 'Mine again']);
  saver.close();
});

test('undo takes back one step and keeps what another person wrote since; a slide over a limit stays on the page', async () => {
  const service = new Service();
  const saver = await open(service);
  titled(saver, 'a', 'Mine');
  assert.equal(await saver.flush(), true);
  service.other('b', 'Theirs');
  saver.receive(await service.read());
  saver.undo();
  assert.equal(await saver.flush(), true);
  assert.deepEqual(stored(service), ['a', 'Theirs']);
  saver.redo();
  saver.change(saver.state().slides.map((s) => (s.key === 'b' ? { ...s, parts: { ...s.parts, points: { kind: 'list', ordered: false, items: ['1', '2', '3'] } } } : s)));
  assert.equal(await saver.flush(), false);
  assert.deepEqual([stored(service), saver.state().detail], [['Mine', 'Theirs'], 'Slide 2: at most 2 items.']);
  saver.close();
});
