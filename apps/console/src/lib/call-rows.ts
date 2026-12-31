import type { Review } from '@/lib/types/domain';

/**
 * The rows the server sends for the call a review waits on. A screen that offers Approve shows every one of them; a
 * row is left out only when another with the same label and value is on that screen.
 */
export interface CallRow {
  label: string;
  value: string;
}

/** A whole value that is a number, grouped or not: "2000" and "2,000.00" are the same one. Anything else is exact. */
const NUMBER = /^-?(\d+|\d{1,3}(,\d{3})+)(\.\d+)?$/;
const sameValue = (v: string) => (NUMBER.test(v) ? v.replace(/,/g, '').replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '') : v);
const rowKey = (r: { label: string; value: string | number }) => `${r.label.trim().toLowerCase()}\n${sameValue(String(r.value))}`;

/** `rows` less those already among `shown`, and less repeats of each other; a row with no label is named. */
export function unshownRows(rows: CallRow[], shown: { label: string; value: unknown }[]): CallRow[] {
  const seen = new Set(shown.map((s) => rowKey({ label: s.label, value: String(s.value ?? '') })));
  return rows.map((r) => ({ ...r, label: r.label || '(no name)' })).filter((r) => !seen.has(rowKey(r)) && !!seen.add(rowKey(r)));
}

/** The write preview's rows and the held call's, which the server words apart and so can differ. */
export function callRows(r: Review): CallRow[] {
  const preview = r.task?.regions.find((x) => x.region === 'write_preview')?.data?.fields;
  const rows = [...(Array.isArray(preview) ? (preview as CallRow[]) : []), ...(r.actionFields ?? [])];
  return unshownRows(rows.map((f) => ({ label: String(f.label ?? ''), value: String(f.value ?? '') })), []);
}
