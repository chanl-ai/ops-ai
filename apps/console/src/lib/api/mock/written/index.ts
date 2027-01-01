/** Sample documents for a console with no service behind it, and the answers of the calls marked MOCKED_ROUTE. */
import type { ListParams } from '@/lib/types/query';
import { PLAIN, PLAIN_CHART } from '@/lib/written/theme';
import type { DeckOp, EditOp, ExportJob, Layout, PartChange, SlidePiece, StoredPiece, StoredSlide, VersionRow, WrittenChanges, WrittenKind, WrittenRecord, WrittenRow } from '@/lib/types/written';

import { ApiError } from '../../contract';
import type { WrittenApi } from '../../written-contract';
import { createBrandMock } from './brand';
import { seedDocuments } from './seed';
import { composedRecord, createTemplatesMock } from './templates';

const later = <T>(value: T): Promise<T> => new Promise((done) => setTimeout(() => done(structuredClone(value)), 150));
const DAY = 86_400_000;

type Kept = Omit<VersionRow, 'current'> & { title: string; pieces: StoredPiece[] };

const row = (d: WrittenRecord): WrittenRow => ({
  id: d.id,
  kind: d.kind,
  title: d.title,
  revision: d.revision,
  version: d.version,
  number: null,
  updatedAt: d.updatedAt,
  removeAfter: d.removeAfter,
  restorableUntil: null,
  unavailable: null,
  preview: d.pieces.slice(0, 4),
  can: d.can,
  fields: d.fields,
  fieldLabels: Object.fromEntries(Object.entries(d.fieldInfo ?? {}).map(([name, info]) => [name, info.label || name])),
  theme: d.theme,
});

const paged = <T>(all: T[], { page, pageSize }: ListParams) => {
  const start = (page - 1) * pageSize;
  return {
    data: all.slice(start, start + pageSize),
    pagination: { page, pageSize, total: all.length, totalPages: Math.max(1, Math.ceil(all.length / pageSize)), hasNext: start + pageSize < all.length, hasPrev: page > 1, nextCursor: null },
    facets: {},
  };
};

const kept = (d: WrittenRecord, version: number, at: string, by: Kept['by'], line: string, pieces: StoredPiece[]): Kept => ({ version, at, by, line, turnId: null, threadId: null, alsoByYou: false, title: d.title, pieces: structuredClone(pieces) });

/** The earlier versions of a seeded document, each one part shorter than the next. */
const past = (d: WrittenRecord): Kept[] =>
  Array.from({ length: d.version }, (_, i) => {
    const version = i + 1;
    const at = new Date(Date.parse(d.updatedAt) - (d.version - version) * 3_600_000).toISOString();
    return kept(d, version, at, version % 2 ? 'assistant' : 'you', version === 1 ? 'Created' : 'Added a part', d.pieces.slice(0, Math.max(1, d.pieces.length - (d.version - version))));
  });

/** What the sample chat's replies rewrote (lib/api/mock/chat), by turn and document. */
const REWRITES: Record<string, { line: string; pieceId: string; before: string; after: string }> = {
  'turn_sample_shorter:fil_sample_visit': { line: 'Shortened the opening paragraph', pieceId: 'p2', before: 'We offer weekly visits to those patients who, for a range of reasons, are not able to travel to the clinic.', after: 'Weekly visits for patients who cannot travel to the clinic.' },
  'turn_sample_answer:fil_sample_visit': { line: 'Made the heading plainer', pieceId: 'p1', before: 'Plan for visits made at home', after: 'Home visit plan' },
  'turn_sample_answer:fil_sample_supplier': { line: 'Made the heading plainer', pieceId: 'p1', before: 'Seasonal assessment of suppliers', after: 'Supplier review' },
};
const MADE = 'turn_sample_made';

