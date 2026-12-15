'use client';

import Link from 'next/link';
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
        <div className="flex flex-col items-center gap-4" data-testid="risk-no-access">
          <NoAccess what="AI Risk" needs={{ area: 'access', action: 'manage' }} />
          {/* Each project's documents are a knowledge base in the team, so a member reads them in Knowledge. */}
          <p className="max-w-prose text-center text-sm text-muted-foreground">
            Risk project documents stay readable in Knowledge, as “Risk:” and the project’s name.{' '}
            <Link href="/data/knowledge" className="underline underline-offset-4" data-testid="risk-no-access-knowledge">
              Open Knowledge
            </Link>
          </p>
        </div>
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
