'use client';

import * as React from 'react';
import { CheckCircle2, CircleHelp, FileText, TriangleAlert } from 'lucide-react';
import { toast } from 'sonner';

import { Badge } from '@/components/ui/badge';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { RiskReviewStatusBadge } from '@/components/status-badges';
import { useCan } from '@/hooks/me-queries';
import { type RiskAssessmentDraft, useMakeRiskDraft, useRiskDraft } from '@/hooks/risk-queries';
import { ApiError } from '@/lib/api/contract';
import { cn } from '@/lib/utils';

import { outOf, SampleSourceBadge } from './risk-parts';

const EVIDENCE = {
  supported: { icon: CheckCircle2, words: 'Supported by its sources', className: 'text-success-text' },
  conflict: { icon: TriangleAlert, words: 'Sources disagree', className: 'text-warning-text' },
  none: { icon: CircleHelp, words: 'No source found: goes to the project as a question', className: 'text-muted-foreground' },
} as const;

/** The citation's anchor on the page, so a citation badge scrolls to its passage. */
const anchor = (citation: string) => `evidence-${citation.replace(/[^A-Za-z0-9]+/g, '-')}`;

/** One assessment's draft: its questions, the drafted risks of the open question with their citations, and the cited
 * passages. Everything comes from GET /v1/risk/assessments/{id}/draft. */
export function RiskDraftPage({ assessmentId }: { assessmentId: string }) {
  const q = useRiskDraft(assessmentId);
  if (q.isPending) return <PageLayout icon={FileText} title="Draft" backHref="/risk"><PageSkeleton statCards={0} tableRows={6} showToolbar={false} /></PageLayout>;
  // GET answers 404 until the assessment's first draft is made, so a 404 here is the "no draft yet" state.
  if (q.isError && q.error instanceof ApiError && q.error.status === 404) return <NoDraftYet assessmentId={assessmentId} />;
  if (q.isError)
    return (
      <PageLayout icon={FileText} title="Draft" backHref="/risk">
        <QueryError what="this draft" error={q.error} onRetry={() => void q.refetch()} retrying={q.isFetching} back={{ label: 'Portfolio', href: '/risk' }} testId="risk-draft-error" />
      </PageLayout>
    );
  const d = q.data;
  return (
    <PageLayout
      icon={FileText}
      title={`${d.kind} · ${d.title}`}
      description={`${d.projectName} · ${outOf(d.answered, d.total)} answered · ${d.documentsRead} documents read`}
      backHref={`/risk/hub/${d.projectId}`}
      badge={
        <>
          <RiskReviewStatusBadge status={d.status} />
          <SampleSourceBadge source={d.source} />
        </>
      }
    >
      <DraftBody d={d} />
    </PageLayout>
  );
}

/** 20 lowercase letters and digits after `rd_`, the shape the make route takes. */
const newDraftId = () => `rd_${Array.from(crypto.getRandomValues(new Uint8Array(20)), (b) => (b % 36).toString(36)).join('')}`;

/** An assessment with no draft yet. A risk admin can make it here; the draft id is kept until a make succeeds, so a
 * second press after a failure repeats the first make instead of asking Knowledge again. */
function NoDraftYet({ assessmentId }: { assessmentId: string }) {
  const make = useMakeRiskDraft(assessmentId);
  const canMake = useCan('access', 'manage') === true;
  const draftId = React.useRef<string | null>(null);
  const onMake = async () => {
    draftId.current ??= newDraftId();
    try {
      await make.mutateAsync(draftId.current);
      draftId.current = null;
    } catch (e) {
      toast.error('Couldn’t make the draft', { description: (e as Error).message });
    }
  };
  return (
    <PageLayout icon={FileText} title="Draft" backHref="/risk">
      {/* data-not-found names the read that answers 404 until the draft is made, so a walk takes it as this state. */}
      <div data-not-found={`/v1/risk/assessments/${assessmentId}/draft`}>
      <EmptyState
        icon={FileText}
        title="No draft yet"
        description={
          canMake
            ? 'Make the draft to answer each risk question from the project’s documents and the Policy library, with citations.'
            : 'A risk admin makes the draft. It then shows here.'
        }
        action={canMake ? { label: make.isPending ? 'Making the draft…' : 'Make the draft', onClick: () => void onMake(), disabled: make.isPending } : undefined}
        testId="risk-draft-empty"
      />
      </div>
    </PageLayout>
  );
}

