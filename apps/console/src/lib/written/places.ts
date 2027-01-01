/**
 * Which places of a piece still stand, judged as `ops_document_model.places` does. Both read the same cases
 * (`packages/ops_document_model/place-cases.json`), so the page and the service cannot come to disagree.
 */
import type { Piece } from '../types/written.ts';
import { fieldRuns } from './inline.ts';

/** The note on page one, one list per wording ever used, so that an older document's note is still known. */
const NOTES = [['This text is a starting point.', 'Read every sentence and have the terms checked before you send it.', 'Then delete this note.']];
/** Keys whose strings are not words a person reads. */
const NOT_READ = new Set(['id', 'kind', 'type', 'parent', 'column', 'layout', 'shape', 'origin', 'toConfirm', 'attrs', 'parts', 'elements', 'fileId', 'pictureFileId', 'logoFileId', 'alt', 'categories', 'series', 'target', 'cells', 'formats']);
/** Drawn above the body of a table or a chart, whatever order the piece holds them in. */
const ABOVE = ['label', 'title', 'unit'];
const rank = (key: string) => (ABOVE.includes(key) ? ABOVE.indexOf(key) : ABOVE.length);

/** The words a reader sees in `text`, a link left out: a passage that became one is no longer a place. */
export const seen = (text: string) => fieldRuns(text).map((r) => (r.link ? '\0' : r.text)).join('');

function strings(value: unknown): string[] {
  if (typeof value === 'string') return [value];
  if (Array.isArray(value)) return value.flatMap(strings);
  if (!value || typeof value !== 'object') return [];
  return Object.entries(value)
    .sort(([a], [b]) => rank(a) - rank(b))
    .flatMap(([key, held]) => (NOT_READ.has(key) ? [] : strings(held)));
}

/** The entries of `toConfirm` whose words a reader still sees in the piece, in the order they are listed. */
export function standing(piece: Piece): string[] {
  const readable = strings(piece).map(seen);
  return (('toConfirm' in piece ? piece.toConfirm : null) ?? []).filter((entry) => {
    const words = seen(entry);
    return !!words && readable.some((text) => text.includes(words));
  });
}

/** Whether a reader still sees one whole sentence of the note that starts a document made from a template. */
export function isNote(piece: Piece): boolean {
  if (piece.kind !== 'text' && piece.kind !== 'heading') return false;
  const words = fieldRuns(piece.text).map((r) => r.text).join('');
  return NOTES.some((wording) => wording.some((sentence) => words.includes(sentence)));
}

/**
 * The piece with `toConfirm` holding only what stands, and without the field when nothing does. A stored piece and the
 * one the editor built from it are compared after both passed through here, so opening a document is no edit.
 */
export function settled(piece: Piece): Piece {
  if (!('toConfirm' in piece) || piece.toConfirm == null) return piece;
  const stands = standing(piece);
  const { toConfirm: _listed, ...rest } = piece;
  return (stands.length ? { ...rest, toConfirm: stands } : rest) as Piece;
}
