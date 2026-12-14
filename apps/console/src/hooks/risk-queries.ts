'use client';

/**
 * The Risk area's reads, on the generated SDK through `sdk()` (lib/api/ops-sdk.ts): platform-service's portfolio, one
 * project's hub and one assessment's draft. Each answer says whether it is sample data (`source`), which the pages
 * show as a badge; the console holds no risk data of its own. The routes answer only while the install turns
 * risk_area on, so each read waits for the flag.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { sdk } from '@/lib/api/ops-sdk';
import type { OpsAI } from '@chanl-ai/ops-ai';

import { useFlag } from './flag-queries';
import { useSetWorkspacePolicy, useWorkspacePolicies } from './policy-queries';
import { useTeamQuery } from './team-query';
import { useTeam } from './use-team';

type Platform = OpsAI['raw']['platform'];
type Data<K extends keyof Platform> = Awaited<ReturnType<Platform[K]>>;

export type RiskPortfolio = Data<'risk_portfolio'>;
export type RiskProject = Data<'risk_create_project'>;
export type NewRiskProject = NonNullable<NonNullable<Parameters<Platform['risk_create_project']>[0]>['body']>;
export type RiskProjectKind = NonNullable<NewRiskProject['kind']>;
export type RiskProjectRow = RiskPortfolio['projects'][number];
export type RiskProjectHub = Data<'risk_project_hub'>;
export type RiskAssessmentDraft = Data<'risk_assessment_draft'>;
export type RiskCorpus = Data<'risk_corpus'>;
export type RiskAnswer = Data<'risk_ask_project'>;
export type RiskCitation = RiskAnswer['citations'][number];
export type RiskLevel = NonNullable<RiskProjectRow['residual']>;
export type RiskProjectStatus = RiskProjectRow['status'];
export type RiskAssessmentStatus = RiskAssessmentDraft['status'];

const RISK = ['risk'] as const;

export const useRiskPortfolio = () => {
  const on = useFlag('risk_area');
  return useTeamQuery({
    queryKey: [...RISK, 'portfolio'],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_portfolio()),
    enabled: on,
  });
};

export const useRiskProjectHub = (projectId: string) => {
  const on = useFlag('risk_area');
  return useTeamQuery({
    queryKey: [...RISK, 'project', projectId, 'hub'],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_project_hub({ path: { project_id: projectId } })),
    enabled: on && Boolean(projectId),
  });
};

export const useRiskDraft = (assessmentId: string) => {
  const on = useFlag('risk_area');
  return useTeamQuery({
    queryKey: [...RISK, 'assessment', assessmentId, 'draft'],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_assessment_draft({ path: { assessment_id: assessmentId } })),
    enabled: on && Boolean(assessmentId),
  });
};

/**
 * The business lines the team has named (the `riskBusinessLines` policy, held per team), which a new project's business
 * line must be one of. `known` is false while the policies load or when the person may not read them, so a form does not
 * say "no business lines yet" before it knows.
 */
export function useRiskBusinessLines() {
  const { teamId } = useTeam();
  const policies = useWorkspacePolicies();
  const held = policies.data?.find((p) => p.key === 'riskBusinessLines')?.value;
  const mine = held && typeof held === 'object' && !Array.isArray(held) ? (held as Record<string, unknown>)[teamId] : undefined;
  return { lines: Array.isArray(mine) ? mine.map(String) : [], known: policies.isSuccess, query: policies };
}

/** Saves the team's business lines; the policy write is audited and replaces the team's whole list. */
export function useSaveRiskBusinessLines() {
  const { teamId } = useTeam();
  const set = useSetWorkspacePolicy();
  return { ...set, save: (lines: string[]) => set.mutateAsync({ key: 'riskBusinessLines', teamId, value: lines }) };
}

/**
 * Saves a project, with its knowledge base made as the person. The body's `id` is kept by the caller across retries:
 * a repeat of the same body answers with the project the first one made, so a failed create can be pressed again.
 */
export function useCreateRiskProject() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: NewRiskProject) => sdk((ops) => ops.raw.platform.risk_create_project({ body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: RISK }),
    // The project was saved by an earlier press whose reply was lost: the Portfolio shows it without a reload.
    onError: (e) => {
      if ((e as { code?: string }).code === 'already_created') void qc.invalidateQueries({ queryKey: RISK });
    },
  });
}

/**
 * The team's corpus: none yet, ready (with its base and document count), or missing (deleted, or not readable by this
 * person). `wanted` false holds the read until a page needs it (the Portfolio reads it once its Ask opens).
 */
export const useRiskCorpus = (wanted = true) => {
  const on = useFlag('risk_area');
  return useTeamQuery({
    queryKey: [...RISK, 'corpus'],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_corpus()),
    enabled: on && wanted,
  });
};

/**
 * Makes the team's corpus base as the person. The caller keeps `requestId` until a create succeeds, so pressing Create
 * again after a failure returns or repairs the base the first press made instead of making a second one.
 */
export function useCreateRiskCorpus() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (requestId: string) => sdk((ops) => ops.raw.platform.risk_create_corpus({ body: { requestId } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: RISK }),
  });
}

/** Asks one project: its own documents and the team corpus. Nothing is saved. */
export function useAskRiskProject(projectId: string) {
  return useMutation({
    mutationFn: (question: string) => sdk((ops) => ops.raw.platform.risk_ask_project({ path: { project_id: projectId }, body: { question } })),
  });
}

/** Asks the team corpus from the Risk home, with no project. Nothing is saved. */
export function useAskRiskCorpus() {
  return useMutation({
    mutationFn: (question: string) => sdk((ops) => ops.raw.platform.risk_ask_portfolio({ body: { question } })),
  });
}
