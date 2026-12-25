import { plural } from '../../lib/format.ts';

/**
 * The sources a base can still be given, from one page of the team's sources: those it already reads are left out,
 * and `line` counts the rest. `total` is the route's count of every source (or of every match while `searching`) and
 * `attached` how many the base reads, so the rest is counted without a route of its own.
 */
export function attachable<R extends { id: string; usedByKbIds: readonly string[] }>(page: readonly R[], kbId: string, n: { total: number; attached: number; searching: boolean }): { rows: R[]; line: string } {
  const rows = page.filter((s) => !s.usedByKbIds.includes(kbId));
  if (n.searching) {
    if (!rows.length) return { rows, line: 'Every source found already feeds this knowledge base.' };
    return { rows, line: n.total > page.length ? `Showing ${rows.length} of up to ${n.total} found. Type more of the name to narrow it.` : `${plural(rows.length, 'source')} found` };
  }
  const rest = Math.max(n.total - n.attached, rows.length);
  if (!rest) return { rows, line: 'Every source of the team already feeds this knowledge base.' };
  return { rows, line: rest > rows.length ? `Showing ${rows.length} of ${plural(rest, 'source')}. Search to find the others.` : plural(rest, 'source') };
}
