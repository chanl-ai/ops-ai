import { settingDefaultLabel } from './setting-default-label.ts';
import type { PolicyKind, PolicyValue, WorkspacePolicy } from './types/workspace-policies.ts';

export const isMap = (v: PolicyValue): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

// A choice policy (egressNewHosts) keeps its option's value as text, whatever it looks like.
export const isChoice = (p: WorkspacePolicy) => kindOf(p) === 'choice' && Boolean(p.choices?.length);

// A row from before kinds were served is read from its value's shape.
export const kindOf = (p: WorkspacePolicy): PolicyKind =>
  p.kind ?? (isMap(p.default) ? 'publish_modes' : typeof p.default === 'boolean' ? 'bool' : p.key.endsWith('Days') ? 'days' : p.key.endsWith('Hours') ? 'hours' : 'floor');

export const UNITS: Partial<Record<PolicyKind, string>> = { days: 'days', hours: 'hours' };

// A per-team switch: an on-off policy whose value is { team: bool }.
export const isTeamSwitch = (p: WorkspacePolicy) => kindOf(p) === 'bool' && isMap(p.default);

// Per-team switches that are on until a team sets false (ops_access.policies.team_off); every other one is off until a
// team sets true. aiStepsMaskPersonalData masks by default.
const ON_UNTIL_TURNED_OFF: ReadonlySet<string> = new Set(['aiStepsMaskPersonalData']);

/** Whether the switch reads on for `teamId`: its own entry, else the policy's default for a team that set nothing. */
export function teamSwitchOn(p: WorkspacePolicy, teamId: string): boolean {
  const own = isMap(p.value) ? p.value[teamId] : undefined;
  return ON_UNTIL_TURNED_OFF.has(p.key) ? own !== false : own === true;
}

/** What the Policies page prints after "Default:". The generic cases (a switch, nothing, a list, a choice) are read by
 * settingDefaultLabel; this adds the cases that need the policy's kind. */
export function policyDefaultLabel(p: WorkspacePolicy): string {
  const unit = UNITS[kindOf(p)];
  if (isTeamSwitch(p)) return ON_UNTIL_TURNED_OFF.has(p.key) ? 'On for every team' : 'Off for every team';
  if (kindOf(p) === 'names') return 'No app listed';
  if (isChoice(p)) return settingDefaultLabel(p.default, p.choices);
  if (isMap(p.default)) return 'Review major changes';
  if (unit && (p.default === null || Array.isArray(p.default))) return 'No limit';
  if (typeof p.default === 'number') return unit ? `${p.default} ${unit}` : `${Math.round(p.default * 100)}%`;
  return settingDefaultLabel(p.default);
}
