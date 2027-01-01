import type { Review } from '@/lib/types/domain';

/**
 * The rows the server sends for the call a review waits on. A screen that offers Approve shows every one of them; a
 * row is left out only when that screen already has one with exactly the same label and value.
 */
export interface CallRow {
  label: string;
  value: string;
}

const rowKey = (r: { label: string; value: unknown }) => JSON.stringify([r.label, String(r.value ?? '')]);

/** `rows` less those `shown` already has. One shown row stands for one of `rows`, so two inputs that read alike stay two. */
export function unshownRows(rows: CallRow[], shown: { label: string; value: unknown }[]): CallRow[] {
  const left = shown.map(rowKey);
  return rows.filter((r) => {
    const at = left.indexOf(rowKey(r));
    if (at >= 0) left.splice(at, 1);
    return at < 0;
  });
}

/** The fields a reply names for a call, as rows; one with no label is named. */
export const rowsOf = (fields: unknown): CallRow[] =>
  (Array.isArray(fields) ? (fields as CallRow[]) : []).map((f) => ({ label: String(f.label || '(no name)'), value: String(f.value ?? '') }));

/** What approving sends: the write preview's rows, and those of the held call the preview does not have. */
export function callRows(r: Review): CallRow[] {
  const preview = rowsOf(r.task?.regions.find((x) => x.region === 'write_preview')?.data.fields);
  return [...preview, ...unshownRows(rowsOf(r.actionFields), preview)];
}
