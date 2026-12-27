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
import { usePagedQuery } from './paged-query';
import { useSetWorkspacePolicy } from './policy-queries';
import { teamKey, useTeamQuery } from './team-query';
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

/** Makes an assessment's first draft (POST /v1/risk/assessments/{id}/draft). The caller keeps `draftId` until a make
 * succeeds, so a second press after a failure repeats the first make instead of starting another. */
export function useMakeRiskDraft(assessmentId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (draftId: string) =>
      sdk((ops) => ops.raw.platform.risk_make_draft({ path: { assessment_id: assessmentId }, body: { id: draftId } })),
    onSuccess: (made) => {
      qc.setQueryData(teamKey([...RISK, 'assessment', assessmentId, 'draft']), made);
      return qc.invalidateQueries({ queryKey: RISK });
    },
  });
}

/**
 * The business lines the team has named, from GET /v1/risk/business-lines (the `riskBusinessLines` policy's part for the
 * acting team). `known` is false while they load or when the read is refused, so a form does not say "no business lines
 * yet" before it knows.
 */
export function useRiskBusinessLines() {
  const on = useFlag('risk_area');
  const query = useTeamQuery({
    queryKey: [...RISK, 'business-lines'],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_business_lines()),
    enabled: on,
  });
  return { lines: query.data?.data ?? [], known: query.isSuccess, query };
}

/** Saves the team's business lines; the policy write is audited and replaces the team's whole list. */
export function useSaveRiskBusinessLines() {
  const { teamId } = useTeam();
  const qc = useQueryClient();
  const set = useSetWorkspacePolicy();
  return {
    ...set,
    save: async (lines: string[]) => {
      const saved = await set.mutateAsync({ key: 'riskBusinessLines', teamId, value: lines });
      await qc.invalidateQueries({ queryKey: [...RISK, 'business-lines'] });
      return saved;
    },
  };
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

export type RiskProjectEdit = NonNullable<NonNullable<Parameters<Platform['risk_edit_project']>[0]>['body']>;

/** The saved project with its `revision`, which the edit form sends back. */
export const useRiskProject = (projectId: string, wanted = true) => {
  const on = useFlag('risk_area');
  return useTeamQuery({
    queryKey: [...RISK, 'project', projectId],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_get_project({ path: { project_id: projectId } })),
    enabled: on && wanted && Boolean(projectId),
  });
};

/**
 * Saves the fields that changed on a project. The body carries the revision the form was filled from: a save made by
 * someone else since then is refused as `stale_revision`, and the form reloads the project rather than overwrite it.
 */
export function useEditRiskProject(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RiskProjectEdit) => sdk((ops) => ops.raw.platform.risk_edit_project({ path: { project_id: projectId }, body })),
    onSuccess: (saved) => {
      qc.setQueryData([...RISK, 'project', projectId], saved);
      return qc.invalidateQueries({ queryKey: RISK });
    },
    onError: (e) => {
      if ((e as { code?: string }).code === 'stale_revision') void qc.invalidateQueries({ queryKey: [...RISK, 'project', projectId] });
    },
  });
}

/** Deletes a project and its documents (team.manage); the Portfolio and every risk read refresh after. */
export function useDeleteRiskProject() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (projectId: string) => sdk((ops) => ops.raw.platform.risk_delete_project({ path: { project_id: projectId } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: RISK }),
  });
}

export type RiskEvidence = Data<'risk_project_evidence'>;

/**
 * One project's evidence file (risk area and audit view): the answer is handed to the page as a blob link, named as
 * the route names it. Each download writes an audit entry, so the Audit page's reads refresh after.
 */
export function useDownloadRiskEvidence() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (projectId: string) => {
      const file = await sdk((ops) => ops.raw.platform.risk_project_evidence({ path: { project_id: projectId } }));
      const blob = new Blob([JSON.stringify(file, null, 2)], { type: 'application/json' });
      return { file, url: URL.createObjectURL(blob), name: `${projectId}-evidence-${file.generatedAt.slice(0, 10)}.json` };
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ['logs', 'audit'] }),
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

export type RiskInventory = Data<'risk_inventory'>;
export type RiskInventoryEntry = Data<'risk_inventory_entry'>;
type InventoryQuery = NonNullable<NonNullable<Parameters<Platform['risk_inventory']>[0]>['query']>;
export type RiskInventoryParams = Pick<InventoryQuery, 'kind' | 'provider' | 'riskLevel' | 'source' | 'page' | 'pageSize' | 'search' | 'sortBy' | 'sortOrder'>;

/** One page of the AI inventory: the team's saved risk projects. The server filters, searches, orders and counts. */
export const useRiskInventory = (params: RiskInventoryParams) => {
  const on = useFlag('risk_area');
  return usePagedQuery({
    queryKey: [...RISK, 'inventory', params],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_inventory({ query: params })),
    enabled: on,
  });
};

/** One inventory entry; another team's project, or a deleted one, answers 404. */
export const useRiskInventoryEntry = (projectId: string) => {
  const on = useFlag('risk_area');
  return useTeamQuery({
    queryKey: [...RISK, 'inventory', 'entry', projectId],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_inventory_entry({ path: { project_id: projectId } })),
    enabled: on && Boolean(projectId),
  });
};

