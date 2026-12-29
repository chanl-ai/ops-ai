'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';

import { api } from '@/lib/api';
import type { PolicyEditor, PolicyValue } from '@/lib/types/workspace-policies';

import { cellCounts, useCan, useGrants, useMyPermissions } from './me-queries';
import { useTeam } from './use-team';
import { useTeamQuery } from './team-query';

const KEY = ['workspace-policies'] as const;

/** The policies in the team the console acts in; platform-service reads them only to access.view, so nothing is asked without it. */
export function useWorkspacePolicies() {
  const mayRead = useCan('access', 'view') === true;
  return useTeamQuery({ queryKey: KEY, queryFn: () => api.workspacePolicies.list(), enabled: mayRead });
}
/**
 * The cells the person holds where the console acts, each with the roles that give it, as the service decides a policy's
 * change. A team's own rule never names a Security team cell, so one list answers for both kinds of policy.
 */
export function usePolicyEditor(): { data?: PolicyEditor; isPending: boolean } {
  // The resolved team: the stored choice may name a team the person is not in, and the requests then act in their first one.
  const { team } = useTeam();
  const teamId = team?.id ?? '';
  // Under platform sign-in the cells come from the one GET /v1/me answer; the mock serves its own.
  const perms = useMyPermissions();
  const grants = useGrants();
  const sample = useTeamQuery({ queryKey: [...KEY, 'editor', teamId], queryFn: () => api.workspacePolicies.editor!(teamId), enabled: !!teamId && !api.teams.me });
  if (!api.teams.me) return sample;
  const cells: PolicyEditor['cells'] = {};
  for (const p of grants ?? []) {
    // A shared cell reaches only the records that name the person, and a policy names nobody.
    if (!cellCounts(p)) continue;
    const cell = `${p.area}.${p.action}`;
    cells[cell] = [...new Set([...(cells[cell] ?? []), ...p.roles.map((r) => r.name)])];
  }
  return { data: grants && { cells }, isPending: perms.isPending };
}
export function useSetWorkspacePolicy() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (i: { key: string; value: PolicyValue; teamId?: string }) => api.workspacePolicies.set(i.key, i.value, i.teamId), onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
}

/** Where one tool's answer sits inside the team's `appChangesByApp`; no app id starts with it. */
export const TOOL_KEY = 'tool:';
export const BY_REVIEWER = 'reviewer';
export type ToolAnswer = { answer: 'none' | 'person' | typeof BY_REVIEWER; reviewerRole?: string | null };
/** An answer with the level that gives it: the app's own entry, the team's setting, or the Security team's minimum. */
export type AppAnswer = ToolAnswer & { source: 'app' | 'team' | 'floor' };

/** Every answer, loosest first. */
const ANSWERS: ToolAnswer['answer'][] = ['none', 'person', BY_REVIEWER];
// One object for every absent value, so a memo or an effect that depends on it does not run on each render.
const NOTHING: Record<string, unknown> = {};
const objectOf = (v: unknown) => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : NOTHING);
const roleOf = (level: Record<string, unknown>) => (typeof level.reviewerRole === 'string' ? level.reviewerRole : null);
/** What one level answers, or null when it says nothing; a level that turned asking off answers "none". */
const answerOf = (level: Record<string, unknown>) => (level.ask === false ? 'none' : (ANSWERS.find((a) => a === level.answer) ?? null));

/**
 * What a write waits for in the team the console acts in, read as platform-service's `effective_answer` reads it for a
 * chat: the app's own answer, else the team's, else nobody is asked; never looser than the Security team's minimum.
 */
export function useAppAnswers() {
  const { team } = useTeam();
  const teamId = team?.id ?? '';
  const policies = useWorkspacePolicies();
  const valueOf = (key: string) => objectOf(policies.data?.find((p) => p.key === key)?.value);
  // `*` is the workspace's own part (a new workspace's makersAsk); the team's saved part wins over it.
  const changes: Record<string, unknown> = { ...objectOf(valueOf('appChanges')['*']), ...objectOf(valueOf('appChanges')[teamId]) };
  const byApp = objectOf(valueOf('appChangesByApp')[teamId]) as Record<string, ToolAnswer>;
  const least = ANSWERS.find((a) => a === valueOf('approvalsFloor').appChanges) ?? 'none';
  const raised = (answer: ToolAnswer['answer'], reviewerRole: string | null, source: AppAnswer['source']): AppAnswer =>
    ANSWERS.indexOf(answer) < ANSWERS.indexOf(least) ? { answer: least, reviewerRole, source: 'floor' } : { answer, reviewerRole, source };
  const ofTeam = raised(answerOf(changes) ?? 'none', roleOf(changes), 'team');
  return {
    /** False until the saved answers are read, and for a person who may not read them: a save writes every entry again. */
    known: policies.data !== undefined,
    /** The team's saved `appChanges`. */
    changes,
    /** The team's saved entries, by app id or `tool:<name>`. */
    byApp,
    /** The least answer the Security team allows. */
    least,
    ofTeam,
    ofApp: (appId: string): AppAnswer => {
      const own = objectOf(byApp[appId]);
      const answer = answerOf(own);
      return answer ? raised(answer, roleOf(own) ?? roleOf(changes), 'app') : ofTeam;
    },
  };
}

/** An answer as `appChangesByApp` keeps it: the role goes with a reviewer only. */
export const entryOf = ({ answer, reviewerRole }: ToolAnswer): ToolAnswer => (answer === BY_REVIEWER ? { answer, reviewerRole } : { answer });

/**
 * The team's own answer for one tool, kept in the policy store so it works for a plugin's tools too (their module row
 * has no editor). `entry` is null while the tool follows its app; `save(null)` goes back to that.
 */
export function useToolAnswer(tool: string) {
  const { team } = useTeam();
  const { byApp, changes, known } = useAppAnswers();
  const set = useSetWorkspacePolicy();
  return {
    known,
    entry: byApp[`${TOOL_KEY}${tool}`] ?? null,
    teamRole: roleOf(changes),
    pending: set.isPending,
    save: (next: ToolAnswer | null) => {
      const { [`${TOOL_KEY}${tool}`]: _old, ...rest } = byApp;
      return set.mutateAsync({ key: 'appChangesByApp', teamId: team?.id ?? '', value: next ? { ...rest, [`${TOOL_KEY}${tool}`]: next } : rest });
    },
  };
}
