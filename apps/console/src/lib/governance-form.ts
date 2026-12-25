import type { AgentGovernance, AgentGovernanceChange, DataClass } from './types/domain.ts';

/** Stands in the form for a person whose email this viewer may not read; it is never sent. */
export const HELD = 'held';

export type GovernanceForm = { owner: string | null; sponsor: string | null; dataClass: DataClass | null };

/** What the owner sheet opens with. An owner who left is not held: the field is empty until someone is chosen. */
export const governanceForm = (g: AgentGovernance | undefined): GovernanceForm => ({
  owner: g?.owner && g.owner.inTeam !== false ? (g.owner.email ?? HELD) : null,
  sponsor: g?.sponsor ? (g.sponsor.email ?? HELD) : null,
  // With the tools unread there is no effective class; the declared one is held, so it can still be cleared.
  dataClass: g?.dataClass.value ?? g?.dataClass.declared ?? null,
});

/** The fields that differ from what the sheet opened with: a field left out stays as it is, and null clears it. */
export const governanceChange = (opened: GovernanceForm, next: GovernanceForm): AgentGovernanceChange => ({
  ...(next.owner !== opened.owner ? { owner: next.owner } : {}),
  ...(next.sponsor !== opened.sponsor ? { sponsor: next.sponsor } : {}),
  ...(next.dataClass !== opened.dataClass ? { dataClass: next.dataClass } : {}),
});
