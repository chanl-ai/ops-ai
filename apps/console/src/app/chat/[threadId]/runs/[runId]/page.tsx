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
import { STEP_KIND, StepsTable, tokensText, tookText, traceStepColumns, traceStepRowId } from '@/components/workflows/run-journal/steps-table';
import { useAgent } from '@/hooks/queries';
import { type TraceStep, useRunTrace } from '@/hooks/trace-queries';
import { useDocumentTitle } from '@/hooks/use-document-title';
import { capReached } from '@/lib/tool-use';

/** "3 model calls · 1,240 tokens", as the server counted them. */
const usageLine = (u: { calls: number; inputTokens: number; outputTokens: number }) =>
  `${u.calls} model ${u.calls === 1 ? 'call' : 'calls'} · ${(u.inputTokens + u.outputTokens).toLocaleString('en-CA')} tokens`;

/** "plan_first" as a person reads it: "Plan first". */
const words = (w: string) => w.replace(/[_-]+/g, ' ').replace(/^./, (c) => c.toUpperCase());

/**
 * One chat turn's run: the loop it ran on, why it stopped and every step in order, read back from the thread's event
 * log. Nothing here is added up in the browser; the server answers each figure.
 */
export default function RunTracePage() {
  const { threadId, runId } = useParams<{ threadId: string; runId: string }>();
  // One kind picked in the Step filter is read from the server (?kind=), so a long run is not filtered in the browser.
  const [kind, setKind] = React.useState<TraceStep['kind'] | undefined>();
  const query = useRunTrace(threadId, runId, kind);
  const trace = query.data;
  const onFilters = React.useCallback((f: { id: string; value: unknown }[]) => {
    const picked = (f.find((x) => x.id === 'kind')?.value as TraceStep['kind'][] | undefined) ?? [];
    setKind(picked.length === 1 ? picked[0] : undefined);
  }, []);
  const kinds = React.useMemo(() => Object.entries(STEP_KIND).map(([value, label]) => ({ value, label })), []);
  const agent = useAgent(trace?.agentId ?? '');
  const [open, setOpen] = React.useState<number | null>(null);
  useDocumentTitle('Run trace');
  const step = open === null ? null : (trace?.steps[open] ?? null);

  return (
    <PageLayout
      icon={ListTree}
      title="Run trace"
      description={trace ? `${agent.data?.name ?? 'The agent'}${trace.agentVersion ? ` · version ${trace.agentVersion}` : ''}${trace.loop ? ` · loop: ${words(trace.loop)}` : ''}` : 'Every step of one turn, in order.'}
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
          <StatCardGrid columns={4}>
            <StatCard label="Loop" value={trace?.loop ? words(trace.loop) : '—'} loading={query.isPending} />
            <StatCard label="Stopped because" value={trace ? (trace.stopReason ? words(trace.stopReason) : 'Still running') : '—'} loading={query.isPending} />
            <StatCard label="Cost" value={trace?.usage?.cost ?? '—'} description={trace?.usage ? usageLine(trace.usage) : undefined} loading={query.isPending} />
            <StatCard label="Budget" value={trace?.budgetUsd != null ? `$${trace.budgetUsd}` : 'None set'} loading={query.isPending} />
          </StatCardGrid>
          {!trace ? (
            <div className="flex flex-col gap-2" data-testid="trace-loading" aria-busy>
              {[0, 1, 2, 3].map((i) => (
                <Skeleton key={i} className="h-10 w-full" />
              ))}
            </div>
          ) : (
            <StepsTable
              steps={trace.steps}
              columns={traceStepColumns}
              rowId={traceStepRowId}
              onOpen={setOpen}
              filters={[{ column: 'kind', title: 'Step', options: kinds, searchable: false }]}
              onColumnFiltersChange={onFilters}
              emptyState={
                kind ? (
                  <ListEmpty icon={ListTree} noun="steps" filtered description={`No ${STEP_KIND[kind].toLowerCase()} steps in this run.`} />
                ) : (
                  <ListEmpty icon={ListTree} noun="steps" filtered={false} description="The run has started and has not made a model call. Steps appear here as they happen." />
                )
              }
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
            <Section title="Took">
              {tookText(step.durationMs)}
              {step.usage ? ` · ${tokensText(step.usage)}` : ''}
              {step.replayed ? ' · replayed from an earlier result' : ''}
            </Section>
            {step.input != null && (
              <Section title="Input">
                <JsonBlock value={step.input} wrap />
              </Section>
            )}
            {step.output != null && (
              <Section title="Output">
                <JsonBlock value={step.output} wrap />
              </Section>
            )}
            <Section title="Detail">
              {capReached(step.detail) && (
                <p className="mb-2 text-sm text-warning-text" data-testid="trace-tool-search-limit-detail">
                  Tool search limit reached: the agent used all of its tool searches for this reply.
                </p>
              )}
              <JsonBlock value={step.detail ?? null} wrap />
            </Section>
          </div>
        )}
      </DetailSheet>
    </PageLayout>
  );
}
