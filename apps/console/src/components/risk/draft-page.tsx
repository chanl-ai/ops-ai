'use client';

import { useState } from 'react';
import { Check, CheckCircle2, CircleHelp, FileText, MessageCircleQuestion, PenLine, RefreshCw, TriangleAlert } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { LoadingButton } from '@/components/shared/loading-button';
import { LockedReason } from '@/components/shared/locked-reason';
import { QueryError } from '@/components/shared/query-states';
import { SaveProblem } from '@/components/shared/save-problem';
import { RiskReviewStatusBadge } from '@/components/status-badges';
import { useCanInTeam } from '@/hooks/me-queries';
import { type RiskAssessmentDraft, type RiskCitation, useAcceptRisk, useAskDraftQuestion, useRegenerateRisk, useRewriteRisk, useRiskDraft } from '@/hooks/risk-queries';
import { cn } from '@/lib/utils';

import { AskBox, citedAt, NotSavedNotice, QUESTION_MAX, RewriteDialog } from './risk-actions';
import { outOf, SampleSourceBadge } from './risk-parts';

const EVIDENCE = {
  supported: { icon: CheckCircle2, words: 'Supported by its sources', className: 'text-success-text' },
  conflict: { icon: TriangleAlert, words: 'Sources disagree', className: 'text-warning-text' },
  none: { icon: CircleHelp, words: 'No source found: goes to the project as a question', className: 'text-muted-foreground' },
} as const;

/** The citation's anchor on the page, so a citation badge scrolls to its passage. */
const anchor = (n: number) => `evidence-${n}`;

type DraftRisk = RiskAssessmentDraft['risks'][number];

/** One assessment's draft: its questions, the drafted risks of the open question with their citations and actions
 * (accept, rewrite, regenerate), a question box about the open question, and the cited passages. Reads GET
 * /v1/risk/assessments/{id}/draft; each action holds its own risk cell in the acting team. */
export function RiskDraftPage({ assessmentId }: { assessmentId: string }) {
  const q = useRiskDraft(assessmentId);
  if (q.isPending) return <PageLayout icon={FileText} title="Draft" backHref="/risk"><PageSkeleton statCards={0} tableRows={6} showToolbar={false} /></PageLayout>;
  if (q.isError)
    return (
      <PageLayout icon={FileText} title="Draft" backHref="/risk">
        <QueryError what="this draft" error={q.error} onRetry={() => void q.refetch()} retrying={q.isFetching} back={{ label: 'Risk portfolio', href: '/risk' }} testId="risk-draft-error" />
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

function DraftBody({ d }: { d: RiskAssessmentDraft }) {
  const current = d.questions.find((x) => x.id === d.currentQuestionId);
  // A risk with no evidence is sent to the question box below; `n` remounts the box with the new text.
  const [sent, setSent] = useState<{ text: string; n: number } | null>(null);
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
              {d.risks.map((r) => (
                <DraftRiskItem key={r.id} assessmentId={d.id} risk={r} onSendAsQuestion={(text) => setSent((s) => ({ text, n: (s?.n ?? 0) + 1 }))} />
              ))}
            </ul>
          )}
          {current && <QuestionAsk key={sent?.n ?? 0} assessmentId={d.id} questionId={current.id} initial={sent?.text} />}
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
              <div key={x.n} id={anchor(x.n)} className="scroll-mt-24 space-y-1">
                <dt className="flex items-start gap-2 text-sm font-medium">
                  <Badge variant="outline" className="h-5 shrink-0 tabular-nums">
                    {x.n}
                  </Badge>
                  <span className="min-w-0 break-words">{x.title}</span>
                </dt>
                <dd className="text-sm break-words">{x.snippet}</dd>
                <dd className="text-xs text-muted-foreground">
                  {x.section}
                  {x.page ? ` · p.${x.page}` : ''}
                </dd>
              </div>
            ))}
          </dl>
        </CardContent>
      </Card>
    </div>
  );
}

function CitationBadges({ citations }: { citations: RiskCitation[] }) {
  return (
    <>
      {citations.map((c) => (
        <Badge key={c.n} variant="outline" asChild>
          <a href={`#${anchor(c.n)}`} title={citedAt(c)} className="max-w-full truncate focus-visible:ring-2 focus-visible:ring-ring">
            {c.title}
          </a>
        </Badge>
      ))}
    </>
  );
}

/** A drafted risk with Accept (risk.decide), Rewrite and Regenerate (risk.edit). On sample data a rewrite or
 * regenerate shows its new version here and an accept marks it, each with a Not saved notice; the draft is unchanged. */
