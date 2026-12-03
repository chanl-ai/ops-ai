'use client';

/**
 * The Risk area on the generated SDK through `sdk()` (lib/api/ops-sdk.ts): platform-service's portfolio, overview, one
 * project's hub and one assessment's draft, the risk knowledge's answers, and a draft's actions (accept, rewrite,
 * regenerate, ask). Each answer says whether it is sample data (`source`), which the pages show as a badge; the
 * console holds no risk data of its own. The routes answer only while the install turns risk_area on, so each read
 * waits for the flag.
 */
import { keepPreviousData, useMutation } from '@tanstack/react-query';

import { sdk } from '@/lib/api/ops-sdk';
import type { OpsAI } from '@chanl-ai/ops-ai';

import { useFlag } from './flag-queries';
import { useTeamQuery } from './team-query';

type Platform = OpsAI['raw']['platform'];
type Data<K extends keyof Platform> = Awaited<ReturnType<Platform[K]>>;

export type RiskPortfolio = Data<'risk_portfolio'>;
export type RiskProjectRow = RiskPortfolio['projects'][number];
export type RiskProjectHub = Data<'risk_project_hub'>;
export type RiskAssessmentDraft = Data<'risk_assessment_draft'>;
export type RiskLevel = RiskProjectRow['residual'];
export type RiskProjectStatus = RiskProjectRow['status'];
export type RiskAssessmentStatus = RiskAssessmentDraft['status'];
export type RiskOverview = Data<'risk_overview'>;
export type RiskMetric = RiskOverview['metric'];
export type RiskAnswer = Data<'risk_knowledge_answer'>;
export type RiskCitation = RiskAnswer['citations'][number];
export type RiskDraftChange = Data<'risk_rewrite'>;
export type RiskDecision = Data<'risk_decision'>;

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

/** The overview for a range (`from`/`to` as yyyy-mm-dd, at most 13 months; the sample's own weeks when left out) with
 * the heat map counting `metric`. */
export const useRiskOverview = (range: { from?: string; to?: string }, metric: RiskMetric) => {
  const on = useFlag('risk_area');
  return useTeamQuery({
    queryKey: [...RISK, 'overview', range.from ?? '', range.to ?? '', metric],
    queryFn: () => sdk((ops) => ops.raw.platform.risk_overview({ query: { from: range.from, to: range.to, metric } })),
    enabled: on,
    // Switching the range or metric keeps the page on screen while the new answer loads.
    placeholderData: keepPreviousData,
  });
};

// The writes below keep nothing on the sample source, so none invalidates a read: the draft reads the same afterwards.

/** Asks the team's risk knowledge (policies, the taxonomy, past assessments); the answer cites its passages. */
export const useAskRiskKnowledge = () =>
  useMutation({ mutationFn: (question: string) => sdk((ops) => ops.raw.platform.risk_knowledge_answer({ body: { question } })) });

/** Asks about one of a draft's questions. */
export const useAskDraftQuestion = (assessmentId: string) =>
  useMutation({
    mutationFn: ({ questionId, question }: { questionId: string; question: string }) =>
      sdk((ops) => ops.raw.platform.risk_question_ask({ path: { assessment_id: assessmentId, question_id: questionId }, body: { question } })),
  });

/** Accepts one drafted risk. */
export const useAcceptRisk = (assessmentId: string) =>
  useMutation({
    mutationFn: (riskId: string) =>
      sdk((ops) => ops.raw.platform.risk_decision({ path: { assessment_id: assessmentId, risk_id: riskId }, body: { decision: 'accept' } })),
  });

/** Rewrites one drafted risk as the instruction says. */
export const useRewriteRisk = (assessmentId: string) =>
  useMutation({
    mutationFn: ({ riskId, instruction }: { riskId: string; instruction: string }) =>
      sdk((ops) => ops.raw.platform.risk_rewrite({ path: { assessment_id: assessmentId, risk_id: riskId }, body: { instruction } })),
  });

/** Drafts one risk again from its sources. */
export const useRegenerateRisk = (assessmentId: string) =>
  useMutation({
    mutationFn: (riskId: string) => sdk((ops) => ops.raw.platform.risk_regenerate({ path: { assessment_id: assessmentId, risk_id: riskId } })),
  });
