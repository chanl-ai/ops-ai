'use client';

import * as React from 'react';
import Link from 'next/link';
import { useParams } from 'next/navigation';
import { ListTree, MessagesSquare } from 'lucide-react';

import { PageLayout } from '@/components/page-layout';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { JsonBlock } from '@/components/shared/json-block';
import { ListEmpty, QueryError } from '@/components/shared/query-states';
import { StatCard, StatCardGrid } from '@/components/shared/stat-card';
import { Section } from '@/components/shared/surface';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { RunStatus } from '@/components/workflows/run-journal/run-status';
import { STEP_KIND, TraceStepsTable, tookText } from '@/components/workflows/run-journal/trace-steps-table';
import { useAgent } from '@/hooks/queries';
import { useRunTrace } from '@/hooks/trace-queries';
import { useDocumentTitle } from '@/hooks/use-document-title';

/** "plan_first" as a person reads it: "Plan first". */
const words = (w: string) => w.replace(/[_-]+/g, ' ').replace(/^./, (c) => c.toUpperCase());

/**
 * One chat turn's run: the loop it ran on, why it stopped and every step in order, read back from the thread's event
 * log. Nothing here is added up in the browser; the server answers each figure.
 */
export default function RunTracePage() {
  const { threadId, runId } = useParams<{ threadId: string; runId: string }>();
  const query = useRunTrace(threadId, runId);
  const trace = query.data;
  const agent = useAgent(trace?.agentId ?? '');
  const [open, setOpen] = React.useState<number | null>(null);
  useDocumentTitle('Run trace');
  const step = open === null ? null : (trace?.steps[open] ?? null);

  return (
    <PageLayout
      icon={ListTree}
      title="Run trace"
      description={trace ? `${agent.data?.name ?? 'The agent'}${trace.loop ? ` · loop: ${words(trace.loop)}` : ''}` : 'Every step of one turn, in order.'}
      backHref={`/chat/${threadId}`}
      actions={
        <Button variant="outline" asChild>
          <Link href={`/chat/${threadId}`}>
            <MessagesSquare className="size-4" /> Open conversation
          </Link>
        </Button>
      }
    >
      {query.isError ? (
        <QueryError what="this run" onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error} back={{ label: 'Back to the conversation', href: `/chat/${threadId}` }} />
      ) : (
        <div className="flex flex-col gap-6">
          <StatCardGrid columns={3}>
            <StatCard label="Steps" value={trace ? String(trace.steps.length) : '—'} loading={query.isPending} />
            <StatCard label="Loop" value={trace?.loop ? words(trace.loop) : '—'} loading={query.isPending} />
            <StatCard label="Stopped because" value={trace ? (trace.stopReason ? words(trace.stopReason) : 'Still running') : '—'} loading={query.isPending} />
          </StatCardGrid>
          {!trace ? (
            <div className="flex flex-col gap-2" data-testid="trace-loading" aria-busy>
              {[0, 1, 2, 3].map((i) => (
                <Skeleton key={i} className="h-10 w-full" />
              ))}
            </div>
          ) : (
            <TraceStepsTable
              steps={trace.steps}
              onOpen={setOpen}
              emptyState={<ListEmpty icon={ListTree} noun="steps" filtered={false} description="The run has started and has not made a model call. Steps appear here as they happen." />}
            />
          )}
        </div>
      )}
      <DetailSheet
        open={!!step}
        onOpenChange={(o) => !o && setOpen(null)}
        title={step ? STEP_KIND[step.kind] : ''}
        description={step?.title}
        tags={step?.status ? <RunStatus status={step.status} /> : undefined}
        scrollKey={step?.index}
        testId="trace-step-sheet"
      >
        {step && (
          <div className="flex flex-col gap-4">
            <Section title="Took">{tookText(step.durationMs)}</Section>
            <Section title="Detail">
              <JsonBlock value={step.detail ?? null} wrap />
            </Section>
          </div>
        )}
      </DetailSheet>
    </PageLayout>
  );
}
