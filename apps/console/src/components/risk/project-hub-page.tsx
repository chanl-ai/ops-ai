'use client';

import Link from 'next/link';
import type { ColumnDef } from '@tanstack/react-table';
import { AlertTriangle, BookOpen, FileText, FolderKanban, MessageCircleQuestion } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Progress } from '@/components/ui/progress';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { StatCard, StatCardGrid } from '@/components/shared/stat-card';
import { RiskBadge, RiskReviewStatusBadge } from '@/components/status-badges';
import { type RiskProjectHub, useAskRiskKnowledge, useRiskProjectHub } from '@/hooks/risk-queries';

import { AskBox } from './risk-actions';
import { outOf, SampleSourceBadge } from './risk-parts';

const CHANNEL_WORDS = { chat: 'Chat', email: 'Email', ops_ai: 'Assistant' } as const;
const WEIGHT_WORDS = { authoritative: 'Authoritative', regulation: 'Regulation', reference: 'Reference' } as const;

type Source = RiskProjectHub['sources'][number];
const sourceColumns: ColumnDef<Source>[] = [
  {
    accessorKey: 'name',
    header: 'Source',
    cell: ({ row }) => (
      <span className="inline-flex items-center gap-2 font-medium">
        <BookOpen className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />
        {row.original.name}
      </span>
    ),
    enableHiding: false,
  },
  { accessorKey: 'weight', header: 'Weight', cell: ({ row }) => <Badge variant={row.original.weight === 'authoritative' ? 'secondary' : 'outline'}>{WEIGHT_WORDS[row.original.weight]}</Badge> },
  { accessorKey: 'items', header: () => <div className="text-right">Items</div>, cell: ({ row }) => <div className="text-right tabular-nums">{row.original.items.toLocaleString()}</div> },
];

const when = (iso: string) => new Date(iso).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

/** One project's hub: its numbers, risk by category, documents by what triggers them, activity, its assessments and the
 * knowledge its drafts answer from. Everything comes from GET /v1/risk/projects/{id}/hub. */
export function RiskProjectHubPage({ projectId }: { projectId: string }) {
  const q = useRiskProjectHub(projectId);
  const back = { backHref: '/risk' };
  if (q.isPending) return <PageLayout icon={FolderKanban} title="Project" {...back}><PageSkeleton statCards={4} tableRows={4} showToolbar={false} /></PageLayout>;
  if (q.isError)
    return (
      <PageLayout icon={FolderKanban} title="Project" {...back}>
        <QueryError what="this project" error={q.error} onRetry={() => void q.refetch()} retrying={q.isFetching} back={{ label: 'Risk portfolio', href: '/risk' }} testId="risk-hub-error" />
      </PageLayout>
    );
  const h = q.data;
  return (
    <PageLayout
      icon={FolderKanban}
      title={h.project.name}
      description={`${h.project.businessLine}${h.project.usesAi ? ' · uses AI' : ''}`}
      badge={
        <>
          <RiskReviewStatusBadge status={h.project.status} />
          <SampleSourceBadge source={h.source} />
        </>
      }
      {...back}
    >
      <HubBody h={h} />
    </PageLayout>
  );
}

