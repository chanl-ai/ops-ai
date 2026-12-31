/**
 * What a stored piece holds that the editor does not change: settings such as a table's total row, what is left to
 * confirm, and any field added later. It rides on the block, so it comes back as it was through typing, a save, a copy
 * and an undo.
 */
import type { Piece } from '../types/written.ts';

/** The fields the editor itself writes, by kind. A chart's settings are its own to merge (chart-data.ts). */
const EDITED: Record<string, string[]> = {
  heading: ['level', 'text'],
  text: ['text'],
  list: ['ordered', 'items'],
  table: ['columns', 'rows', 'title', 'sourceNote'],
  chart: ['type', 'categories', 'series', 'target', 'attrs', 'title', 'unit', 'sourceNote'],
  image: ['fileId', 'alt'],
  pageBreak: [],
  figures: ['items'],
  facts: ['rows'],
  signature: ['parties'],
  columns: ['attrs', 'parts'],
  cover: ['title', 'label', 'subtitle', 'figures', 'facts', 'pictureFileId', 'logoFileId'],
};

/** Held whatever kind the block is turned into; the rest belongs to its kind alone. */
const ANY_KIND = ['toConfirm'];
/**
 * Not carried: the id is the block's own key, only the service says where a copy came from, and where a part stands in
 * columns, or on a slide, is where its block stands on the page.
 */
const NEVER = ['kind', 'id', 'origin', 'parent', 'column', 'slot'];

export type Kept = { kind: string } & Record<string, unknown>;

export function keptOf(piece: Piece): Kept | null {
  const edited = EDITED[piece.kind];
  if (!edited) return null;
  const rest = Object.entries(piece)
    .filter(([name]) => !NEVER.includes(name) && !edited.includes(name))
    .map(([name, value]) => [name, name === 'attrs' ? set(value) : value] as const)
    .filter(([, value]) => value != null);
  return rest.length ? { ...Object.fromEntries(rest), kind: piece.kind } : null;
}

/** The settings that are set, or null: the service stores "none" and "every one unset" alike. */
function set(attrs: unknown): object | null {
  const entries = Object.entries((attrs as object | null) ?? {}).filter(([, value]) => value != null);
  return entries.length ? Object.fromEntries(entries) : null;
}

/** The piece the editor built, with what was kept put back. */
export function withKept(built: Piece, kept: Kept | null): Piece {
  if (!kept) return built;
  const { kind, ...rest } = kept;
  const carried = kind === built.kind ? rest : Object.fromEntries(Object.entries(rest).filter(([name]) => ANY_KIND.includes(name)));
  return { ...carried, ...built } as Piece;
}

/**
 * A setting with one entry for each column goes once the number of columns changed: it can no longer say which entry is
 * whose.
 */
export function fitColumns(piece: Piece): Piece {
  if (piece.kind !== 'table' || !piece.attrs) return piece;
  const attrs = Object.fromEntries(Object.entries(piece.attrs).filter(([name, value]) => !(['columnWidths', 'align'].includes(name) && Array.isArray(value) && value.length !== piece.columns.length)));
  // With none left there are no settings at all, which is how a stored piece with none reads back.
  const { attrs: _all, ...rest } = piece;
  return (Object.keys(attrs).length ? { ...rest, attrs } : rest) as Piece;
}
