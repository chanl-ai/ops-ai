'use client';

import * as React from 'react';
import Link from 'next/link';
import type { ColumnDef } from '@tanstack/react-table';
import { AlertTriangle, BookOpen, ChartBar, FileText, FolderKanban, MessageCircleQuestion, Pencil } from 'lucide-react';

import { documentCore } from '@/components/knowledge/document-core';
import { KbDocumentsTab } from '@/components/knowledge/kb-documents-tab';
import { KbSourcesTab } from '@/components/knowledge/kb-sources-tab';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Progress } from '@/components/ui/progress';
import { TabsList, TabsTrigger } from '@/components/ui/tabs';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { PageLayout } from '@/components/page-layout';
import { BuilderFieldset } from '@/components/shared/builder-only';
import { EmptyState } from '@/components/shared/empty-state';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { PageTabPanel, PageTabs } from '@/components/shared/page-tabs';
import { QueryError } from '@/components/shared/query-states';
import { StatCard, StatCardGrid } from '@/components/shared/stat-card';
import { RiskBadge, RiskReviewStatusBadge } from '@/components/status-badges';
import { useKnowledgeBase } from '@/hooks/knowledge-queries';
import { useCan, useCanBuild } from '@/hooks/me-queries';
import { type RiskProjectHub, useAskRiskProject, useRiskProjectHub } from '@/hooks/risk-queries';
import { useTabParam } from '@/hooks/use-tab-param';
import { ApiError } from '@/lib/api/contract';
import { count } from '@/lib/format';
import { projectLine, subjectWords } from '@/lib/risk-project-words';

import { AssessmentTab } from './assessment-tab';
import { DeleteProjectButton } from './delete-project-button';
import { DownloadEvidenceButton } from './download-evidence-button';
import { EditProjectDialog } from './edit-project-dialog';
import { SendSignOffButton } from './send-sign-off-button';
import { type AskClosed, RiskAskSheet, useReopenAsk } from './risk-ask-sheet';
import { outOf, SampleSourceBadge, useLevelWords } from './risk-parts';
import { RisksTab } from './risks-tab';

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

/** A project whose base was deleted in Knowledge: no route makes it again yet, so the page says so and sends the
 * person back to the Portfolio rather than to an admin who cannot help either. */
const DOCUMENTS_GONE: AskClosed = {
  message: 'This project’s documents were deleted in Knowledge. They cannot be restored yet, so nothing can be asked here.',
  action: { label: 'Back to the Portfolio', href: '/risk' },
  testId: 'risk-ask-documents-gone',
};

const when = (iso: string) => new Date(iso).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

/** One project's hub: its numbers, risk by category, documents by what triggers them, activity, its assessments and the
 * knowledge its drafts answer from. Everything comes from GET /v1/risk/projects/{id}/hub. */
