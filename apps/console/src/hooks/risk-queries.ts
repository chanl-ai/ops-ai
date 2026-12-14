'use client';

/**
 * The Risk area's reads, on the generated SDK through `sdk()` (lib/api/ops-sdk.ts): platform-service's portfolio, one
 * project's hub and one assessment's draft. Each answer says whether it is sample data (`source`), which the pages
 * show as a badge; the console holds no risk data of its own. The routes answer only while the install turns
 * risk_area on, so each read waits for the flag.
 */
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
