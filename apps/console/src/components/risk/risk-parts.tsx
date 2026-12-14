'use client';

import { notFound } from 'next/navigation';
import type { ReactNode } from 'react';

import { Badge } from '@/components/ui/badge';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { useFlagState } from '@/hooks/flag-queries';
import { useCan } from '@/hooks/me-queries';
import { riskAreaView } from '@/lib/risk-gate';

/**
 * A Risk page exists only while the install turns risk_area on and the person holds access.manage in the team, as
 * platform-service checks on every Risk route; otherwise it is not found, the same page whichever is missing.
 */
export function RiskAreaGate({ children }: { children: ReactNode }) {
  const view = riskAreaView(useFlagState('risk_area'), useCan('access', 'manage'));
  if (view === 'loading') return <PageSkeleton statCards={4} tableRows={5} />;
  if (view === 'missing') notFound();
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
