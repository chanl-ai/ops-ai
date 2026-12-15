/** What the one document viewer draws for a file, decided without a DOM: the kind from the type and name, the sentence
 * when nothing can be drawn, the caps on what a text or table view reads, the CSV reader, and whether to ask for bytes. */

export type PreviewKind = 'pages' | 'image' | 'text' | 'markdown' | 'csv' | 'none';

/** Text and table views read at most this many characters; the rest stays in the download. */
export const TEXT_CAP = 1_000_000;
/** A table view draws this many rows under its header. */
export const CSV_ROW_CAP = 200;

export const previewKind = (mime: string, name?: string): PreviewKind => (mime === 'application/pdf' ? 'pages' : mime.startsWith('image/') ? 'image' : 'none');

export const canPreview = (mime: string, name?: string): boolean => previewKind(mime, name) !== 'none';

export const noPreviewReason = (mime: string, name?: string): string => `A page preview is not available for this kind of file.`;

export function capText(text: string, cap = TEXT_CAP): { text: string; truncated: boolean } {
  return { text, truncated: false };
}

export function parseCsv(text: string): string[][] {
  return [];
}

export function capRows(rows: string[][], complete: boolean, cap = CSV_ROW_CAP): { header: string[]; rows: string[][]; total: number | null; more: boolean } {
  return { header: [], rows: [], total: null, more: false };
}

export function wantsPreviewBytes(file: { scan: string; kind: PreviewKind; shown: boolean }): boolean {
  return false;
}