/** Reads one inventory entry once, for showing a system the person just added at the top of the list. */
export const readRiskInventoryEntry = (projectId: string) => sdk((ops) => ops.raw.platform.risk_inventory_entry({ path: { project_id: projectId } }));

export type RiskAssessment = NonNullable<Data<'risk_latest_assessment'>>;
export type RiskAssessmentAnswers = NonNullable<NonNullable<Parameters<Platform['risk_submit_assessment']>[0]>['body']>['answers'];

/** The project's latest intake answers; null for a project never assessed, which the tab shows as the questions. */
export const useRiskAssessment = (projectId: string) => {
  const on = useFlag('risk_area');
  return useTeamQuery({
    queryKey: [...RISK, 'project', projectId, 'assessment'],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_latest_assessment({ path: { project_id: projectId } })),
    enabled: on && Boolean(projectId),
  });
};

export type RiskAssessmentForm = Data<'risk_assessment_form'>;
export type RiskFormQuestion = RiskAssessmentForm['questions'][number];
export type RiskFormLevel = RiskAssessmentForm['levels'][number];

/**
 * The one list of intake questions (each answer with its words and points), the risk levels highest first, and the
 * words for a project with no level. Every risk screen reads its questions and level words from here.
 */
export const useRiskAssessmentForm = () => {
  const on = useFlag('risk_area');
  return useTeamQuery({
    queryKey: [...RISK, 'assessment-form'],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_assessment_form()),
    enabled: on,
    staleTime: Infinity,
  });
};

/**
 * Saves a project's five answers; the level they give replaces the project's level wherever risk is shown. The caller
 * keeps `id` until a save succeeds, so pressing Save again after a lost answer returns the first save instead of a
 * second assessment.
 */
export function useSubmitRiskAssessment(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, answers }: { id: string; answers: RiskAssessmentAnswers }) =>
      sdk((ops) => ops.raw.platform.risk_submit_assessment({ path: { project_id: projectId }, body: { id, answers } })),
    onSuccess: (saved) => {
      qc.setQueryData([...RISK, 'project', projectId, 'assessment'], saved);
      return qc.invalidateQueries({ queryKey: RISK });
    },
  });
}

/**
 * Sends a project for sign-off: a waiting review on its latest assessment and the project moved to In review. The
 * caller keeps `id` (rr_...) until a send succeeds, so a retry after a lost answer opens one review.
 */
export function useRequestRiskSignOff(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => sdk((ops) => ops.raw.platform.risk_request_sign_off({ path: { project_id: projectId }, body: { id } })),
    onSuccess: () => Promise.all([qc.invalidateQueries({ queryKey: RISK }), qc.invalidateQueries({ queryKey: ['reviews'] })]),
  });
}

/** Sets a project's level by hand (team.manage); the reason goes to the audit log. */
export function useSetRiskLevel(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { riskLevel: RiskLevel; reason: string }) =>
      sdk((ops) => ops.raw.platform.risk_set_level({ path: { project_id: projectId }, body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: RISK }),
  });
}

export type RiskEntry = Data<'risk_add_entry'>;
export type NewRiskEntry = NonNullable<NonNullable<Parameters<Platform['risk_add_entry']>[0]>['body']>;
export type RiskEntryChange = NonNullable<NonNullable<Parameters<Platform['risk_edit_entry']>[0]>['body']>;

/** One page of a project's register, open risks first and newest first in each, ordered by the server. */
export const useRiskRegister = (projectId: string, paging: { page: number; pageSize: number }) => {
  const on = useFlag('risk_area');
  return usePagedQuery({
    queryKey: [...RISK, 'project', projectId, 'register', paging],
    queryFn: () =>
      sdk((ops) => ops.raw.platform.risk_register({ path: { project_id: projectId }, query: { ...paging, sortBy: 'status', sortOrder: 'desc' } })),
    enabled: on && Boolean(projectId),
  });
};

/**
 * Adding, changing or closing a risk refreshes every risk read, since a change to an approved project moves its status.
 * The add body's `id` is kept by the caller until a save succeeds, so pressing Save again after a lost reply returns the
 * saved risk instead of adding a second.
 */
export function useAddRisk(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: NewRiskEntry) => sdk((ops) => ops.raw.platform.risk_add_entry({ path: { project_id: projectId }, body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: RISK }),
  });
}

export function useEditRisk(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ riskId, body }: { riskId: string; body: RiskEntryChange }) =>
      sdk((ops) => ops.raw.platform.risk_edit_entry({ path: { project_id: projectId, risk_id: riskId }, body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: RISK }),
  });
}

export function useCloseRisk(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ riskId, revision }: { riskId: string; revision: number }) =>
      sdk((ops) => ops.raw.platform.risk_close_entry({ path: { project_id: projectId, risk_id: riskId }, body: { revision } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: RISK }),
  });
}

/** Asks the team corpus from the Risk home, with no project. Nothing is saved. */
export function useAskRiskCorpus() {
  return useMutation({
    mutationFn: (question: string) => sdk((ops) => ops.raw.platform.risk_ask_portfolio({ body: { question } })),
  });
}