function DraftBody({ d }: { d: RiskAssessmentDraft }) {
  const current = d.questions.find((x) => x.id === d.currentQuestionId);
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,16rem)_minmax(0,1fr)] xl:grid-cols-[minmax(0,16rem)_minmax(0,1fr)_minmax(0,20rem)]" data-testid="risk-draft">
      <Card className="min-w-0">
        <CardHeader>
          <CardTitle className="text-base font-medium">Questions</CardTitle>
        </CardHeader>
        <CardContent>
          <ol className="space-y-1" data-testid="risk-draft-questions">
            {d.questions.map((x) => (
              <li
                key={x.id}
                aria-current={x.id === d.currentQuestionId ? 'step' : undefined}
                className={cn('flex items-center gap-2 rounded-md px-2 py-1.5 text-sm', x.id === d.currentQuestionId && 'bg-accent text-accent-foreground')}
              >
                <span className="w-8 shrink-0 tabular-nums text-muted-foreground">{x.id}</span>
                <span className="min-w-0 flex-1 truncate">{x.title}</span>
                {x.status === 'approved' && <CheckCircle2 className="h-4 w-4 shrink-0 text-success-text" aria-label="Approved" />}
              </li>
            ))}
          </ol>
        </CardContent>
      </Card>

      <Card className="min-w-0">
        <CardHeader>
          <CardTitle className="text-base font-medium">{current ? `${current.id} · ${current.title}` : 'Draft risks'}</CardTitle>
          <CardDescription>Each risk in the house form, with the sources it was drafted from</CardDescription>
        </CardHeader>
        <CardContent>
          {d.risks.length === 0 ? (
            <EmptyState icon={FileText} title="Nothing drafted yet" description="Risks appear here once the drafting run reads the project's documents." testId="risk-draft-empty" />
          ) : (
            <ul className="space-y-4" data-testid="risk-draft-risks">
              {d.risks.map((r) => {
                const e = EVIDENCE[r.evidence];
                return (
                  <li key={r.id} className="space-y-2 rounded-lg border p-4">
                    <p className="text-sm">
                      <span className="font-medium">{r.risk}</span> {r.cause}, {r.consequence}.
                    </p>
                    <div className="flex flex-wrap items-center gap-2">
                      {r.citations.map((c) => (
                        <Badge key={c} variant="outline" asChild>
                          <a href={`#${anchor(c)}`} className="focus-visible:ring-2 focus-visible:ring-ring">
                            {c}
                          </a>
                        </Badge>
                      ))}
                      <span className={cn('inline-flex items-center gap-1 text-xs', e.className)}>
                        <e.icon className="h-3.5 w-3.5" aria-hidden />
                        {e.words}
                      </span>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </CardContent>
      </Card>

      <Card className="min-w-0 lg:col-span-2 xl:col-span-1">
        <CardHeader>
          <CardTitle className="text-base font-medium">Evidence</CardTitle>
          <CardDescription>The passages the citations point to</CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="space-y-4" data-testid="risk-draft-evidence">
            {d.evidence.map((x) => (
              <div key={x.citation} id={anchor(x.citation)} className="scroll-mt-24 space-y-1">
                <dt className="text-sm font-medium">{x.citation}</dt>
                <dd className="text-sm">{x.passage}</dd>
                <dd className="text-xs text-muted-foreground">{x.origin}</dd>
              </div>
            ))}
          </dl>
        </CardContent>
      </Card>
    </div>
  );
}
