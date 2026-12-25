'use client';

import { notFound } from 'next/navigation';
import type { ReactNode } from 'react';
import { Gauge } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { PageLayout } from '@/components/page-layout';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { NoAccess } from '@/components/shared/query-states';
import { ResidualBadge } from '@/components/status-badges';
import { useFlagState } from '@/hooks/flag-queries';
import { useSeesRiskBase } from '@/hooks/knowledge-queries';
import { useCan, useNavAllows } from '@/hooks/me-queries';
import { type RiskLevel, useRiskAssessmentForm } from '@/hooks/risk-queries';
import { navMatch } from '@/lib/nav';
import { riskAreaView } from '@/lib/risk-gate';

/**
 * A Risk page exists only while the install turns risk_area on; with it off the page is not found. With it on, a person
 * without AI Risk's manage cell in the team (the one platform-service checks on every Risk route) gets the no-access page.
 */
export function RiskAreaGate({ children }: { children: ReactNode }) {
  const view = riskAreaView(useFlagState('risk_area'), useCan('risk', 'manage'));
  if (view === 'loading') return <PageSkeleton statCards={4} tableRows={5} />;
  if (view === 'missing') notFound();
  if (view === 'forbidden')
    return (
      <PageLayout icon={Gauge} title="AI Risk">
        <RiskNoAccess what="AI Risk" />
      </PageLayout>
    );
  return <>{children}</>;
}

/**
 * The refusal for a person without AI Risk's manage cell, on the area and on its settings. Risk documents stay readable in
 * Knowledge (decided 2026-12-14), so it points there, but only for a person holding knowledge.view: Knowledge refuses
 * anyone else (Chat user, or a custom role without the cell).
 */
export function RiskNoAccess({ what }: { what: string }) {
  // The Knowledge page's own nav entry says what opening it needs, so the pointer follows any change to that gate.
  const allows = useNavAllows();
  const knowledge = navMatch(KNOWLEDGE)?.item;
  const readsKnowledge = !!knowledge && allows(knowledge.needs) === true;
  // The sentence claims risk documents are there, so it shows only when the person's list holds one.
  const seesRiskBase = useSeesRiskBase(readsKnowledge).data === true;
  return (
    <NoAccess
      what={what}
      needs={{ area: 'risk', action: 'manage' }}
      elsewhere={knowledge && readsKnowledge && seesRiskBase ? { says: 'The risk documents are readable in Knowledge.', label: 'Open Knowledge', href: knowledge.url } : undefined}
    />
  );
}

const KNOWLEDGE = '/data/knowledge';

/** Says the page's numbers are the fictional sample platform-service serves until a stored source replaces it. */
export function SampleSourceBadge({ source }: { source: 'sample' | 'stored' }) {
  if (source !== 'sample') return null;
  return (
    <Badge variant="outline" className="border-warning/40 text-warning-text" title="A fictional portfolio: no assessments are stored yet" data-testid="risk-sample-badge">
      Sample data
    </Badge>
  );
}

/** A count out of a total, as "3 of 5". */
/** A project's risk level, or the assessment form's words for a project with no level. */
export function ProjectLevelBadge({ level }: { level: RiskLevel | null | undefined }) {
  const form = useRiskAssessmentForm();
  return <ResidualBadge level={level ?? null} unrated={form.data?.unrated.label ?? '—'} />;
}

/** The words for a project's level on a stat card: the level, or the assessment form's words when it has none. */
export function useLevelWords() {
  const form = useRiskAssessmentForm();
  return (level: RiskLevel | null | undefined) =>
    (level && form.data?.levels.find((l) => l.value === level)?.label) || (level ? level : (form.data?.unrated.label ?? '—'));
}

export const outOf = (n: number, total: number) => `${n} of ${total}`;

/** A change against last quarter, signed, for a StatCard footer. */
export function change(n: number, unit: string): string {
  if (n === 0) return `No change since last quarter`;
  return `${n > 0 ? '+' : '−'}${Math.abs(n)} ${unit} since last quarter`;
}