function DraftRiskItem({ assessmentId, risk, onSendAsQuestion }: { assessmentId: string; risk: DraftRisk; onSendAsQuestion: (text: string) => void }) {
  const canRun = useCanInTeam('risk', 'run');
  const canDecide = useCanInTeam('risk', 'decide');
  const canEdit = useCanInTeam('risk', 'edit');
  const accept = useAcceptRisk(assessmentId);
  const rewrite = useRewriteRisk(assessmentId);
  const regenerate = useRegenerateRisk(assessmentId);
  const [rewriting, setRewriting] = useState(false);
  // Whichever of rewrite and regenerate was sent last is the version shown.
  const changed = regenerate.submittedAt >= rewrite.submittedAt ? (regenerate.data ?? rewrite.data) : (rewrite.data ?? regenerate.data);
  const shown = changed?.risk ?? risk;
  const e = EVIDENCE[shown.evidence];
  const sample = [accept.data?.source, rewrite.data?.source, regenerate.data?.source].includes('sample');
  const busy = accept.isPending || rewrite.isPending || regenerate.isPending;
  // The service refuses an accept on a risk with no evidence; it goes to the business as a question instead.
  const unsupported = shown.evidence === 'none';
  return (
    <li className="min-w-0 space-y-3 rounded-lg border p-4" data-testid={`risk-draft-risk-${risk.id}`}>
      <p className="text-sm break-words">
        <span className="font-medium">{shown.risk}</span> {shown.cause}, {shown.consequence}.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <CitationBadges citations={shown.citations} />
        <span className={cn('inline-flex items-center gap-1 text-xs', e.className)}>
          <e.icon className="h-3.5 w-3.5" aria-hidden />
          {e.words}
        </span>
        {accept.data && (
          <Badge variant="secondary" data-testid={`risk-accepted-${risk.id}`}>
            <Check className="size-3" aria-hidden />
            Accepted
          </Badge>
        )}
      </div>
      <div className="flex flex-wrap gap-2" data-testid={`risk-actions-${risk.id}`}>
        {unsupported ? (
          canRun === false ? (
            <LockedReason area="risk" action="run" label="Send question" size="sm" />
          ) : (
            <Button
              size="sm"
              variant="outline"
              disabled={canRun !== true}
              onClick={() => onSendAsQuestion(`Is there evidence for this risk: ${shown.risk} ${shown.cause}, ${shown.consequence}?`.slice(0, QUESTION_MAX))}
              title="Send as a question to the business"
              data-testid={`risk-send-question-${risk.id}`}
            >
              <MessageCircleQuestion className="size-4" />
              Send question
            </Button>
          )
        ) : canDecide === false ? (
          <LockedReason area="risk" action="decide" label="Accept" size="sm" />
        ) : (
          <LoadingButton size="sm" isLoading={accept.isPending} loadingText="Accepting…" disabled={busy || canDecide !== true || Boolean(accept.data)} onClick={() => accept.mutate(risk.id)} data-testid={`risk-accept-${risk.id}`}>
            <Check className="size-4" />
            Accept
          </LoadingButton>
        )}
        {unsupported ? null : canEdit === false ? (
          <>
            <LockedReason area="risk" action="edit" label="Rewrite" size="sm" />
            <LockedReason area="risk" action="edit" label="Regenerate" size="sm" />
          </>
        ) : (
          <>
            <Button size="sm" variant="outline" disabled={busy || canEdit !== true} onClick={() => setRewriting(true)} data-testid={`risk-rewrite-${risk.id}`}>
              <PenLine className="size-4" />
              Rewrite
            </Button>
            <LoadingButton size="sm" variant="outline" isLoading={regenerate.isPending} loadingText="Regenerating…" disabled={busy || canEdit !== true} onClick={() => regenerate.mutate(risk.id)} data-testid={`risk-regenerate-${risk.id}`}>
              <RefreshCw className="size-4" />
              Regenerate
            </LoadingButton>
          </>
        )}
      </div>
      <SaveProblem error={accept.error ?? regenerate.error} />
      {sample && <NotSavedNotice testId={`risk-not-saved-${risk.id}`} />}
      <RewriteDialog
        open={rewriting}
        onOpenChange={(open) => {
          setRewriting(open);
          if (!open && rewrite.isError) rewrite.reset();
        }}
        riskTitle={risk.risk}
        pending={rewrite.isPending}
        error={rewrite.error}
        onRewrite={(instruction) => rewrite.mutate({ riskId: risk.id, instruction }, { onSuccess: () => setRewriting(false) })}
      />
    </li>
  );
}

/** A question about the open question, answered with cited passages (risk.run); keeps nothing. */
function QuestionAsk({ assessmentId, questionId, initial }: { assessmentId: string; questionId: string; initial?: string }) {
  const ask = useAskDraftQuestion(assessmentId);
  return (
    <div className="mt-6 border-t pt-4">
      <AskBox
        label={`Ask about ${questionId}`}
        placeholder="Which sources say the vendor can change its model?"
        ask={{ ...ask, mutate: (question: string) => ask.mutate({ questionId, question }) }}
        testId="risk-draft-ask"
        initial={initial}
      />
    </div>
  );
}