function HubBody({ h }: { h: RiskProjectHub }) {
  const s = h.stats;
  return (
    <div className="space-y-6" data-testid="risk-hub">
      <StatCardGrid>
        <StatCard label="Residual risk" value={s.residual[0].toUpperCase() + s.residual.slice(1)} icon={AlertTriangle} footer={{ text: `${s.aboveAppetite} above appetite` }} />
        <StatCard label="Risks" value={s.risks} icon={AlertTriangle} footer={{ text: `${s.internalRisks} internal, ${s.thirdPartyRisks} third-party` }} />
        <StatCard label="Documents approved" value={outOf(s.documentsApproved, s.documentsRequired)} icon={FileText} footer={{ text: `${s.documentsInReview} in review, ${s.documentsDrafting} drafting` }} />
        <StatCard label="Open questions" value={s.openQuestions} icon={MessageCircleQuestion} footer={{ text: `${s.questionsWaitingOnProject} waiting on the project` }} />
      </StatCardGrid>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card className="min-w-0">
          <CardHeader>
            <CardTitle className="text-base font-medium">Assessments</CardTitle>
          </CardHeader>
          <CardContent>
            {h.assessments.length === 0 ? (
              <EmptyState icon={FileText} title="No assessments yet" description="An assessment starts once the project is scoped." testId="risk-assessments-empty" />
            ) : (
              <ul className="divide-y" data-testid="risk-assessments">
                {h.assessments.map((a) => (
                  <li key={a.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-3">
                    <div className="min-w-0 flex-1">
                      <Link href={`/risk/assessments/${a.id}/draft`} className="text-sm font-medium hover:underline focus-visible:ring-2 focus-visible:ring-ring" data-testid={`risk-assessment-link-${a.id}`}>
                        {a.kind} · {a.title}
                      </Link>
                      <p className="text-xs tabular-nums text-muted-foreground">{outOf(a.answered, a.total)} questions answered</p>
                    </div>
                    <RiskReviewStatusBadge status={a.status} />
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        <Card className="min-w-0">
          <CardHeader>
            <CardTitle className="text-base font-medium">Risk by category</CardTitle>
          </CardHeader>
          <CardContent>
            <ul className="divide-y" data-testid="risk-hub-categories">
              {h.categories.map((c) => (
                <li key={c.name} className="flex items-center gap-3 py-2 text-sm">
                  <span className="min-w-0 flex-1 truncate">{c.name}</span>
                  <span className="tabular-nums text-muted-foreground">{c.risks}</span>
                  <RiskBadge risk={c.residual} />
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>

        <Card className="min-w-0">
          <CardHeader>
            <CardTitle className="text-base font-medium">Documents</CardTitle>
            <CardDescription>Approved, by what made them required</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {h.documentGroups.map((g) => (
              <div key={g.trigger} className="space-y-1.5">
                <div className="flex items-center justify-between gap-3 text-sm">
                  <span className="min-w-0 truncate">{g.trigger}</span>
                  <span className="tabular-nums text-muted-foreground">{outOf(g.approved, g.required)}</span>
                </div>
                <Progress value={g.required ? (100 * g.approved) / g.required : 0} aria-label={`${g.trigger}: ${outOf(g.approved, g.required)} approved`} />
              </div>
            ))}
          </CardContent>
        </Card>

        <Card className="min-w-0">
          <CardHeader>
            <CardTitle className="text-base font-medium">Latest activity</CardTitle>
          </CardHeader>
          <CardContent>
            {h.activity.length === 0 ? (
              <EmptyState icon={MessageCircleQuestion} title="No activity yet" description="Answers and changes from the project team show here." testId="risk-activity-empty" />
            ) : (
              <ul className="divide-y" data-testid="risk-activity">
                {h.activity.map((a) => (
                  <li key={`${a.at}-${a.person}`} className="space-y-0.5 py-3 text-sm">
                    <p>
                      <span className="font-medium">{a.person}</span> {a.text}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {CHANNEL_WORDS[a.channel]} · <time dateTime={a.at}>{when(a.at)}</time>
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>

      <KnowledgeAsk />

      <Card>
        <CardHeader>
          <CardTitle className="text-base font-medium">Knowledge the drafts answer from</CardTitle>
          <CardDescription>Policies and the taxonomy outrank past assessments</CardDescription>
        </CardHeader>
        <CardContent>
          <div data-testid="risk-sources">
            <DataTableWithViews columns={sourceColumns} data={h.sources} getRowId={(x) => x.name} hideToolbar hideViewSwitcher hidePaginationOnOnePage rowNoun="source" />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

/** Asks the team's risk knowledge in plain words (risk.run); every line of the answer cites its passage. */
function KnowledgeAsk() {
  const ask = useAskRiskKnowledge();
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base font-medium">Ask the risk knowledge</CardTitle>
        <CardDescription>Answers cite the policy, standard or past assessment they come from</CardDescription>
      </CardHeader>
      <CardContent>
        <AskBox label="Question" placeholder="Does a vendor that changes its model provider need a new assessment?" ask={ask} testId="risk-hub-ask" />
      </CardContent>
    </Card>
  );
}
