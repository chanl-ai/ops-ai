/** Cells copied from a spreadsheet, read as a chart's rows: the first column labels them, each other one holds numbers. */

export interface PastedRows {
  /** The column names, where the first row is a header. */
  names: string[] | null;
  rows: { label: string; values: string[] }[];
}

/** A figure as a sheet shows it, `$1,200,000`, without its sign and separators; anything else is left as it is. */
function figure(cell: string): string {
  const shown = /^(-?)[$£€]?(-?)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?$/.exec(cell);
  return shown ? `${shown[1]}${shown[2]}${shown[3].replace(/,/g, '')}${shown[4] ?? ''}` : cell;
}

const isNumber = (text: string) => text !== '' && Number.isFinite(Number(text));

/** Null where the text is not two columns or more, so it pastes as ordinary words. */
export function readPaste(text: string): PastedRows | null {
  if (!text.includes('\t')) return null;
  const cells = text
    .split(/\r?\n/)
    .filter((line) => line.trim())
    .map((line) => line.split('\t').map((cell) => cell.trim()));
  if (!cells.length) return null;
  // A first row with words where a number belongs names the columns.
  const header = cells.length > 1 && !isNumber(figure(cells[0][1] ?? ''));
  const body = header ? cells.slice(1) : cells;
  return { names: header ? cells[0].slice(1) : null, rows: body.map(([label = '', ...values]) => ({ label, values: values.map(figure) })) };
}
