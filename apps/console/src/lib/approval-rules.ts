/**
 * Reading the team's approval rules as platform-service stores them. The one reader of `requesterMayDecide`'s shape is
 * `ops_access.policies.requester_may_decide`; this mirrors its contract for the console, with no area.
 */

import type { WorkspacePolicy } from './types/workspace-policies';

const asMap = (v: unknown): Record<string, unknown> => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {});

/**
 * Whether whoever asked may approve their own request in `teamId`. A boolean holds for every team (a value stored
 * before the key was per team). Else `{team or '*': true, false or {area: bool}}`: the team's own part over the
 * workspace's `*`; a team with neither reads the default, on (the two-person rule off). A per-area part reads as on
 * when any area is on, so the page never shows the rule on while someone may approve their own request somewhere in
 * the team.
 */
export function requesterMayDecideOf(value: unknown, teamId: string): boolean {
  if (typeof value === 'boolean') return value;
  const held = asMap(value);
  if (!(teamId in held) && !('*' in held)) return true;
  const part = teamId in held ? held[teamId] : held['*'];
  if (typeof part === 'boolean') return part;
  return Object.values(asMap(part)).some((v) => v === true);
}

/**
 * Whether Governance › Policies lists a policy: the server says which page draws each one (`shownOn`). The approval
 * rules and their floor are set on Approvals, and the AI Risk settings under Settings, AI Risk.
 */
export const listedOnPolicies = (p: Pick<WorkspacePolicy, 'shownOn'>) => p.shownOn === 'policies';