export function RiskProjectHubPage({ projectId }: { projectId: string }) {
  const q = useRiskProjectHub(projectId);
  // The tabs exist only for a saved project, which has a base of its own; a sample project keeps today's single page.
  const kbId = q.data?.source === 'stored' ? (q.data.kbId ?? null) : null;
  const kb = useKnowledgeBase(kbId ?? '', kbId !== null);
  const teamCanBuild = useCanBuild();
  const [tab, setTab] = useTabParam(TABS, kbId ? 'documents' : 'overview');
  const [asking, setAsking] = React.useState(false);
  const [editing, setEditing] = React.useState(false);
  // The same people who may create a project may change one; a saved project is the only kind that can be edited.
  const canEdit = useCan('risk', 'manage') === true && q.data?.source === 'stored';
  const ask = useAskRiskProject(projectId);
  useReopenAsk(() => setAsking(true), projectId);
  const back = { backHref: '/risk' };
  if (q.isPending) return <PageLayout icon={FolderKanban} title="Project" {...back}><PageSkeleton statCards={4} tableRows={4} showToolbar={false} /></PageLayout>;
  if (q.isError)
    return (
      <PageLayout icon={FolderKanban} title="Project" {...back}>
        <QueryError what="this project" error={q.error} onRetry={() => void q.refetch()} retrying={q.isFetching} back={{ label: 'Portfolio', href: '/risk' }} testId="risk-hub-error" />
      </PageLayout>
    );
  const h = q.data;
  const badge = (
    <>
      <RiskReviewStatusBadge status={h.project.status} />
      <SampleSourceBadge source={h.source} />
    </>
  );
  if (kbId === null)
    return (
      <PageLayout icon={FolderKanban} title={h.project.name} description={`${h.project.businessLine}${h.project.usesAi ? ' · uses AI' : ''}`} badge={badge} {...back}>
        <HubBody h={h} />
      </PageLayout>
    );

  const subject = subjectWords(h.subject);
  // The base's own edit flag decides who can add documents; the team's permission stands in until the base loads.
  const canBuild = kb.data?.canEdit ?? teamCanBuild;
  // The project's own base answers 404 only once it was deleted: the team's admin made it, and a person who may not
  // read knowledge bases gets 403.
  const gone = kb.isError && kb.error instanceof ApiError && kb.error.status === 404;
  return (
    <PageTabs value={tab} onValueChange={(t) => setTab(t as Tab)}>
      <RiskAskSheet
        open={asking}
        onOpenChange={setAsking}
        title={`Ask about ${h.project.name}`}
        description="Answers from this project’s documents and the Policy library. Nothing is saved."
        ask={ask}
        memoryKey={`project:${projectId}`}
        testId="risk-ask-project-sheet"
        closed={gone ? DOCUMENTS_GONE : undefined}
        closes={{ project_base_deleted: DOCUMENTS_GONE }}
      />
      {canEdit && <EditProjectDialog projectId={projectId} open={editing} onOpenChange={setEditing} ownerName={h.project.owner} subjectName={subject} />}
      <PageLayout
        icon={FolderKanban}
        title={h.project.name}
        actions={
          // The buttons go straight into the layout's actions row, which wraps them on a phone; a wrapper of our own would
          // hold them on one line and push the last ones off the screen at 390.
          <>
            {canEdit && (
              <Button variant="outline" onClick={() => setEditing(true)} data-testid="risk-edit-project-open">
                <Pencil className="size-4" aria-hidden /> Edit project
              </Button>
            )}
            {canEdit && <SendSignOffButton projectId={projectId} name={h.project.name} status={h.project.status} />}
            <DeleteProjectButton projectId={projectId} name={h.project.name} />
            {h.source === 'stored' && <DownloadEvidenceButton projectId={projectId} />}
            <Button onClick={() => setAsking(true)} title="Ask about this project" data-testid="risk-ask-project">
              <MessageCircleQuestion className="size-4" aria-hidden /> Ask project
            </Button>
          </>
        }
        description={
          <span data-testid="risk-hub-line">
            {projectLine(h.project, true)}
            {subject && ` · ${subject}`}
            {h.project.owner && <span data-testid="risk-hub-owner">{` · Owner ${h.project.owner}`}</span>}
          </span>
        }
        badge={badge}
        tabs={
          <TabsList>
            {TABS.map((t) => (
              <TabsTrigger key={t} value={t}>
                {TAB_WORDS[t]}
                {t === 'documents' && kb.data && <span className="ml-1 text-muted-foreground tabular-nums">{count(kb.data.stats.documents)}</span>}
                {t === 'sources' && kb.data && <span className="ml-1 text-muted-foreground tabular-nums">{count(kb.data.sources.length)}</span>}
              </TabsTrigger>
            ))}
          </TabsList>
        }
        {...back}
      >
        <PageTabPanel value={tab}>
          {tab === 'overview' && <HubBody h={h} />}
          {tab === 'assessment' && <AssessmentTab projectId={projectId} projectName={h.project.name} />}
          {tab === 'risks' && <RisksTab projectId={projectId} source={h.source} />}
          {(tab === 'documents' || tab === 'sources') && <ProjectBase tab={tab} kb={kb} canBuild={canBuild} />}
        </PageTabPanel>
      </PageLayout>
    </PageTabs>
  );
}

const TABS = ['overview', 'assessment', 'risks', 'documents', 'sources'] as const;
type Tab = (typeof TABS)[number];
const TAB_WORDS: Record<Tab, string> = { overview: 'Overview', assessment: 'Assessment', risks: 'Risks', documents: 'Documents', sources: 'Sources' };

