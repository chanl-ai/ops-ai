/**
 * A newer version of a document brought into the open page: what changed elsewhere appears, what the person changed
 * stays, and a piece both changed is left to them.
 */
import type { Node as PmNode, ResolvedPos } from '@tiptap/pm/model';
import { TextSelection, type EditorState, type Transaction } from '@tiptap/pm/state';

import type { StoredPiece } from '../types/written.ts';
import { staying, storedOf, type Held, type Placed } from './ops.ts';
import { blankKey, blockOf, blocksOf } from './pieces.ts';
import { eachBlock, type Within } from './walk.ts';

/** A piece changed here and elsewhere. The page keeps this person's; `theirs` is null when the piece was deleted. */
export interface Conflict {
  key: string;
  theirs: StoredPiece | null;
}

export interface Incoming {
  replace: Map<string, Held>;
  remove: Set<string>;
  /** Every block that stays, in its place: one on the page by its key, or a piece added elsewhere. */
  order: (string | Held)[];
  conflicts: Map<string, Conflict>;
  /** A piece this person deleted came back, because it was changed elsewhere since. */
  restored: boolean;
  /**
   * The entries of `order` that stand in columns, by key or id, with the key of their columns. Left out, a block stays
   * where it stands.
   */
  within?: Map<string, Within>;
}

const theirs = storedOf;

/**
 * Where each entry stands: a block of this page where it is, unless it was moved elsewhere and not here; a piece added
 * elsewhere where the service has it.
 */
function placesIn(order: (string | Held)[], blocks: Placed[], was: Map<string, Held>, now: Map<string, Held>): Map<string, Within> {
  const byKey = new Map(blocks.map((b) => [b.key, b]));
  const keyOf = new Map(blocks.filter((b) => b.id !== null).map((b) => [b.id!, b.key]));
  const idOf = new Map(blocks.map((b) => [b.key, b.id ?? b.key]));
  const stored = (h: Held | undefined) => (h?.parent ? { parent: keyOf.get(h.parent) ?? h.parent, column: h.column! } : undefined);
  const out = new Map<string, Within>();
  for (const one of order) {
    if (typeof one !== 'string') {
      const place = stored(one);
      if (place) out.set(one.id, place);
      continue;
    }
    const b = byKey.get(one)!;
    const mine = b.parent !== undefined ? { parent: b.parent, column: b.column! } : undefined;
    const before = b.id === null ? undefined : was.get(b.id);
    const after = b.id === null ? undefined : now.get(b.id);
    const moved = !before || (mine ? idOf.get(mine.parent) : undefined) !== before.parent || mine?.column !== before.column;
    const place = !after || moved ? mine : stored(after);
    if (place) out.set(one, place);
  }
  return out;
}

/**
 * The stored pieces that are not on the page and have to be: those added elsewhere, and those deleted here that were
 * changed or moved since. A part cannot stand without its columns, so columns deleted here come back for one that needs
 * them, and columns that come back bring every part they have.
 */
function broughtBack(remote: Held[], was: Map<string, Held>, here: ReadonlyMap<string, Placed>): Set<string> {
  const moved = (h: Held) => !!was.get(h.id) && (was.get(h.id)!.parent !== h.parent || was.get(h.id)!.column !== h.column);
  const back = new Set(remote.filter((h) => !here.has(h.id) && (was.get(h.id)?.same !== h.same || moved(h))).map((h) => h.id));
  for (const h of remote) if (h.parent && !here.has(h.parent) && (back.has(h.id) || moved(h))) back.add(h.parent);
  for (const h of remote) if (h.parent && back.has(h.parent) && !here.has(h.id)) back.add(h.id);
  return back;
}

