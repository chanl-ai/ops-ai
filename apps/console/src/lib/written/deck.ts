/**
 * A deck as its page holds it: slides, each a layout with a part in some of its places. What a save sends is the
 * difference between the slides last read and the ones on the page, so an undo, another person's change and typing are
 * all the same thing: a new list of slides.
 */
import type { DeckOp, Layout, Piece, SlidePiece, Slot, StoredSlide, WrittenItem } from '../types/written.ts';
import { sentOver, staying } from './ops.ts';
import { linesOf } from './pieces.ts';

export interface DeckSlide {
  /** Lasts as long as the page is open, also once the slide is stored and has an id. */
  key: string;
  layout: string;
  /** What stands in each place, by the place's name. */
  parts: Record<string, Piece>;
  notes: string;
  /** What found no place in the layout. The slide is shown and not changed until another layout holds it all. */
  left?: Piece[];
}

/** A slide as it was last read. */
export interface HeldSlide extends DeckSlide {
  id: string;
  /** The stored id of what stands in each place. */
  ids: Record<string, string>;
  /** Its parts named no places, or its layout is not known, so a change is sent as the whole slide. */
  loose?: boolean;
}

/** How long a slide's notes may be, as files-service limits them. */
export const NOTES_LIMIT = 2000;

// ── what a layout takes ──

const COUNTED = ['items', 'rows', 'columns', 'categories', 'series'] as const;
const sizeOf = (part: Piece, what: (typeof COUNTED)[number]): number => {
  const held = (part as unknown as Record<string, unknown>)[what];
  return Array.isArray(held) ? held.length : 0;
};

/** Why a part may not stand in a place, as the service judges it (`ops_document_model.slides`), in a person's words. */
export function over(slot: Slot, part: Piece): string | null {
  if (!slot.kinds.includes(part.kind)) return 'has no place here';
  for (const what of COUNTED) {
    const most = slot[what];
    if (most != null && sizeOf(part, what) > most) return `at most ${most} ${what}`;
  }
  return null;
}

/** What stops a slide from being stored, or null. */
export function wrongWith(slide: DeckSlide, layouts: Layout[]): string | null {
  const layout = layouts.find((l) => l.id === slide.layout);
  if (!layout) return 'its layout is not known';
  if (slide.notes.length > NOTES_LIMIT) return `the notes are longer than ${NOTES_LIMIT} characters`;
  for (const slot of layout.slots) {
    const why = slide.parts[slot.id] && over(slot, slide.parts[slot.id]);
    if (why) return why;
  }
  return null;
}

/** A part that shows nothing: a place emptied of its words holds no part. */
export const isBlank = (part: Piece): boolean => (part.kind === 'text' || part.kind === 'heading' ? !part.text.trim() : part.kind === 'list' ? part.items.every((i) => !i.trim()) : false);

/**
 * Parts put into a layout's places: each in the place of its own name where that takes it, otherwise in the first free
 * one that does. A second heading becomes text.
 */
export function placed(parts: [string | null | undefined, Piece][], layout: Layout): { parts: Record<string, Piece>; left: Piece[] } {
  const out: Record<string, Piece> = {};
  const wait: Piece[] = [];
  const free = (part: Piece) => layout.slots.find((s) => !out[s.id] && !over(s, part));
  for (const [name, part] of parts) {
    const slot = layout.slots.find((s) => s.id === name);
    if (slot && !out[slot.id] && !over(slot, part)) out[slot.id] = part;
    else wait.push(part);
  }
  const left = wait.filter((part) => {
    const forms: Piece[] = part.kind === 'heading' ? [part, { kind: 'text', text: part.text }] : [part];
    for (const form of forms) {
      const slot = free(form);
      if (slot) return void (out[slot.id] = form);
    }
    return true;
  });
  return { parts: out, left };
}

/** The slide in another layout, or null where that layout has no place for all it holds. */
export function withLayout(slide: DeckSlide, layout: Layout): DeckSlide | null {
  const all: [string | null, Piece][] = [...Object.entries(slide.parts).filter(([, part]) => !isBlank(part)), ...(slide.left ?? []).map((part): [null, Piece] => [null, part])];
  const { parts, left } = placed(all, layout);
  if (left.length) return null;
  return { key: slide.key, notes: slide.notes, layout: layout.id, parts };
}

// ── reading ──

/** Two values are the same whatever order their fields are in, and whether an unset one is null or missing. */
const said = (value: unknown): string =>
  JSON.stringify(value, (_key, held: unknown) => {
    if (!held || typeof held !== 'object' || Array.isArray(held)) return held;
    const fields = Object.entries(held).filter(([, v]) => v != null);
    return Object.fromEntries(fields.sort(([a], [b]) => (a < b ? -1 : 1)));
  });
