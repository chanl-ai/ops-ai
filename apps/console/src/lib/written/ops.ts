/** What a save sends: the operations that turn the stored pieces into the ones on the page, and nothing else. */
import type { EditOp, Piece, StoredPiece } from '../types/written.ts';
import type { Block } from './pieces.ts';

/** A stored piece, with the form the editor gives it when nobody touches it. */
export interface Held {
  id: string;
  piece: Piece;
  same: string;
  /** The `columns` piece it stands in, and which column; its piece says neither. */
  parent?: string;
  column?: number;
}

export function heldOf({ id, parent, column, ...piece }: StoredPiece, same: (piece: Piece) => string): Held {
  return { id, piece: piece as Piece, same: same(piece as Piece), ...(parent ? { parent, column: column ?? 0 } : {}) };
}

/** A held piece as the service reads it out. */
export const storedOf = ({ id, piece, parent, column }: Held) => ({ ...piece, id, ...(parent ? { parent, column } : {}) }) as StoredPiece;

/** A block on the page, with the id its piece is stored under; null while it is not stored. */
export type Placed = Block & { id: string | null };

/** What a person can clear. A replace always names these, so a cleared one is not taken for one left as it was. */
const CLEARABLE: Partial<Record<string, string[]>> = { table: ['title', 'sourceNote'], chart: ['title', 'unit', 'sourceNote', 'target'], cover: ['label', 'subtitle', 'figures', 'facts', 'pictureFileId', 'logoFileId'] };
const untitled = (piece: Piece) => piece.kind === 'cover' && !piece.title;
/** A cover's title is required, so one emptied on the page stays stored as it was until something is typed. */
const titledAs = (piece: Piece, stored: Piece) => (untitled(piece) && stored.kind === 'cover' ? { ...piece, title: stored.title } : piece) as Piece;
const saidWhole = (piece: Piece) =>({ ...Object.fromEntries((CLEARABLE[piece.kind] ?? []).map((name) => [name, null])), ...piece }) as Piece;

/**
 * The piece a replace sends over `stored`. The page holds every stored field (kept-fields.ts), so one that is missing was
 * cleared. A replace that says nothing of the look keeps it, so a look with nothing left set is sent empty.
 */
export function sentOver(piece: Piece, stored: Piece): Piece {
  const emptied = piece.kind === stored.kind && 'attrs' in stored && !!stored.attrs && !('attrs' in piece && piece.attrs);
  const said = titledAs(piece, stored);
  return saidWhole(emptied ? ({ ...said, attrs: {} } as Piece) : said);
}

/** The items that can stay where they are when `order` (positions in the old order) becomes the new order. */
export function staying(order: number[]): Set<number> {
  const before: number[] = [];
  const ends: number[] = [];
  order.forEach((value, i) => {
    let at = ends.findIndex((e) => order[e] >= value);
    if (at < 0) at = ends.length;
    before[i] = at ? ends[at - 1] : -1;
    ends[at] = i;
  });
  const keep = new Set<number>();
  for (let i = ends.length ? ends[ends.length - 1] : -1; i >= 0; i = before[i]) keep.add(order[i]);
  return keep;
}

export interface Batch {
  ops: EditOp[];
  /**
   * The block each operation is about, in the form it had when the call was made up. What is kept of a sent piece is
   * compared with blocks by this form: a piece read back from what was sent need not equal it.
   */
  of: { key: string; same: string }[];
  /** The block of each new piece, in the order the service names them: new columns, then what stands in them. */
  inserted: { key: string; same: string }[];
}

/** How many new pieces an operation makes. */
export const madeBy = (op: EditOp) => (op.op !== 'insert' ? 0 : 1 + (op.piece.kind === 'columns' ? (op.piece.parts?.flat().length ?? 0) : 0));

/** Where a piece goes: under another, or at the start of the item or of a column. */
type To = { after: string; parent?: string; column?: number };

/** Which list a piece stands in: the item's own, or one column of it. */
const listOf = (parent: string | undefined, column: number | undefined) => (parent ? `${parent}:${column}` : '');

