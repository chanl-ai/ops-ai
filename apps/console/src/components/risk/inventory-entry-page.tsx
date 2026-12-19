'use client';

import type * as React from 'react';
import Link from 'next/link';
import { Scale } from 'lucide-react';

import { PageLayout } from '@/components/page-layout';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { useRiskInventoryEntry } from '@/hooks/risk-queries';
import { dateOnly } from '@/lib/format';

import { INVENTORY_KIND_LABEL, INVENTORY_SOURCE_LABEL, InventoryRisk } from './inventory-page';

const SUBJECT_HREF = { agent: '/build/agents', workflow: '/build/workflows' } as const;

/**
 * One AI system in the inventory: what it is, who answers for it and its risk level. Its documents, assessments and Ask
 * live on its risk project, which this page links to.
 */
export function InventoryEntryPage({ id }: { id: string }) {
  const q = useRiskInventoryEntry(id);
  const back = { href: '/govern/models' };
  if (q.isPending) return <PageSkeleton tableRows={4} />;
  if (q.isError || !q.data)
    return (
      <PageLayout icon={Scale} title="AI system" backHref={back.href}>
        <QueryError what="this AI system" onRetry={() => q.refetch()} error={q.error} retrying={q.isFetching} />
      </PageLayout>
    );
  const e = q.data;
  const subject = e.subject && e.subject.kind in SUBJECT_HREF ? `${SUBJECT_HREF[e.subject.kind as keyof typeof SUBJECT_HREF]}/${e.subject.id}` : null;
  const fields: [string, React.ReactNode][] = [
    ['Kind', e.kind ? INVENTORY_KIND_LABEL[e.kind] : 'Other'],
    ['Source', INVENTORY_SOURCE_LABEL[e.source]],
    ['Provider', e.provider ?? '—'],
    ['Model', e.model ? <code className="font-mono">{e.model}</code> : '—'],
    ['Version', e.version ?? '—'],
    ['Owner', e.owner ?? '—'],
    ['Business line', e.businessLine ?? '—'],
    ['Risk level', <InventoryRisk key="risk" level={e.riskLevel} />],
    ['Added', <span key="added" className="tabular-nums">{dateOnly(e.createdAt)}</span>],
  ];
  return (
    <PageLayout icon={Scale} title={e.name} backHref={back.href}>
      <Card data-testid="inventory-entry">
        <CardHeader>
          <CardTitle className="text-base font-medium">Details</CardTitle>
          <CardDescription>What it is and who answers for it. Its documents and assessments are on its risk project.</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <dl className="grid grid-cols-1 gap-x-6 gap-y-3 text-sm sm:grid-cols-[10rem_1fr]">
            {fields.map(([label, value]) => (
              <div key={label} className="contents">
                <dt className="text-muted-foreground">{label}</dt>
                <dd className="min-w-0 break-words">{value}</dd>
              </div>
            ))}
          </dl>
          <div className="flex flex-wrap gap-4 text-sm">
            <Link href={`/risk/hub/${e.id}`} className="underline underline-offset-4" data-testid="inventory-entry-project">
              Open its risk project
            </Link>
            {subject && (
              <Link href={subject} className="underline underline-offset-4" data-testid="inventory-entry-subject">
                Open the {e.subject?.kind}
              </Link>
            )}
          </div>
        </CardContent>
      </Card>
    </PageLayout>
  );
}
