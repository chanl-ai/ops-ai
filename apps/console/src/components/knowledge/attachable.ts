import { plural } from '../../lib/format.ts';

/** The line above the list: the service's total, and that there are more than one request shows when there are. */
export function attachLine(n: { total: number; pageSize: number; searching: boolean }): string {
  if (n.total > n.pageSize) return n.searching ? `The first ${n.pageSize} of ${n.total} found. Type more of the name to narrow it.` : `The first ${n.pageSize} of ${plural(n.total, 'source')}. Search to find the others.`;
  return n.searching ? `${plural(n.total, 'source')} found` : plural(n.total, 'source');
}

/** What a source holds, in a few words. Uploaded files, typed pages and pushed items are already a count. */
export function holds(s: { kind: string; itemsIndexed: number; scopeSummary: string }): string {
  return s.kind === 'web' || s.kind === 'tool' ? `${s.scopeSummary} · ${plural(s.itemsIndexed, 'item')}` : s.scopeSummary;
}