const slot = (id: string, kinds: string[], [x, y, w, h]: number[], size = 18) => ({ id, kinds, x, y, w, h, size }) as Layout['slots'][number];
const TITLE = slot('title', ['heading'], [5.63, 7.33, 88.75, 12.67], 30);
/** Three of the service's layouts, enough to try the screen. */
const LAYOUTS: Layout[] = [
  { id: 'title', name: 'Title', dark: true, slots: [slot('title', ['heading'], [5.63, 35.33, 88.75, 13.33], 50), slot('subtitle', ['text'], [5.63, 54, 88.75, 6.67], 26)] },
  { id: 'message', name: 'Points', dark: false, slots: [TITLE, slot('points', ['list'], [5.63, 26, 54.75, 58.67], 22), slot('side', ['text'], [64.5, 26, 29.87, 32])] },
  { id: 'twoColumns', name: 'Two columns', dark: false, slots: [TITLE, ...(['left', 'right'] as const).map((id, i) => slot(id, ['text', 'list', 'table', 'chart', 'image', 'figures', 'facts'], [i ? 52.25 : 5.63, 23.33, 42.12, 58.67]))] },
];
const sampleSlides = (title: string): StoredPiece[] =>
  [
    { kind: 'slide', id: 's1', layout: 'title', elements: [{ kind: 'heading', level: 1, text: title, id: 's1a', slot: 'title' }] },
    { kind: 'slide', id: 's2', layout: 'message', elements: [{ kind: 'heading', level: 1, text: 'What we propose', id: 's2a', slot: 'title' }, { kind: 'list', ordered: false, items: ['Weekly visits', 'One nurse for each patient'], id: 's2b', slot: 'points' }] },
  ] as unknown as StoredPiece[];

/** A deck's operations, on whole slides and on the parts in them. */
function editSlides(slides: StoredSlide[], ops: DeckOp[], revision: number): string[] {
  const at = (ref: string) => (ref === 'start' ? 0 : slides.findIndex((s) => s.id === ref) + 1);
  const whole = (piece: SlidePiece, id: string) => ({ ...piece, id, elements: piece.elements.map((e, i) => ({ ...e, id: e.id ?? `${id}_${revision}_${i}` })) }) as StoredSlide;
  return ops.map((op, n) => {
    if (op.op === 'insert') {
      const id = `s_${revision}_${n}`;
      slides.splice(at(op.after), 0, whole(op.piece, id));
      return id;
    }
    const i = slides.findIndex((s) => s.id === op.id);
    if (op.op === 'replace') {
      if (op.piece.kind === 'slide') slides[i] = { ...whole(op.piece, op.id), notes: op.piece.notes ?? slides[i].notes };
      else for (const s of slides) s.elements = s.elements.map((e) => (e.id === op.id ? ({ ...op.piece, id: op.id } as StoredPiece) : e));
    } else if (op.op === 'set') slides[i] = { ...slides[i], notes: op.notes || null };
    else {
      const [held] = slides.splice(i, 1);
      if (op.op === 'move') slides.splice(at(op.after), 0, held);
    }
    return op.id;
  });
}

