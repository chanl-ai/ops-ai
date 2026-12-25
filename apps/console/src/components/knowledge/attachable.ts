import { plural } from '../../lib/format.ts';

/**
 * One page of the team's sources as Use an existing source shows it: every row the service gave, in its order, each
 * marked when the base already reads it. Nothing is left out or counted here; the service's list is the list.
 */
export function attachRows<R extends { id: string; usedByKbIds: readonly string[] }>(page: readonly R[], kbId: string): (R & { attached: boolean })[] {
  return page.map((s) => ({ ...s, attached: s.usedByKbIds.includes(kbId) }));
}

/** The line above the list: the service's total, and that there are more than one request shows when there are. */
export function attachLine(n: { total: number; pageSize: number; searching: boolean }): string {
  if (n.total > n.pageSize) return n.searching ? `The first ${n.pageSize} of ${n.total} found. Type more of the name to narrow it.` : `The first ${n.pageSize} of ${plural(n.total, 'source')}. Search to find the others.`;
  return n.searching ? `${plural(n.total, 'source')} found` : plural(n.total, 'source');
}