/**
 * The project's own knowledge base, as the Knowledge page shows it: the same Documents and Sources tabs, reading the base
 * as the person, so someone who cannot read knowledge bases gets that page's refusal here too.
 */
export function ProjectBase({ tab, kb, canBuild }: { tab: 'documents' | 'sources'; kb: ReturnType<typeof useKnowledgeBase>; canBuild: boolean }) {
  if (kb.isPending) return <PageSkeleton statCards={0} tableRows={4} showToolbar={false} />;
  if (kb.isError && kb.error instanceof ApiError && kb.error.status === 404)
    return (
      <EmptyState
        icon={AlertTriangle}
        title="This project’s documents were deleted"
        description="They were deleted in Knowledge and cannot be restored yet. The project itself is kept."
        action={{ label: 'Back to the Portfolio', href: '/risk' }}
        testId="risk-kb-gone"
      />
    );
  if (kb.isError && kb.error instanceof ApiError && kb.error.status === 403)
    return (
      <p className="rounded-lg border p-6 text-sm" role="alert" data-testid="risk-kb-refused">
        {documentCore.refusal(kb.error.status, 'project documents')}
      </p>
    );
  if (kb.isError) return <QueryError what="this project's documents" error={kb.error} onRetry={() => void kb.refetch()} retrying={kb.isFetching} testId="risk-kb-error" />;
  return tab === 'documents' ? (
    <KbDocumentsTab kb={kb.data} canBuild={canBuild} />
  ) : (
    <BuilderFieldset canEdit={kb.data.canEdit}>
      <KbSourcesTab kb={kb.data} canBuild={canBuild} />
    </BuilderFieldset>
  );
}

function HubBody({ h }: { h: RiskProjectHub }) {
  const s = h.stats;
  const levelWords = useLevelWords();
  // A saved project has its assessment, risk register, documents and the Ask today; required documents and activity are
  // not saved yet, so their counts would read as measured zeros.
  if (h.source === 'stored')
    return (
      <div className="space-y-6" data-testid="risk-hub">
        <StatCardGrid>
          <StatCard label="Risk level" value={levelWords(s.residual)} icon={AlertTriangle} footer={{ text: s.residual ? 'From the Assessment tab' : 'Answer the Assessment tab to rate it' }} />
        </StatCardGrid>
        <Card data-testid="risk-hub-later">
          <CardHeader>
            <CardTitle className="text-base font-medium">What works today</CardTitle>
            <CardDescription>
              Answer five questions on the Assessment tab to rate the project, record its risks on the Risks tab, add its documents on the Documents
              tab, and use Ask to question them together with the Policy library. Required documents and activity come in a later release; until then
              they are not tracked.
            </CardDescription>
          </CardHeader>
        </Card>
      </div>
    );
  return (
    <div className="space-y-6" data-testid="risk-hub">
      <StatCardGrid>
        <StatCard label="Risk level" value={levelWords(s.residual)} icon={AlertTriangle} footer={{ text: `${s.aboveAppetite} above appetite` }} />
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
            {h.categories.length === 0 ? (
              <EmptyState icon={ChartBar} title="No risks yet" description="Risks by category show here once an assessment finds them." testId="risk-hub-categories-empty" />
            ) : (
              <ul className="divide-y" data-testid="risk-hub-categories">
                {h.categories.map((c) => (
                  <li key={c.name} className="flex items-center gap-3 py-2 text-sm">
                    <span className="min-w-0 flex-1 truncate">{c.name}</span>
                    <span className="tabular-nums text-muted-foreground">{c.risks}</span>
                    <RiskBadge risk={c.residual} />
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        <Card className="min-w-0">
          <CardHeader>
            <CardTitle className="text-base font-medium">Documents</CardTitle>
            <CardDescription>Approved, by what made them required</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {h.documentGroups.length === 0 && <EmptyState icon={FileText} title="No documents required yet" description="Required documents show here once the project is scoped." testId="risk-hub-documents-empty" />}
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

      {/* A saved project's own documents and sources are its tabs, so the sample list of sources shows on sample data only. */}
      {h.source === 'sample' && (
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
      )}
    </div>
  );
}
