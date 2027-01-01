/** What the one document viewer draws for a file, decided without a DOM: the kind from the type and name, the sentence
 * when nothing can be drawn, the caps on what a text or table view reads, the CSV reader, and whether to ask for bytes. */

/** `pages` is a PDF (or an office file's converted PDF), `image` one picture; the rest read the file's text. */
export type PreviewKind = 'pages' | 'image' | 'text' | 'markdown' | 'csv' | 'none';

/** Text and table views read at most this many characters; the rest stays in the download. */
export const TEXT_CAP = 1_000_000;
/** A table view draws this many rows under its header. */
export const CSV_ROW_CAP = 200;
/** Markdown longer than this is drawn as plain text: turning a megabyte of it into elements freezes the page. */
export const MARKDOWN_CAP = 200_000;

/** Whether a text or markdown file is drawn through the markdown renderer; a large markdown file reads as plain text. */
export const drawsAsMarkdown = (kind: 'text' | 'markdown', text: string): boolean => kind === 'markdown' && text.length <= MARKDOWN_CAP;

/** What a preview says when the file's record is there but its bytes are not (the bytes read answered 404). */
export const MISSING_BYTES = "This file's content is missing from storage. Upload it again to open it.";

const TEXT_MIMES = new Set(['application/json', 'application/xml', 'application/x-yaml', 'application/yaml', 'application/x-ndjson', 'application/sql']);
const TEXT_EXTENSIONS = new Set(['txt', 'text', 'log', 'json', 'xml', 'yaml', 'yml', 'ini', 'conf', 'html', 'htm']);
const OFFICE_EXTENSIONS: Record<string, string> = {
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
  'application/vnd.openxmlformats-officedocument.presentationml.presentation': 'pptx',
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'xlsx',
  'application/msword': 'doc',
  'application/vnd.ms-powerpoint': 'ppt',
};

/** The lower-case extension of a file name, without the dot; empty when it has none. What follows the last dot is an
 * extension only when it is letters and digits, so a title such as "Q3 v1.2 final" has none. */
export function extensionOf(name?: string): string {
  const dot = name ? name.lastIndexOf('.') : -1;
  const ext = name && dot > 0 ? name.slice(dot + 1) : '';
  return /^[A-Za-z0-9]+$/.test(ext) ? ext.toLowerCase() : '';
}

/**
 * What a file is drawn as. The type decides; a generic or missing type (a source that does not know it sends
 * `application/octet-stream`) falls back to the name's extension. HTML is read as text and never framed or parsed.
 */
export function previewKind(mime: string, name?: string): PreviewKind {
  const type = mime.split(';')[0].trim().toLowerCase();
  const ext = extensionOf(name);
  if (type === 'application/pdf') return 'pages';
  if (type.startsWith('image/')) return 'image';
  if (type === 'text/csv' || type === 'application/csv' || ext === 'csv') return 'csv';
  if (type === 'text/markdown' || type === 'text/x-markdown' || ext === 'md' || ext === 'markdown') return 'markdown';
  if (type.startsWith('text/') || TEXT_MIMES.has(type) || (!OFFICE_EXTENSIONS[type] && TEXT_EXTENSIONS.has(ext))) return 'text';
  return 'none';
}

/** A web page: its original is code, so a document view opens on the text read from it and keeps the code behind a tab. */
export function isWebPage(mime: string, name?: string): boolean {
  const type = mime.split(';')[0].trim().toLowerCase();
  if (type === 'text/html' || type === 'application/xhtml+xml') return true;
  return (type === '' || type === 'application/octet-stream') && ['html', 'htm'].includes(extensionOf(name));
}

export const canPreview = (mime: string, name?: string): boolean => previewKind(mime, name) !== 'none';

/** Word, deck and sheet files: only the PDF the converter made of them can be drawn, so a surface asks for that rendition. */
export const isOfficeFile = (mime: string): boolean => mime.split(';')[0].trim().toLowerCase() in OFFICE_EXTENSIONS;

/** Whether a kind is drawn as pages (the pdf.js column, which scrolls to a cited page). */
export const drawnAsPages = (kind: PreviewKind): boolean => kind === 'pages' || kind === 'image';

/** What the pane says when nothing can be drawn: the file's kind and the way to open it. */
export function noPreviewReason(mime: string, name?: string): string {
  const ext = extensionOf(name) || OFFICE_EXTENSIONS[mime.split(';')[0].trim().toLowerCase()];
  return ext ? `No preview for .${ext} files. Download it to open it.` : 'No preview for this kind of file. Download it to open it.';
}

/** The first `cap` characters of a text, never ending inside a surrogate pair. */
export function capText(text: string, cap = TEXT_CAP): { text: string; truncated: boolean } {
  if (text.length <= cap) return { text, truncated: false };
  const last = text.charCodeAt(cap - 1);
  return { text: text.slice(0, last >= 0xd800 && last <= 0xdbff ? cap - 1 : cap), truncated: true };
}

/** CSV as rows of cells: quoted commas and line breaks, doubled quotes, CRLF and a byte-order mark. */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = '';
  let quoted = false;
  const src = text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
  const endRow = () => {
    row.push(cell);
    cell = '';
    if (!(row.length === 1 && row[0] === '')) rows.push(row);
    row = [];
  };
  for (let i = 0; i < src.length; i++) {
    const c = src[i];
    if (quoted) {
      if (c !== '"') cell += c;
      else if (src[i + 1] === '"') {
        cell += '"';
        i++;
      } else quoted = false;
    } else if (c === '"' && cell === '') quoted = true;
    else if (c === ',') {
      row.push(cell);
      cell = '';
    } else if (c === '\n' || c === '\r') {
      if (c === '\r' && src[i + 1] === '\n') i++;
      endRow();
    } else cell += c;
  }
  if (cell !== '' || row.length > 0) endRow();
  return rows;
}

/**
 * The header and the first rows to draw. `complete` is whether the whole file was read: when the text was cut at the
 * cap the last row may be partial and the count of rows in the file is not known, so neither is shown.
 */
export function capRows(rows: string[][], complete: boolean, cap = CSV_ROW_CAP): { header: string[]; rows: string[][]; total: number | null; more: boolean } {
  const body = (complete ? rows : rows.slice(0, -1)).slice(1);
  return { header: rows[0] ?? [], rows: body.slice(0, cap), total: complete ? body.length : null, more: !complete || body.length > cap };
}

/**
 * Each preview asks for a signed link, which is logged, so none is asked for by a viewer that is not on screen, for a
 * file the scan has not cleared, or for a type that is not drawn.
 */
export function wantsPreviewBytes(file: { scan: string; kind: PreviewKind; shown: boolean }): boolean {
  return file.shown && file.scan === 'clean' && file.kind !== 'none';
}
