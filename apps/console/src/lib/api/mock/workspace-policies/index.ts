import type { WorkspacePoliciesApi } from '../../workspace-policies-contract';
import type { PolicyValue, WorkspacePolicy } from '@/lib/types/workspace-policies';
import { isMap, teamSwitchOn } from '@/lib/policy-default-label';

const SEED: WorkspacePolicy[] = [
  { key: 'extractionFloor', value: 0.8, default: 0.8, shownOn: 'policies', changedBy: 'settings.manage', effect: 'The lowest confidence an Extract from file step may accept; no step can ask for less.' },
  { key: 'stepUp', value: false, default: false, shownOn: 'policies', changedBy: 'settings.manage', effect: 'Every approver confirms their sign-in again before deciding. Off: only operations that ask for it.' },
  { key: 'publishReview', value: {}, default: {}, shownOn: 'policies', changedBy: 'reviews.manage', effect: "Which of a team's publishes wait for review: always, major changes only (the default), or never." },
  { key: 'chatThreadsOwnerOnly', value: true, default: true, shownOn: 'policies', changedBy: 'settings.manage', effect: "Each chat thread is read only by the person who started it. Off: the team's admins read them too." },
  { key: 'memoryRetentionDays', value: null, default: null, shownOn: 'policies', changedBy: 'settings.manage', effect: 'How long agents keep what they remember about each person. Unset: kept until the person removes it.' },
  { key: 'reviewSlaHours', value: 8, default: 8, shownOn: 'policies', changedBy: 'reviews.manage', effect: 'How long a publish review may wait, in wall-clock hours, before it shows as overdue.' },
  {
    key: 'ownerRequired',
    kind: 'bool',
    title: 'Require an owner to publish',
    // On for some sample teams, so the publish dialog and a reviewer's refusal show on sample data.
    value: { team_platform: true, team_retail: true, team_wealth: true },
    default: {},
    shownOn: 'policies', changedBy: 'reviews.manage',
    effect: 'Whether an agent needs an owner before it can be published.',
    onNote: 'Agents with no owner are refused at their next publish.',
  },
  { key: 'securityTeamAddsSecrets', value: false, default: false, shownOn: 'policies', changedBy: 'settings.manage', effect: "Only the security team adds secrets. Off: builders add and use their own team's secrets." },
  {
    key: 'egressNewHosts',
    kind: 'choice',
    title: 'New app addresses',
    value: 'ask_security',
    default: 'ask_security',
    shownOn: 'policies', changedBy: 'settings.manage',
    effect: 'What happens the first time a tool calls an address no app has used before.',
    choices: [
      { value: 'ask_security', title: 'Ask Security', description: 'The call waits until the security team allows the address.' },
      { value: 'builders', title: 'Allowed for builders', description: 'An address a builder sets on an app is allowed; others ask Security.' },
      { value: 'any_public', title: 'Any public host', description: 'Any public address is allowed at once.' },
      { value: 'block', title: 'Block', description: 'Only addresses already allowed are called; others are refused.' },
    ],
    note: 'Private addresses are never allowed, whatever is chosen.',
  },
];

/** Sample policies for a console with no platform-service: a page over them says so and stores nothing. */
export function createMockWorkspacePolicies(): WorkspacePoliciesApi & { teamOn: (key: string, teamId: string) => boolean } {
  const rows = SEED.map((p) => ({ ...p }));
  return {
    list: async () => rows.map((p) => ({ ...p })),
    set: async (key: string, value: PolicyValue, teamId = 'team_ops') => {
      const row = rows.find((p) => p.key === key);
      if (!row) throw new Error(`${key} is not a policy`);
      // A per-team policy keeps one entry per team and a save replaces the acting team's only, as the server does.
      row.value = isMap(row.default) && isMap(row.value) ? { ...row.value, [teamId]: value } : value;
      return { ...row };
    },
    teamOn: (key, teamId) => {
      const row = rows.find((p) => p.key === key);
      return !!row && teamSwitchOn(row, teamId);
    },
    editor: async () => ({ cells: { 'settings.manage': ['Security admin'], 'reviews.manage': ['Security admin'], 'chat.manage': ['Security admin'] } }),
  };
}
