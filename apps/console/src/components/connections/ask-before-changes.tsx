'use client';

import { toast } from 'sonner';

import { cellOf } from '@/components/shared/locked-reason';
import { SwitchRow } from '@/components/shared/setting/setting-row';
import { BY_REVIEWER, entryOf, useAppAnswers, usePolicyEditor, useSetWorkspacePolicy, useWorkspacePolicies } from '@/hooks/policy-queries';
import { useTeam } from '@/hooks/use-team';

/** The team's answer per app: nobody is asked, the person in the chat, or a reviewer (platform-service policy). */
const KEY = 'appChangesByApp';

const FROM = {
  app: 'Set for this app.',
  team: 'Follows the team’s setting.',
  floor: 'The Security team requires it.',
};

/**
 * One app's "Ask before changes" switch: on while a write the AI makes in this app waits for somebody, by the app's own
 * answer or the team's. A change is saved as the app's own answer, so it no longer follows the team. Only someone
 * holding the policy's grid cell changes it; anyone else sees it read-only with the reason.
 */
export function AskBeforeChanges({ appId, appName }: { appId: string; appName: string }) {
  const { team } = useTeam();
  const policies = useWorkspacePolicies();
  const editor = usePolicyEditor();
  const answers = useAppAnswers();
  const set = useSetWorkspacePolicy();
  const policy = policies.data?.find((p) => p.key === KEY);
  if (!policy || !team || !editor.data) return null;
  const now = answers.ofApp(appId);
  const asks = now.answer !== 'none';
  // The service refuses "off" while the Security team requires asking, so the switch stays on.
  const required = asks && answers.least !== 'none';
  const roles = editor.data.cells[policy.changedBy];
  const change = (on: boolean) => {
    const next = !on ? { answer: 'none' as const } : answers.ofTeam.answer === 'none' ? { answer: 'person' as const } : entryOf(answers.ofTeam);
    const { [appId]: _own, ...others } = answers.byApp;
    // The service takes no reviewer without a role, so an app cannot copy one from the team: it follows the team.
    const follows = next.answer === BY_REVIEWER && !next.reviewerRole;
    set.mutate(
      { key: KEY, value: follows ? others : { ...others, [appId]: next }, teamId: team.id },
      {
        onSuccess: () => toast.success(on ? `${appName} asks before changes` : `${appName} changes without asking`),
        onError: (e) => toast.error(`Couldn’t change ${appName}`, { description: e.message }),
      },
    );
  };
  const who = !asks
    ? `The AI changes things in ${appName} without asking.`
    : now.answer === BY_REVIEWER
      ? `Before the AI changes anything in ${appName}, a reviewer approves it.`
      : `Before the AI changes anything in ${appName}, the person in the chat gets Allow or Deny.`;
  return (
    <SwitchRow
      id="ask-before-changes"
      label="Ask before changes"
      effect={`${who} ${FROM[required ? 'floor' : now.source]} A tool’s own answer wins over this one, and workflows keep their own approvals.`}
      defaultLabel={`the team’s setting, ${answers.ofTeam.answer === 'none' ? 'off' : 'on'}`}
      role={(roles ?? []).join(', ')}
      cell={cellOf(policy.changedBy)}
      canChange={!!roles}
      saving={set.isPending || required}
      checked={asks}
      onCheckedChange={change}
    />
  );
}
