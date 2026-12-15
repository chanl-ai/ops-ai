import { middleShorten } from '../../lib/middle-shorten.ts';

/** What the server named as a run's starter (`startedBy` on a run row), less the run link `StartedBy` draws itself. */
export type StartedByActor = { kind: string; id: string; name: string };

/**
 * The words that name a run's starter, and the same in full for the hover title. A mailbox trigger's `id` is the
 * mailbox address (`trigger:email:<address>`), which is what a reader knows it by; its `name` is whatever the mailbox was
 * called when it was connected, which can be the test server's. A hosted form's trigger has no address and is named by
 * its title.
 */
export function startedByLabel(s: StartedByActor): { text: string; title: string } {
  if (s.kind === 'trigger' && s.id.includes('@')) return { text: `Email to ${middleShorten(s.id, 16, 14)}`, title: `Email to ${s.id}` };
  return { text: s.name, title: s.name };
}