/** A place emptied of its words and one that never held a part are the same. */
export const samePart = (a: Piece | undefined, b: Piece | undefined): boolean => {
  if (a === b) return true;
  const [x, y] = [a && !isBlank(a) ? a : null, b && !isBlank(b) ? b : null];
  return x && y ? said(x) === said(y) : x === y;
};
export const sameSlide = (a: DeckSlide, b: DeckSlide): boolean => {
  if (a === b) return true;
  const slots = new Set([...Object.keys(a.parts), ...Object.keys(b.parts)]);
  return a.layout === b.layout && a.notes === b.notes && [...slots].every((s) => samePart(a.parts[s], b.parts[s])) && said(a.left ?? []) === said(b.left ?? []);
};

/** The slides of a deck as read. `keys` holds the key a stored slide already has on the page. */
export function slidesOf(item: Pick<WrittenItem, 'pieces'>, layouts: Layout[], keys: ReadonlyMap<string, string> = new Map()): HeldSlide[] {
  return (item.pieces as unknown as StoredSlide[])
    .filter((p) => p.kind === 'slide')
    .map((slide) => {
      const ids: Record<string, string> = {};
      const parts: [string | null | undefined, Piece][] = [];
      for (const { id, slot, origin: _from, ...part } of slide.elements as (StoredSlide['elements'][number] & { origin?: unknown })[]) {
        if (slot) ids[slot] = id;
        parts.push([slot, part as Piece]);
      }
      const known = layouts.find((l) => l.id === slide.layout);
      const into = known ?? layouts.find((l) => !placed(parts, l).left.length) ?? layouts.find((l) => l.id === 'message') ?? layouts[0];
      const set = into ? placed(parts, into) : { parts: {}, left: parts.map(([, part]) => part) };
      const loose = !known || parts.some(([slot]) => !slot || !set.parts[slot]);
      return { key: keys.get(slide.id) ?? slide.id, id: slide.id, ids: loose ? {} : ids, layout: into?.id ?? slide.layout, parts: set.parts, notes: slide.notes ?? '', ...(set.left.length ? { left: set.left } : {}), ...(loose ? { loose } : {}) };
    });
}

/** The one line a slide goes by in the list: its title, or its first words. */
export function titleOf(slide: DeckSlide): string {
  const first = [slide.parts.title, ...Object.values(slide.parts)].find((p) => p && !isBlank(p) && 'text' in p);
  return first ? (linesOf(first)[0] ?? '') : '';
}

/** A second line under it: what else the slide says or shows. */
export function lineOf(slide: DeckSlide): string {
  const [, next] = Object.entries(slide.parts).find(([slot, part]) => slot !== 'title' && !isBlank(part) && part.kind !== 'image') ?? [];
  return next ? (linesOf(next)[0] ?? '').trim() : '';
}

// ── saving ──

/** The slide as a call names it. Parts that were stored in the same place keep their ids. */
function pieceFor(slide: DeckSlide, ids: Record<string, string> = {}): SlidePiece {
  const elements = Object.entries(slide.parts).filter(([, part]) => !isBlank(part)).map(([slot, part]) => ({ ...part, slot, ...(ids[slot] ? { id: ids[slot] } : {}) }));
  return { kind: 'slide', layout: slide.layout, elements };
}

/** What changed inside one stored slide. */
function inside(was: HeldSlide, now: DeckSlide): DeckOp[] {
  const notes: DeckOp[] = was.notes === now.notes ? [] : [{ op: 'set', id: was.id, notes: now.notes }];
  const filled = (s: DeckSlide) => Object.keys(s.parts).filter((slot) => !isBlank(s.parts[slot])).sort().join();
  const moved = Object.keys(now.parts).filter((slot) => !samePart(was.parts[slot], now.parts[slot]));
  const same = was.layout === now.layout && filled(was) === filled(now);
  if (same && !moved.length) return notes;
  if (was.loose || !same || !moved.every((slot) => was.ids[slot])) return [{ op: 'replace', id: was.id, piece: pieceFor(now, was.ids) }, ...notes];
  return [...moved.map((slot): DeckOp => ({ op: 'replace', id: was.ids[slot], piece: { ...sentOver(now.parts[slot], was.parts[slot]), slot } as Piece })), ...notes];
}

