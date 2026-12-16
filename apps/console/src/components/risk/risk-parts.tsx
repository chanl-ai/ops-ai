'use client';

import { notFound } from 'next/navigation';
import type { ReactNode } from 'react';
import { Gauge } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { PageLayout } from '@/components/page-layout';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { NoAccess } from '@/components/shared/query-states';
import { useFlagState } from '@/hooks/flag-queries';
import { useCan } from '@/hooks/me-queries';
import { riskAreaView } from '@/lib/risk-gate';

/**
 * A Risk page exists only while the install turns risk_area on; with it off the page is not found. With it on, a person
 * without access.manage in the team (the cell platform-service checks on every Risk route) gets the no-access page.
 */
export function RiskAreaGate({ children }: { children: ReactNode }) {
  const view = riskAreaView(useFlagState('risk_area'), useCan('access', 'manage'));
  if (view === 'loading') return <PageSkeleton statCards={4} tableRows={5} />;
  if (view === 'missing') notFound();
  if (view === 'forbidden')
    return (
      <PageLayout icon={Gauge} title="AI Risk">
        {/* Risk documents stay readable in Knowledge for members (decided 2026-12-14), so the refusal says where. */}
        <NoAccess
          what="AI Risk"
          needs={{ area: 'access', action: 'manage' }}
          also="The risk documents are readable in Knowledge."
          back={{ label: 'Open Knowledge', href: '/data/knowledge' }}
        />
      </PageLayout>
    );
  return <>{children}</>;
}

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
export const outOf = (n: number, total: number) => `${n} of ${total}`;

/** A change against last quarter, signed, for a StatCard footer. */
export function change(n: number, unit: string): string {
  if (n === 0) return `No change since last quarter`;
  return `${n > 0 ? '+' : '−'}${Math.abs(n)} ${unit} since last quarter`;
}