/** `paused`: the blocks a person still has to choose a version of; they are left as stored. */
export function changes(stored: Held[], blocks: Placed[], paused: ReadonlySet<string>): Batch {
  const at = new Map(stored.map((h, i) => [h.id, i]));
  const pausedIds = new Set(blocks.filter((b) => paused.has(b.key)).map((b) => b.id));
  // A blank line is there to type in: one that was stored with words is a piece the person emptied.
  const kept = blocks.filter((b) => b.id !== null && at.has(b.id) && (!b.blank || paused.has(b.key) || b.same === stored[at.get(b.id)!].same));
  const keptIds = new Set(kept.map((b) => b.id));
  const idOf = new Map(blocks.map((b) => [b.key, b.id]));
  /** The list a block stands in now; null in columns that are not stored yet. */
  const standing = (b: Placed) => {
    if (b.parent === undefined) return '';
    const parent = idOf.get(b.parent);
    return parent ? listOf(parent, b.column) : null;
  };

  // In each list, the pieces that stayed in it and need no move.
  const lists = new Map<string, number[]>();
  for (const b of kept) {
    const i = at.get(b.id!)!;
    const list = standing(b);
    if (list === null || list !== listOf(stored[i].parent, stored[i].column)) continue;
    if (!lists.has(list)) lists.set(list, []);
    lists.get(list)!.push(i);
  }
  const stay = new Set([...lists.values()].flatMap((order) => [...staying(order)]));

  const gone = new Set(stored.filter((h) => !keptIds.has(h.id) && !pausedIds.has(h.id)).map((h) => h.id));
  // Removing columns removes what stands in them.
  const deletes: EditOp[] = stored.filter((h) => gone.has(h.id) && !(h.parent && gone.has(h.parent))).map((h) => ({ op: 'delete', id: h.id }));
  /** A piece taken out of columns that are removed is moved first, or it would go with them. */
  const rescues: EditOp[] = [];
  const moves: EditOp[] = [];
  const replaces: EditOp[] = [];
  /** `beside`: the moves of stored pieces into new columns, which follow the insert that makes them. */
  const inserts: { to: string; where: To; block: Placed; inside: Placed[]; piece: Piece; ref?: string; beside: EditOp[] }[] = [];
  /** The stored piece above, in each list. */
  const above = new Map<string, string>();
  const rewrite = (b: Placed) => {
    const held = stored[at.get(b.id!)!];
    if (b.same === held.same || paused.has(b.key)) return;
    replaces.push({ op: 'replace', id: b.id!, piece: sentOver(b.piece, held.piece) });
  };
  /** In a column the stored columns lack, while their widths wait for the person: the service would refuse it. */
  const waiting = (b: Placed) => {
    if (b.parent === undefined || !paused.has(b.parent)) return false;
    const held = stored[at.get(idOf.get(b.parent) ?? '') ?? -1]?.piece;
    return held?.kind === 'columns' && b.column! >= (held.attrs?.widths?.length ?? 0);
  };
  for (const b of blocks) {
    const list = standing(b);
    // What stands in new columns is sent with them.
    if (list === null || waiting(b)) continue;
    const previous = above.get(list);
    const where: To = previous ? { after: previous } : list ? { after: 'start', parent: idOf.get(b.parent!)!, column: b.column } : { after: 'start' };
    if (b.id !== null && keptIds.has(b.id)) {
      if (!stay.has(at.get(b.id)!)) (stored[at.get(b.id)!].parent && gone.has(stored[at.get(b.id)!].parent!) ? rescues : moves).push({ op: 'move', id: b.id, ...where });
      rewrite(b);
      above.set(list, b.id);
    } else if (!b.blank && !paused.has(b.key) && b.piece.kind !== undefined && !untitled(b.piece)) {
      let piece = b.piece;
      let inside: Placed[] = [];
      let ref: string | undefined;
      const beside: EditOp[] = [];
      if (piece.kind === 'columns') {
        const held = blocks.filter((c) => c.parent === b.key && c.id === null && !c.blank && !paused.has(c.key));
        const parts = (piece.attrs?.widths ?? []).map((_, i) => held.filter((c) => c.column === i));
        inside = parts.flat();
        piece = { ...piece, parts: parts.map((column) => column.map((c) => c.piece)) } as Piece;
        // Stored pieces put into the new columns are moved there by the name the columns have in this call.
        const carried = blocks.filter((c) => c.parent === b.key && c.id !== null && keptIds.has(c.id));
        if (carried.length) ref = `side${inserts.filter((one) => one.ref).length + 1}`;
        const last = new Map<number, string>();
        for (const c of carried) {
          const previous = last.get(c.column!);
          beside.push({ op: 'move', id: c.id!, after: previous ?? 'start', parent: ref, column: c.column });
          last.set(c.column!, c.id!);
          rewrite(c);
        }
      }
      inserts.push({ to: JSON.stringify(where), where, block: b, inside, piece, ref, beside });
    }
  }
  // The id of a new piece is known only after the call, so new pieces in a row all name the stored piece above them, the
  // last one first.
  const rows: (typeof inserts)[] = [];
  for (const one of inserts) {
    const row = rows[rows.length - 1];
    if (row && row[0].to === one.to) row.unshift(one);
    else rows.push([one]);
  }
  const ordered = rows.flat();
  const named = ({ key, same }: Placed) => ({ key, same });
  // A removal may have no block left, and then goes by the stored id.
  const on = (op: EditOp) => {
    const id = (op as { id: string }).id;
    const block = blocks.find((b) => b.id === id);
    return { key: block?.key ?? id, same: block?.same ?? '' };
  };
  // A piece moved into new columns is rewritten after it got there.
  const carried = new Set(ordered.flatMap(({ beside }) => beside.map((o) => (o as { id: string }).id)));
  const later = replaces.filter((o) => carried.has((o as { id: string }).id));
  // Columns that gain one are changed before anything moves into it, and those that lose one after what left it has gone.
  const widening = replaces.filter((o) => {
    const { id, piece } = o as Extract<EditOp, { op: 'replace' }>;
    const held = stored[at.get(id)!].piece;
    return piece.kind === 'columns' && held.kind === 'columns' && (piece.attrs?.widths?.length ?? 0) > (held.attrs?.widths?.length ?? 0);
  });
  const others = [...widening, ...rescues, ...deletes, ...moves, ...replaces.filter((o) => !later.includes(o) && !widening.includes(o))];
  const made = ordered.flatMap(({ where, piece, ref, beside, block }) => [{ op: { op: 'insert', ...where, piece, ...(ref ? { ref } : {}) } as EditOp, of: named(block) }, ...beside.map((op) => ({ op, of: on(op) }))]);
  return {
    ops: [...others, ...made.map((m) => m.op), ...later],
    of: [...others.map(on), ...made.map((m) => m.of), ...later.map(on)],
    inserted: ordered.flatMap(({ block, inside }) => [block, ...inside].map(named)),
  };
}

