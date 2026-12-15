/** What the server named as a run's starter (`startedBy` on a run row), less the run link `StartedBy` draws itself. */
export type StartedByActor = { kind: string; id: string; name: string };

/** The words that name a run's starter, and the same in full for the hover title. */
export function startedByLabel(s: StartedByActor): { text: string; title: string } {
  const said = s.kind === 'trigger' ? `Email to ${s.name}` : s.name;
  return { text: said, title: said };
}