/** The operations that turn the stored slides into the ones on the page. New slides are stored in the page's order. */
export function changesOf(base: HeldSlide[], now: DeckSlide[]): DeckOp[] {
  const was = new Map(base.map((s, at) => [s.key, { slide: s, at }]));
  const kept = now.filter((s) => was.has(s.key));
  const stay = staying(kept.map((s) => was.get(s.key)!.at));
  const edits: DeckOp[] = [];
  const moves: DeckOp[] = [];
  const adds: DeckOp[] = [];
  let above = 'start';
  /** New slides that follow one another all name the same stored slide, so the last of them is sent first. */
  let run: DeckOp[] = [];
  const close = () => {
    adds.push(...run.reverse());
    run = [];
  };
  for (const slide of now) {
    const held = was.get(slide.key);
    if (!held) {
      run.push({ op: 'insert', after: above, piece: { ...pieceFor(slide), ...(slide.notes ? { notes: slide.notes } : {}) } });
      continue;
    }
    close();
    edits.push(...inside(held.slide, slide));
    if (!stay.has(held.at)) moves.push({ op: 'move', id: held.slide.id, after: above });
    above = held.slide.id;
  }
  close();
  const here = new Set(now.map((s) => s.key));
  const gone = base.filter((s) => !here.has(s.key)).map((s): DeckOp => ({ op: 'delete', id: s.id }));
  return [...edits, ...moves, ...adds, ...gone];
}

/** The stored id of each new slide, by its key. `ids` are all the deck's slides after the save, `others` not ours. */
export function newIds(base: HeldSlide[], sent: DeckSlide[], ids: string[], others: string[]): Map<string, string> {
  const stored = new Set([...base.map((s) => s.id), ...others]);
  const made = ids.filter((id) => !stored.has(id));
  const had = new Set(base.map((s) => s.key));
  return new Map(sent.filter((s) => !had.has(s.key)).flatMap((s, i) => (made[i] ? [[made[i], s.key]] : [])));
}

// ── two versions of the same deck ──

/** A slide both sides changed in the same place: the page keeps `mine`, and the person chooses. */
export interface DeckClash {
  key: string;
  theirs: DeckSlide;
}

function mergedSlide(base: DeckSlide, mine: DeckSlide, theirs: DeckSlide): { slide: DeckSlide; clash: boolean } {
  // What is on the page stays where both say the same, so an open editor is not filled again.
  if (sameSlide(mine, theirs)) return { slide: mine, clash: false };
  if (sameSlide(mine, base)) return { slide: { ...theirs, key: mine.key }, clash: false };
  if (sameSlide(theirs, base)) return { slide: mine, clash: false };
  // Places mean something else in another layout, so only notes can be joined over a change of one.
  if (mine.layout !== base.layout || theirs.layout !== base.layout || mine.left || theirs.left) return { slide: mine, clash: true };
  let clash = false;
  const one = <T>(was: T, my: T, their: T, same: (a: T, b: T) => boolean): T => {
    if (same(my, their)) return my;
    if (same(my, was)) return their;
    if (!same(their, was)) clash = true;
    return my;
  };
  const parts: Record<string, Piece> = {};
  for (const slot of new Set([...Object.keys(mine.parts), ...Object.keys(theirs.parts), ...Object.keys(base.parts)])) {
    const part = one(base.parts[slot] as Piece | undefined, mine.parts[slot], theirs.parts[slot], samePart);
    if (part) parts[slot] = part;
  }
  const notes = one(base.notes, mine.notes, theirs.notes, (a, b) => a === b);
  return { slide: { key: mine.key, layout: mine.layout, parts, notes }, clash };
}

/**
 * The page's slides with what `theirs` changed since `base`. A slide one side deleted and the other changed stays, so no
 * words are lost. An undo is the same: from after the change, back to before it.
 */
export function merged(base: DeckSlide[], mine: DeckSlide[], theirs: DeckSlide[]): { slides: DeckSlide[]; clashes: DeckClash[] } {
  const by = (slides: DeckSlide[]) => new Map(slides.map((s) => [s.key, s]));
  const [was, my, their] = [by(base), by(mine), by(theirs)];
  const clashes: DeckClash[] = [];
  const out = new Map<string, DeckSlide>();
  for (const key of new Set([...my.keys(), ...their.keys()])) {
    const [b, m, t] = [was.get(key), my.get(key), their.get(key)];
    if (m && t) {
      const { slide, clash } = b ? mergedSlide(b, m, t) : { slide: m, clash: false };
      out.set(key, slide);
      if (clash) clashes.push({ key, theirs: t });
    } else {
      const only = (m ?? t)!;
      if (!b || !sameSlide(only, b)) out.set(key, only);
    }
  }
  // The side that moved slides gives the order; what only the other has follows the slide it follows there.
  const shared = (slides: DeckSlide[], other: Map<string, DeckSlide>) => slides.filter((s) => was.has(s.key) && other.has(s.key)).map((s) => s.key).join();
  const iMoved = shared(mine, was) !== shared(base, my);
  const [lead, rest] = iMoved ? [mine, theirs] : [theirs, mine];
  const order = lead.map((s) => s.key);
  rest.forEach((slide, i) => {
    if (order.includes(slide.key)) return;
    const above = rest.slice(0, i).reverse().find((s) => order.includes(s.key));
    order.splice(above ? order.indexOf(above.key) + 1 : 0, 0, slide.key);
  });
  return { slides: order.flatMap((key) => out.get(key) ?? []), clashes };
}