/** The stored pieces after a save was accepted. `ids` are the new pieces' ids in the order they were made. */
export function applied(stored: Held[], { ops, of, inserted }: Batch, ids: string[]): Held[] {
  let next = [...stored];
  const index = (id: string) => next.findIndex((h) => h.id === id);
  /** Puts a piece, and what stands in it, where `to` says, in the order the service reads them. */
  const put = ([held, ...inside]: Held[], { after, parent, column }: To) => {
    let at = 0;
    let within: Pick<Held, 'parent' | 'column'> = parent ? { parent, column } : {};
    if (after !== 'start') {
      const under = next[index(after)];
      within = under.parent ? { parent: under.parent, column: under.column } : {};
      at = index(after) + 1 + (under.parent ? 0 : next.filter((h) => h.parent === after).length);
    } else if (parent) at = index(parent) + 1 + next.filter((h) => h.parent === parent && h.column! < column!).length;
    const { parent: _was, column: _in, ...bare } = held;
    next.splice(at, 0, { ...bare, ...within }, ...inside);
  };
  let n = 0;
  /** The ids new columns got, by the name this call gave them. */
  const refs = new Map<string, string>();
  for (const [i, op] of ops.entries()) {
    if (op.op === 'delete') next = next.filter((h) => h.id !== op.id && h.parent !== op.id);
    else if (op.op === 'move') {
      const moved = [next[index(op.id)], ...next.filter((h) => h.parent === op.id)];
      next = next.filter((h) => !moved.includes(h));
      // Columns not in the answer are not held, so the piece stays where the next save finds it.
      const parent = op.parent && (refs.get(op.parent) ?? op.parent);
      if (parent && index(parent) < 0) next = [...next, ...moved];
      else put(moved, { ...op, parent });
    } else if (op.op === 'replace') next = next.map((h) => (h.id === op.id ? { ...h, piece: op.piece, same: of[i].same } : h));
    else if (op.op === 'insert') {
      const made = madeBy(op);
      if (ids[n]) {
        if (op.ref) refs.set(op.ref, ids[n]);
        const piece = op.piece.kind === 'columns' ? ({ kind: 'columns', attrs: op.piece.attrs } as Piece) : op.piece;
        const parts = op.piece.kind === 'columns' ? ((op.piece.parts ?? []) as unknown as Piece[][]) : [];
        const inside = parts.flatMap((column, c) => column.map((child) => ({ child, c })));
        put([{ id: ids[n], piece, same: inserted[n].same }, ...inside.map(({ child, c }, k) => ({ id: ids[n + 1 + k], piece: child, same: inserted[n + 1 + k].same, parent: ids[n], column: c }))], op);
      }
      n += made;
    }
  }
  return next;
}