export function createWrittenMock(): WrittenApi {
  const documents = seedDocuments();
  const history = new Map(documents.map((d) => [d.id, past(d)]));
  const gone = new Map<string, string>();
  const made = new Map<string, string>();
  const find = (id: string) => {
    const found = documents.find((d) => d.id === id);
    if (!found) throw new ApiError('Not found', 404, undefined, 'not_found');
    if (gone.has(id)) throw new ApiError('Deleted', 404, undefined, 'item_deleted');
    return found;
  };
  const stored = (d: WrittenRecord, line: string) => {
    d.revision += 1;
    d.version += 1;
    d.updatedAt = new Date().toISOString();
    history.get(d.id)!.push(kept(d, d.version, d.updatedAt, 'you', line, d.pieces));
  };
  const matching = (kind: WrittenKind, search: string | undefined, deleted: boolean) => {
    const words = (search ?? '').trim().toLowerCase();
    return documents.filter((d) => d.kind === kind && gone.has(d.id) === deleted && d.title.toLowerCase().includes(words));
  };
  const get: WrittenApi['get'] = async (id) => later(find(id));
  const undone = new Set<string>();
  /** What one rewrite touched, and whether it can still be taken back. */
  const rewritten = (id: string, turnId: string) => {
    const d = find(id);
    const key = `${turnId}:${id}`;
    const change = REWRITES[key];
    const at = d.pieces.findIndex((p) => p.id === change?.pieceId);
    const now = d.pieces[at];
    const same = !!now && 'text' in now && now.text === change?.after;
    const undo = undone.has(key)
      ? { laterTurnId: null, ok: false, code: 'already_undone', reason: null }
      : same
        ? { laterTurnId: null, ok: true, code: null, reason: null }
        : { laterTurnId: null, ok: false, code: 'changed_since', reason: change ? 'Edited since. Open versions to go back.' : null };
    return { d, key, change, at, now, undo };
  };
  // One finished file of an earlier version and one failed job, so both can be looked at; a new job takes a few seconds.
  type Job = Pick<ExportJob, 'exportId' | 'format' | 'version'> & { documentId: string; started: number; ends: 'ready' | 'failed' | 'cancelled' };
  const jobs: Job[] = [
    { exportId: 'ex_sample_visit', format: 'docx', documentId: 'fil_sample_visit', version: 1, started: 0, ends: 'ready' },
    { exportId: 'ex_sample_supplier', format: 'docx', documentId: 'fil_sample_supplier', version: 1, started: 0, ends: 'failed' },
  ];
  const keys = new Map<string, string>();
  const read = (job: Job): ExportJob => {
    const age = Date.now() - job.started;
    const status = job.ends === 'cancelled' ? 'cancelled' : age < 2_000 ? 'preparing' : age < 4_000 ? 'checking' : job.ends;
    return {
      exportId: job.exportId,
      format: job.format,
      version: job.version,
      newerExists: job.version < find(job.documentId).version,
      status,
      progress: status === 'preparing' ? 40 : 100,
      size: status === 'ready' ? 41_000 : null,
      error: status === 'failed' ? { code: 'interrupted', message: 'The download stopped.' } : null,
    };
  };
  const jobOf = (id: string, exportId: string) => {
    const job = jobs.find((j) => j.documentId === id && j.exportId === exportId);
    if (!job) throw new ApiError('Not found', 404, undefined, 'not_found');
    return job;
  };
  return {
    layouts: async () => later(LAYOUTS),
    ...createBrandMock({ refusal: (message, status, code) => new ApiError(message, status, undefined, code) }),
    ...createTemplatesMock({ refusal: (message, status, code, details) => new ApiError(message, status, undefined, code, details), later }),
    listExports: async (id) => {
      const { kind, pieces, fieldInfo = {}, toFill } = find(id);
      const empty = !pieces.length;
      // As the service answers it: the facts with no value, then whatever else the document still holds open.
      const facts = Object.entries(fieldInfo ?? {}).flatMap(([name, fact]) => (fact.missing ? [{ kind: 'fact' as const, name, words: fact.label || name }] : []));
      const items = [...facts, ...(toFill?.items ?? []).filter((i) => i.kind !== 'fact')];
      return later({
        formats: (['docx', 'pptx'] as const).map((format) => ({ format, available: !empty && !(kind === 'deck' && format === 'docx'), code: empty ? 'empty_document' : null, reason: null })),
        exports: jobs.filter((j) => j.documentId === id).map(read).reverse(),
        toFill: { count: items.length, items },
      });
    },
    startExport: async (id, format, key) => {
      const d = find(id);
      const exportId = keys.get(key) ?? `ex_sample_${jobs.length + 1}`;
      if (!keys.has(key)) jobs.push({ exportId, format, documentId: id, version: d.version, started: Date.now(), ends: 'ready' });
      keys.set(key, exportId);
      return later(read(jobOf(id, exportId)));
    },
    getExport: async (id, exportId) => later(read(jobOf(id, exportId))),
    cancelExport: async (id, exportId) => {
      const job = jobOf(id, exportId);
      job.ends = 'cancelled';
      return later(read(job));
    },
    // There is no file behind the sample, so the screen saves nothing.
    exportFile: async (id, exportId) => {
      jobOf(id, exportId);
      return later({ url: '' });
    },
    turnChanges: async (id, turnId) => {
      const { d, change, now, undo } = rewritten(id, turnId);
      if (!change || !now || !('text' in now)) return later({ version: d.version, changes: [], undo, redo: { laterTurnId: null, ok: false, code: null, reason: null } });
      const part = (text: string) => ({ ...now, text }) as PartChange['before'];
      // The mock takes no Undo back.
      return later({ version: d.version, undo, redo: { laterTurnId: null, ok: false, code: null, reason: null }, changes:[{ pieceId: change.pieceId, change: 'changed' as const, before: part(change.before), after: part(change.after) }] });
    },
    redo: async () => {
      throw new ApiError('The sample keeps nothing to put back.', 409, undefined, 'changed_since');
    },
    undo: async (id, turnId, baseRevision) => {
      const { d, key, change, at, now, undo } = rewritten(id, turnId);
      if (!change || !now || !('text' in now) || !undo.ok || baseRevision !== d.revision) throw new ApiError(undo.reason ?? 'Changed since you looked.', 409, undefined, 'changed_since');
      d.pieces[at] = { ...now, text: change.before };
      undone.add(key);
      stored(d, `Undid: ${change.line}`);
      return later({ revision: d.revision, version: d.version });
    },
    list: async (kind, params) => later({ ...paged(matching(kind, params.search, false).map(row), params), can: { create: { ok: true, code: null, reason: null } } }),
    listDeleted: async (kind, params) =>
      later({
        ...paged(
          matching(kind, params.search, true).map((d) => ({ ...row(d), unavailable: 'deleted' as const, restorableUntil: gone.get(d.id)! })),
          params,
        ),
        can: { create: { ok: true, code: null, reason: null } },
      }),
    get,
    // The sample keeps no record of what moved, so every part is sent once anything has.
    changes: async (id, since) => {
      const d = await get(id);
      if (d.revision <= since) return { revision: d.revision, changed: false, can: d.can } as WrittenChanges;
      return { revision: d.revision, changed: true, version: d.version, title: d.title, page: d.page, can: d.can, ids: d.pieces.map((p) => p.id), pieces: d.pieces } as WrittenChanges;
    },
    create: async (input, key) => {
      const had = made.get(key);
      if (had) return get(had);
      const id = `fil_sample_${documents.length + 1}`;
      const { kind, title } = input;
      const d = 'pieces' in input ? composedRecord(id, input) : { ...seedDocuments()[0]!, id, kind, title, revision: 1, version: 1, pieces: kind === 'deck' ? sampleSlides(title) : [], updatedAt: new Date().toISOString() };
      documents.unshift(d);
      history.set(id, [kept(d, 1, d.updatedAt, 'you', 'Created', d.pieces)]);
      made.set(key, id);
      return get(id);
    },
    edit: async (id, { ops: sent }) => {
      const d = find(id);
      if (d.kind === 'deck' && !sent.some((op) => op.op === 'setField' || op.op === 'setTheme')) {
        const changed = editSlides(d.pieces as unknown as StoredSlide[], sent as DeckOp[], d.revision);
        stored(d, 'Typed changes');
        return later({ revision: d.revision, version: d.version, changed, others: [], ids: d.pieces.map((p) => p.id), pieces: d.pieces });
      }
      const ops = sent as EditOp[];
      const changed: string[] = [];
      const after = (ref: string) => (ref === 'start' ? 0 : d.pieces.findIndex((p) => p.id === ref) + 1);
      for (const [n, op] of ops.entries()) {
        if (op.op === 'insert') {
          const piece = { ...op.piece, id: `p_${d.revision}_${n}` } as StoredPiece;
          d.pieces.splice(after(op.after), 0, piece);
          changed.push(piece.id);
          continue;
        }
        if (op.op === 'setPage') {
          d.page = { ...d.page, ...structuredClone(op.page) };
          changed.push('page');
          continue;
        }
        if (op.op === 'setTheme') {
          const held = d.theme ?? { ...PLAIN, chart: PLAIN_CHART };
          d.theme = op.theme && ({ ...held, ...op.theme, colors: { ...held.colors, ...op.theme.colors } } as NonNullable<typeof d.theme>);
          changed.push('theme');
          continue;
        }
        if (op.op === 'setField') {
          const held = d.fieldInfo?.[op.name];
          const value = op.value ?? d.fields?.[op.name] ?? '';
          d.fields = { ...d.fields, [op.name]: value };
          const info = held ?? ({ type: 'text', required: false, unread: false } as NonNullable<typeof held>);
          d.fieldInfo = { ...d.fieldInfo, [op.name]: { ...info, label: op.label ?? info.label ?? op.name, missing: !value } };
          changed.push(`field.${op.name}`);
          continue;
        }
        const i = d.pieces.findIndex((p) => p.id === op.id);
        const held = d.pieces[i];
        if (!held) throw new ApiError('That part is no longer in the document.', 422);
        if (op.op === 'replace') d.pieces[i] = { ...op.piece, id: op.id } as StoredPiece;
        else if (op.op === 'delete') d.pieces.splice(i, 1);
        else if (op.op === 'move') {
          d.pieces.splice(i, 1);
          d.pieces.splice(after(op.after), 0, held);
        } else if ('text' in held) d.pieces[i] = { ...held, text: held.text.replace(op.find, op.with) };
        changed.push(op.id);
      }
      stored(d, 'Typed changes');
      // As the service does: page settings stand among the parts under the id `page`.
      const said = changed.includes('page') ? [{ id: 'page', kind: 'page', page: d.page } as unknown as StoredPiece] : [];
      return later({ revision: d.revision, version: d.version, changed, others: [], pieces: [...d.pieces.filter((p) => changed.includes(p.id)), ...said] });
    },
    replyChanges: async (writes) => {
      const ids = [...new Set(writes.map((w) => w.documentId))];
      return later(
        writes.flatMap(({ turnId, documentId }) => {
          const item = documents.find((d) => d.id === documentId);
          if (!item) return [];
          const deleted = gone.has(documentId);
          const made = turnId === MADE;
          const undo = !deleted && !made ? rewritten(documentId, turnId).undo : { laterTurnId: null, ok: false, code: null, reason: null };
          const line = made ? 'Wrote the document' : (REWRITES[`${turnId}:${documentId}`]?.line ?? 'Changed the document');
          return [{ turnId, documentId, number: ids.indexOf(documentId) + 1, title: deleted ? '' : item.title, unavailable: deleted ? ('deleted' as const) : null, kind: item.kind, version: item.version, made, line, undo, undone: undone.has(`${turnId}:${documentId}`), redo: { laterTurnId: null, ok: false, code: null, reason: null }, leftovers: [] }];
        }),
      );
    },
    versions: async (id, params) => {
      const d = find(id);
      const rows = history.get(id)!.map(({ title: _title, pieces: _pieces, ...v }) => ({ ...v, current: v.version === d.version }));
      return later(paged(rows.reverse(), params));
    },
    version: async (id, version) => {
      const d = find(id);
      const then = history.get(id)!.find((v) => v.version === version);
      if (!then) throw new ApiError('That version is no longer kept.', 404, undefined, 'not_found');
      return later({ ...d, version, title: then.title, pieces: then.pieces, updatedAt: then.at, mayEdit: false });
    },
    restore: async (id, { version, baseRevision }) => {
      const d = find(id);
      const then = history.get(id)!.find((v) => v.version === version);
      if (!then) throw new ApiError('That version is no longer kept.', 404, undefined, 'not_found');
      if (baseRevision !== d.revision) throw new ApiError('Changed since you looked. Check the new version first.', 409, undefined, 'changed_since');
      const previousVersion = d.version!;
      d.pieces = structuredClone(then.pieces);
      d.title = then.title;
      stored(d, `Restored version ${version}`);
      return later({ revision: d.revision, version: d.version, previousVersion });
    },
    remove: async (id) => {
      find(id);
      const until = new Date(Date.now() + 30 * DAY).toISOString();
      gone.set(id, until);
      return later({ restorableUntil: until });
    },
    undelete: async (id) => {
      gone.delete(id);
      const d = find(id);
      return later({ id, revision: d.revision, version: d.version });
    },
  };
}