export function incoming(stored: Held[], remote: Held[], blocks: Placed[], open: ReadonlyMap<string, Conflict>): Incoming {
  const was = new Map(stored.map((h) => [h.id, h]));
  const now = new Map(remote.map((h) => [h.id, h]));
  const here = new Map(blocks.filter((b) => b.id !== null).map((b) => [b.id!, b]));
  const out: Incoming = { replace: new Map(), remove: new Set(), order: [], conflicts: new Map(), restored: false };

  for (const b of blocks) {
    const before = b.id === null ? undefined : was.get(b.id);
    const after = b.id === null ? undefined : now.get(b.id);
    if (open.has(b.key)) {
      if (b.same !== after?.same) out.conflicts.set(b.key, { key: b.key, theirs: after ? theirs(after) : null });
    } else if (before && !after) {
      if (b.same === before.same) out.remove.add(b.key);
      else if (!b.blank) out.conflicts.set(b.key, { key: b.key, theirs: null });
    } else if (before && after && after.same !== before.same && b.same !== after.same) {
      if (b.same === before.same) out.replace.set(b.key, after);
      else out.conflicts.set(b.key, { key: b.key, theirs: theirs(after) });
    }
  }

  // Columns removed elsewhere stay while something in them does, and then with all their parts: keeping one's own keeps
  // the whole of them, as columns deleted here come back whole.
  for (const b of blocks) {
    if (b.parent === undefined || out.remove.has(b.key) || b.blank || !out.remove.delete(b.parent)) continue;
    out.conflicts.set(b.parent, { key: b.parent, theirs: null });
    for (const part of blocks) if (part.parent === b.parent) out.remove.delete(part.key);
  }

  const left = blocks.filter((b) => !out.remove.has(b.key));
  const shared = left.filter((b) => b.id !== null && was.has(b.id) && now.has(b.id));
  const orderIn = (list: Held[]) => list.filter((h) => shared.some((b) => b.id === h.id)).map((h) => h.id);
  const mine = shared.map((b) => b.id!);
  // This person's own order stands once they moved something; otherwise the newer order does.
  const next = mine.join('\n') === orderIn(stored).join('\n') ? orderIn(remote) : mine;
  // A block that is only here stays under the block it was under.
  const under = new Map<string, string[]>([['', []]]);
  let above = '';
  for (const b of left) {
    if (shared.includes(b)) under.set((above = b.id!), []);
    else under.get(above)!.push(b.key);
  }
  out.order = [...under.get('')!, ...next.flatMap((id) => [here.get(id)!.key, ...under.get(id)!])];

  const back = broughtBack(remote, was, here);
  remote.forEach((h, i) => {
    if (!back.has(h.id)) return;
    if (was.has(h.id)) out.restored = true;
    let at = 0;
    for (let p = i - 1; p >= 0 && !at; p--) {
      const key = here.get(remote[p].id)?.key;
      at = out.order.findIndex((o) => (typeof o === 'string' ? o === key : o.id === remote[p].id)) + 1;
    }
    out.order.splice(at, 0, h);
  });
  out.within = placesIn(out.order, blocks, was, now);
  keepColumns(out, blocks, now);
  return out;
}

/**
 * A part that holds words never loses its column unasked. Words written elsewhere bring their column back; words here
 * keep it, and the person chooses.
 */
function keepColumns(out: Incoming, blocks: Placed[], now: Map<string, Held>): void {
  const byKey = new Map(blocks.map((b) => [b.key, b]));
  const count = (piece: Placed['piece']) => (piece.kind === 'columns' ? (piece.attrs?.widths?.length ?? 0) : 0);
  for (const c of blocks) {
    if (c.piece.kind !== 'columns') continue;
    const next = out.replace.get(c.key);
    const stay = count(next?.piece ?? c.piece);
    const beyond = out.order.filter((one) => {
      const place = out.within!.get(typeof one === 'string' ? one : one.id);
      return place?.parent === c.key && place.column >= stay && !(typeof one === 'string' && byKey.get(one)!.blank);
    });
    if (!beyond.length) continue;
    const saved = c.id === null ? undefined : now.get(c.id);
    if (saved && beyond.some((one) => typeof one !== 'string')) {
      out.replace.set(c.key, saved);
      out.conflicts.delete(c.key);
      out.restored = true;
    } else if (next) {
      out.replace.delete(c.key);
      out.conflicts.set(c.key, { key: c.key, theirs: theirs(next) });
    }
  }
}

