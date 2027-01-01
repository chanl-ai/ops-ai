/**
 * What is left to fill in, as the service answers it (`toFill`), and where on the page one of those things stands.
 * The page never counts: it shows `count` and lists `items` in the order they came.
 */
import type { StoredPiece } from '../types/written.ts';
import { seen } from './places.ts';

export type ToFillItem =
  | { kind: 'fact'; name: string; words: string; pieceId?: string }
  | { kind: 'place'; words: string; pieceId: string }
  | { kind: 'figures'; words: string; pieceId: string }
  | { kind: 'note'; words?: string; pieceIds: string[] };

export interface ToFill {
  count: number;
  items: ToFillItem[];
}

/**
 * One spot on the page. A table counts once in `toFill` and gives one stop for each cell still open, `cell` counting
 * them from 0 and `of` saying how many are open; every other item gives one stop.
 */
export type Stop = ToFillItem & { cell?: number; of?: number };

/** The words of each cell of a table that is still open, in reading order, the column names first. */
export function openCells(columns: string[], rows: string[][], entries: string[]): { at: number; words: string }[] {
  return [...columns, ...rows.flat()].flatMap((cell, at) => {
    const text = seen(cell);
    const found = entries.map((words) => ({ words, from: seen(words) ? text.indexOf(seen(words)) : -1 })).filter((f) => f.from >= 0);
    return found.length ? [{ at, words: found.sort((a, b) => a.from - b.from)[0].words }] : [];
  });
}

/** Every stop in the service's order; a table's open cells stand together where its item stands. */
export function stops(toFill: ToFill, pieces: StoredPiece[]): Stop[] {
  return toFill.items.flatMap((item): Stop[] => {
    const piece = item.kind === 'place' ? pieces.find((p) => p.id === item.pieceId) : undefined;
    if (item.kind !== 'place' || piece?.kind !== 'table') return [item];
    const cells = openCells(piece.columns, piece.rows, piece.toConfirm ?? []);
    // A place in the title or the note under the table has no cell to stop at.
    return cells.length ? cells.map(({ words }, cell) => ({ ...item, words, cell, of: cells.length })) : [item];
  });
}
