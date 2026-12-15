import { middleShorten } from '../../lib/middle-shorten.ts';

/** What the server named as a run's starter (`startedBy` on a run row), less the run link `StartedBy` draws itself. */
export type StartedByActor = { kind: string; id: string; name: string };

/**
 * The words that name a run's starter, and the same in full for the hover title. The server names every starter
 * (a mailbox's run by its address), so this only shortens an address that is too long for a table cell, in the middle,
 * and leaves every other name as it came.
 */
export function startedByLabel(s: StartedByActor): { text: string; title: string } {
  if (s.name.includes('@')) return { text: middleShorten(s.name, 16, 14), title: s.name };
  return { text: s.name, title: s.name };
}