/** What choosing theirs would take off the page besides the part itself; null when nothing that holds words. */
export function goesWithTheirs(doc: PmNode, { key, theirs: saved }: Conflict): string | null {
  const stay = saved?.kind === 'columns' ? (saved.attrs?.widths?.length ?? 0) : 0;
  const lost = [...new Set(blocksOf(doc).flatMap((b) => (b.parent === key && !b.blank && b.column! >= stay ? [b.column!] : [])))];
  if (!lost.length) return null;
  if (!saved) return 'Use theirs removes these columns and the words in them.';
  return lost.length === 1 ? `Use theirs removes the ${['first', 'second', 'third'][lost[0]!]} column and the words in it.` : 'Use theirs removes two columns and the words in them.';
}

/** The key of the innermost block the position is in, and how far into it. */
function held($pos: ResolvedPos): { key: string; from: number } | null {
  for (let depth = $pos.depth; depth > 0; depth--) {
    const key = $pos.node(depth).attrs.key as string | undefined;
    if (key) return { key, from: $pos.pos - $pos.before(depth) };
  }
  return null;
}

/**
 * A document with columns: the whole of it is built anew from the blocks it has and what came in, and the top blocks
 * that differ are put in. The cursor goes back to where it was in its block.
 */
function rebuilt(state: EditorState, tr: Transaction, change: Incoming, node: (h: Held, key: string) => PmNode): Transaction {
  const { schema } = state;
  const here = new Map<string, PmNode>();
  const places = new Map<string, Within>();
  eachBlock(tr.doc, (n, _pos, within) => {
    here.set(n.attrs.key as string, n);
    if (within) places.set(n.attrs.key as string, within);
  });
  const top: PmNode[] = [];
  const inside = new Map<string, PmNode[][]>();
  for (const one of change.order) {
    const key = typeof one === 'string' ? one : one.id;
    const block = typeof one === 'string' ? here.get(one)! : node(one, one.id);
    const place = change.within ? change.within.get(key) : places.get(key);
    if (!place) top.push(block);
    else {
      if (!inside.has(place.parent)) inside.set(place.parent, []);
      (inside.get(place.parent)![place.column] ??= []).push(block);
    }
  }
  const blocks = top.map((block) => {
    if (block.type.name !== 'columns') return block;
    const key = block.attrs.key as string;
    const columns = (block.attrs.widths as number[]).map((_, i) => {
      let parts = inside.get(key)?.[i] ?? [];
      // A column's own empty line goes once something came to stand in it.
      if (parts.length > 1) parts = parts.filter((p) => !(String(p.attrs.key).startsWith(blankKey) && !p.content.size));
      if (!parts.length) parts = [schema.nodes.paragraph.create({ key: `${blankKey}${key}-${i}` })];
      return schema.nodes.column.create(null, parts);
    });
    return block.type.create(block.attrs, columns);
  });
  if (!blocks.length) blocks.push(schema.nodes.paragraph.create());

  const old = Array.from({ length: tr.doc.childCount }, (_, i) => tr.doc.child(i));
  let first = 0;
  while (first < old.length && first < blocks.length && old[first].eq(blocks[first])) first++;
  let last = 0;
  while (last < old.length - first && last < blocks.length - first && old[old.length - 1 - last].eq(blocks[blocks.length - 1 - last])) last++;
  if (first === old.length && first === blocks.length) return tr;
  const size = (list: PmNode[]) => list.reduce((sum, n) => sum + n.nodeSize, 0);
  const from = size(old.slice(0, first));
  const anchor = held(state.selection.$anchor);
  const head = held(state.selection.$head);
  tr.replaceWith(from, from + size(old.slice(first, old.length - last)), blocks.slice(first, blocks.length - last));
  const back = (to: { key: string; from: number } | null) => {
    let pos: number | null = null;
    eachBlock(tr.doc, (n, at) => {
      if (to && n.attrs.key === to.key) pos = at + Math.min(to.from, n.nodeSize - 1);
    });
    return pos === null ? null : tr.doc.resolve(pos);
  };
  const [a, h] = [back(anchor), back(head)];
  if (a && h) tr.setSelection(TextSelection.between(a, h));
  return tr;
}

/** The transaction that shows it. It is no step to undo, and it leaves the cursor in the words it is in. */
export function shown(state: EditorState, change: Incoming): Transaction {
  const { schema } = state;
  const tr = state.tr.setMeta('addToHistory', false).setMeta('fromElsewhere', true);
  const node = (h: Held, key: string) => schema.nodeFromJSON(blockOf(h.piece, key));
  const find = (key: string) => {
    let found: { pos: number; end: number } | null = null;
    eachBlock(tr.doc, (n, pos) => {
      if (n.attrs.key === key) found = { pos, end: pos + n.nodeSize };
    });
    return found as { pos: number; end: number } | null;
  };

  for (const [key, held] of change.replace) {
    const at = find(key)!;
    const old = tr.doc.nodeAt(at.pos)!;
    const next = node(held, key);
    // What stands in columns is brought in part by part; theirs has only the widths, which may also take a column.
    if (next.type.name === 'columns' && old.type === next.type) {
      tr.setNodeMarkup(at.pos, undefined, next.attrs);
      continue;
    }
    if (old.type === next.type && !old.isAtom) {
      const start = old.content.findDiffStart(next.content);
      if (start !== null) {
        let { a, b } = old.content.findDiffEnd(next.content)!;
        const overlap = start - Math.min(a, b);
        if (overlap > 0) [a, b] = [a + overlap, b + overlap];
        tr.replace(at.pos + 1 + start, at.pos + 1 + a, next.slice(start, b));
      }
      if (!old.hasMarkup(next.type, next.attrs, next.marks)) tr.setNodeMarkup(at.pos, undefined, next.attrs);
    }
    const now = find(key);
    if (!now || !tr.doc.nodeAt(now.pos)!.eq(next)) tr.replaceWith(now?.pos ?? at.pos, now?.end ?? at.end, next);
  }

  let columned = !!change.within?.size;
  state.doc.forEach((n) => void (columned ||= n.type.name === 'columns'));
  if (columned) return rebuilt(state, tr, change, node);

  const { $anchor, $head } = state.selection;
  const within =$anchor.depth && $head.depth && $anchor.before(1) === $head.before(1) ? { key: $anchor.node(1).attrs.key as string, from: $anchor.pos - $anchor.before(1), to: $head.pos - $head.before(1) } : null;
  const place = new Map<string, number>();
  state.doc.forEach((n, _pos, i) => place.set(n.attrs.key as string, i));
  const stay = staying(change.order.flatMap((o) => (typeof o === 'string' ? [place.get(o)!] : [])));
  let end = 0;
  for (const one of change.order) {
    const key = typeof one === 'string' ? one : one.id;
    if (typeof one !== 'string') tr.insert(end, node(one, key));
    else if (!stay.has(place.get(one)!)) {
      const old = find(one)!;
      const moved = tr.doc.nodeAt(old.pos)!;
      tr.insert(end, moved);
      const from = old.pos >= end ? old.pos + moved.nodeSize : old.pos;
      tr.delete(from, from + moved.nodeSize);
      if (within?.key === one) {
        const pos = find(one)!.pos;
        tr.setSelection(TextSelection.between(tr.doc.resolve(pos + within.from), tr.doc.resolve(pos + within.to)));
      }
    }
    end = find(key)!.end;
  }

  for (const key of change.remove) {
    const at = find(key)!;
    if (tr.doc.childCount === 1) tr.replaceWith(at.pos, at.end, schema.nodes.paragraph.create());
    else tr.delete(at.pos, at.end);
  }
  return tr;
}
