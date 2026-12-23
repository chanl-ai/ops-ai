'use client';

import * as React from 'react';
import Link from 'next/link';
import type { ColumnDef } from '@tanstack/react-table';
import { AlertTriangle, Bot, CheckCircle2, ChartBar, Clock, FolderKanban, Gauge, MessageCircleQuestion, Plus } from 'lucide-react';
import { Bar, BarChart, CartesianGrid, XAxis, YAxis } from 'recharts';

import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { type ChartConfig, ChartContainer, ChartLegend, ChartLegendContent, ChartTooltip, ChartTooltipContent } from '@/components/ui/chart';
import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { ListEmpty, QueryError } from '@/components/shared/query-states';
import { serverPagination } from '@/components/shared/server-pagination';
import { StatCard, StatCardGrid } from '@/components/shared/stat-card';
import { RiskReviewStatusBadge } from '@/components/status-badges';
import { useCan } from '@/hooks/me-queries';
import { useBrand } from '@/hooks/queries';
import {
  type RiskAssessmentForm,
  type RiskInventoryEntry,
  type RiskInventoryParams,
  type RiskPortfolio,
  type RiskProjectRow,
  useAskRiskCorpus,
  useRiskAssessmentForm,
  useRiskCorpus,
  useRiskInventory,
  useRiskPortfolio,
} from '@/hooks/risk-queries';
import { facetFilterFn, useListParams } from '@/hooks/use-list-params';
import { plural } from '@/lib/format';
import { KIND_WORDS, kindWord, projectLine } from '@/lib/risk-project-words';

import { RiskFirstSteps } from './first-steps';
import { NewProjectDialog } from './new-project-dialog';
import { LIBRARY_CLOSES, LIBRARY_NONE, LIBRARY_UNREADABLE, RiskAskSheet, useReopenAsk } from './risk-ask-sheet';
import { change, outOf, ProjectLevelBadge, SampleSourceBadge } from './risk-parts';

const TREND: ChartConfig = { opened: { label: 'Opened', color: 'var(--chart-4)' }, closed: { label: 'Closed', color: 'var(--chart-2)' } };
// Categories are sample data only and carry no critical count (CategoryMix).
const MIX: ChartConfig = {
  high: { label: 'High', color: 'var(--chart-5)' },
  medium: { label: 'Medium', color: 'var(--chart-4)' },
  low: { label: 'Low', color: 'var(--chart-2)' },
};

const week = (iso: string) => new Date(`${iso}T00:00:00Z`).toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' });

const ATTENTION_ICON = { mitigation_overdue: Clock, above_appetite_no_plan: AlertTriangle, exception_expiring: Clock, waiting_on_project: MessageCircleQuestion } as const;

type BusinessLine = RiskPortfolio['businessLines'][number];
const num = (v: number) => <div className="text-right tabular-nums">{v}</div>;
const lineColumns: ColumnDef<BusinessLine>[] = [
  { accessorKey: 'name', header: 'Business line', cell: ({ row }) => <span className="font-medium">{row.original.name}</span>, enableHiding: false },
  { accessorKey: 'projects', header: () => <div className="text-right">Projects</div>, cell: ({ row }) => num(row.original.projects) },
  { accessorKey: 'openRisks', header: () => <div className="text-right">Open</div>, cell: ({ row }) => num(row.original.openRisks) },
  { accessorKey: 'aboveAppetite', header: () => <div className="text-right">Above appetite</div>, cell: ({ row }) => num(row.original.aboveAppetite) },
  { accessorKey: 'medianDaysToSignOff', header: () => <div className="text-right">Days to sign-off</div>, cell: ({ row }) => num(row.original.medianDaysToSignOff) },
];

// A saved install counts projects only; risks, sign-off times and documents come with saved assessments.
const UNTRACKED_LINE = new Set(['openRisks', 'aboveAppetite', 'medianDaysToSignOff']);
const UNTRACKED_PROJECT = new Set(['risks', 'documents']);
const columnKey = <T,>(c: ColumnDef<T>) => c.id ?? ('accessorKey' in c ? String(c.accessorKey) : '');

const RESIDUAL_RANK = { critical: 0, high: 1, medium: 2, low: 3 } as const;
// Not assessed sorts after every rated project and filters as the form's unrated value.
const rank = (level: RiskProjectRow['residual']) => (level ? RESIDUAL_RANK[level] : 4);
const UNRATED = 'not_rated' satisfies RiskAssessmentForm['unrated']['value'];
const levelOptions = (form: RiskAssessmentForm | undefined) =>
  form ? [...form.levels.map((l) => ({ label: l.label, value: l.value })), { label: form.unrated.label, value: form.unrated.value }] : [];
const projectColumns: ColumnDef<RiskProjectRow>[] = [
  {
    accessorKey: 'name',
    header: ({ column }) => <DataTableColumnHeader column={column} title="Project" />,
    cell: ({ row }) => (
      <div className="min-w-0">
        <Link href={`/risk/hub/${row.original.id}`} className="font-medium hover:underline focus-visible:ring-2 focus-visible:ring-ring" data-testid={`risk-project-link-${row.original.id}`}>
          {row.original.name}
        </Link>
        <p className="text-xs text-muted-foreground">{projectLine(row.original)}</p>
      </div>
    ),
    enableHiding: false,
  },
  {
    id: 'kind',
    accessorFn: (row) => row.kind ?? 'other',
    header: ({ column }) => <DataTableColumnHeader column={column} title="Kind" />,
    filterFn: (row, _id, value: string[]) => value.includes(row.original.kind ?? 'other'),
    cell: ({ row }) => kindWord(row.original.kind),
  },
  {
    accessorKey: 'residual',
    header: ({ column }) => <DataTableColumnHeader column={column} title="Risk level" />,
    sortingFn: (a, b) => rank(a.original.residual) - rank(b.original.residual),
    filterFn: (row, _id, value: string[]) => value.includes(row.original.residual ?? UNRATED),
    cell: ({ row }) => <ProjectLevelBadge level={row.original.residual} />,
  },
  { accessorKey: 'status', header: 'Status', cell: ({ row }) => <RiskReviewStatusBadge status={row.original.status} /> },
  { id: 'risks', header: () => <div className="text-right">Internal / third-party</div>, cell: ({ row }) => <div className="text-right tabular-nums">{row.original.internalRisks} / {row.original.thirdPartyRisks}</div> },
  { id: 'documents', header: 'Documents approved', cell: ({ row }) => <span className="tabular-nums">{outOf(row.original.documentsApproved, row.original.documentsRequired)}</span> },
];

type Filters = { kind?: string[]; riskLevel?: string[] };
const STORED_SORT = { name: 'name', riskLevel: 'riskLevel' };
// The Kind filter offers the kinds a project can be saved with; a project with none shows Other and is not filtered.
const SAVED_KINDS = Object.entries(KIND_WORDS)
  .filter(([value]) => value !== 'other')
  .map(([value, label]) => ({ label, value }));
const storedColumns: ColumnDef<RiskInventoryEntry>[] = [
  {
    id: 'name',
    accessorFn: (e) => e.name,
    header: ({ column }) => <DataTableColumnHeader column={column} title="Project" />,
    cell: ({ row }) => (
      <div className="min-w-0">
        <Link href={`/risk/hub/${row.original.id}`} className="font-medium hover:underline focus-visible:ring-2 focus-visible:ring-ring" data-testid={`risk-project-link-${row.original.id}`}>
          {row.original.name}
        </Link>
        <p className="text-xs text-muted-foreground">{projectLine(row.original)}</p>
      </div>
    ),
    enableHiding: false,
  },
  { id: 'kind', accessorFn: (e) => e.kind ?? 'other', header: 'Kind', cell: ({ row }) => kindWord(row.original.kind), enableSorting: false, filterFn: facetFilterFn },
  {
    id: 'riskLevel',
    accessorFn: (e) => e.riskLevel ?? UNRATED,
    header: ({ column }) => <DataTableColumnHeader column={column} title="Risk level" />,
    cell: ({ row }) => <ProjectLevelBadge level={row.original.riskLevel} />,
    filterFn: facetFilterFn,
  },
  { id: 'status', accessorFn: (e) => e.status, header: 'Status', cell: ({ row }) => <RiskReviewStatusBadge status={row.original.status} />, enableSorting: false },
];

/** The saved projects, paged, searched, filtered and ordered by the inventory route, so no project sits past one page. */
function StoredProjects() {
  const list = useListParams<Filters>('name', undefined, undefined, STORED_SORT);
  const { filters, ...paging } = list.params;
  const params = { sortBy: 'riskLevel', sortOrder: 'asc', ...paging, ...filters } as RiskInventoryParams;
  const query = useRiskInventory(params);
  const form = useRiskAssessmentForm();
  if (query.isPending) return <PageSkeleton statCards={0} tableRows={5} showToolbar={false} />;
  if (query.isError && !query.data)
    return <QueryError what="the projects" error={query.error} onRetry={() => void query.refetch()} retrying={query.isFetching} testId="risk-projects-error" />;
  return (
    <div data-testid="risk-projects">
      <DataTableWithViews
        columns={storedColumns}
        data={query.data?.data ?? []}
        getRowId={(x) => x.id}
        searchColumn="name"
        searchPlaceholder="Search projects…"
        filters={[
          { column: 'kind', title: 'Kind', options: SAVED_KINDS },
          { column: 'riskLevel', title: 'Risk level', options: levelOptions(form.data) },
        ]}
        onColumnFiltersChange={list.onColumnFiltersChange}
        serverPagination={serverPagination(list, query)}
        serverSorting={list.serverSort}
        hideViewSwitcher
        rowNoun="project"
        emptyState={<ListEmpty icon={Gauge} noun="projects" filtered={list.isFiltered} description="Add a project for each agent, workflow, outside system, vendor feature or model the second line reviews." />}
      />
    </div>
  );
}

/** The second line's view across projects: headline numbers, the weekly trend, risk by business line and by category,
 * what needs a decision, and every project, highest residual first. Everything comes from GET /v1/risk/portfolio. */
export function RiskPortfolioPage() {
  const brand = useBrand();
  const q = useRiskPortfolio();
  const description = `Risk across ${brand.name ? `${brand.name}'s` : 'the team’s'} AI and change projects`;
  const [creating, setCreating] = React.useState(false);
  // Projects can be saved only on a stored source; the area gate already needs risk.manage, which saving needs too.
  const canCreate = useCan('risk', 'manage') === true && q.data?.source === 'stored';
  // Asking reads the team corpus as the person; the route answers why when there is none, so the button stays offered.
  const [asking, setAsking] = React.useState(false);
  const ask = useAskRiskCorpus();
  // Read once the sheet opens, so the box is off before a question is typed when there is no library to read.
  const library = useRiskCorpus(asking);
  const shutBy = library.data?.state === 'none' ? LIBRARY_NONE : library.data?.state === 'missing' ? LIBRARY_UNREADABLE : undefined;
  useReopenAsk(() => setAsking(true));
  const shell = (body: React.ReactNode, badge?: React.ReactNode, actions?: React.ReactNode) => (
    <PageLayout icon={Gauge} title="Portfolio" description={description} badge={badge} actions={actions}>
      {body}
    </PageLayout>
  );
  if (q.isPending) return shell(<PageSkeleton statCards={4} tableRows={6} showToolbar={false} />);
  if (q.isError) return shell(<QueryError what="the risk portfolio" error={q.error} onRetry={() => void q.refetch()} retrying={q.isFetching} testId="risk-portfolio-error" />);
  const p = q.data;
  return shell(
    <>
      <PortfolioBody p={p} onNewProject={canCreate ? () => setCreating(true) : undefined} />
      {canCreate && <NewProjectDialog open={creating} onOpenChange={setCreating} />}
      {p.source === 'stored' && (
        <RiskAskSheet
          open={asking}
          onOpenChange={setAsking}
          title="Ask the Policy library"
          description="Answers from the team’s own policies and standards, across every project. Nothing is saved."
          ask={ask}
          memoryKey="portfolio"
          testId="risk-ask-corpus-sheet"
          closed={shutBy}
          closes={LIBRARY_CLOSES}
        />
      )}
    </>,
    <SampleSourceBadge source={p.source} />,
    p.source === 'stored' && (
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" onClick={() => setAsking(true)} title="Ask the Policy library" data-testid="risk-ask-corpus">
          <MessageCircleQuestion className="h-4 w-4" aria-hidden /> Ask library
        </Button>
        {canCreate && (
          <Button onClick={() => setCreating(true)} data-testid="risk-new-project-button">
            <Plus className="h-4 w-4" aria-hidden /> New project
          </Button>
        )}
      </div>
    ),
  );
}

// StatCard's look, with the footer inside the same block as the label and number, so the tile reads (and is read by
// assistive tech) as one unit; a text value such as "No sign-offs yet" is drawn smaller and muted.
function CountTile({ label, value, icon: Icon, footer }: { label: string; value: number | string; icon: typeof Gauge; footer: string }) {
  return (
    <Card className="gap-0 bg-gradient-to-t from-primary/5 to-card py-0 shadow-xs dark:bg-card dark:from-transparent">
      <div className="space-y-1 p-6">
        <div className="flex items-start justify-between gap-2">
          <span className="truncate text-sm text-muted-foreground">{label}</span>
          <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-md bg-muted/50">
            <Icon className="h-4 w-4 text-muted-foreground" aria-hidden />
          </div>
        </div>
        {typeof value === 'number' ? (
          <div className="text-2xl font-semibold tabular-nums tracking-tight">{value.toLocaleString()}</div>
        ) : (
          <div className="text-base font-medium text-muted-foreground">{value}</div>
        )}
        <div className="pt-3 text-sm font-medium">{footer}</div>
      </div>
    </Card>
  );
}

function PortfolioBody({ p, onNewProject }: { p: RiskPortfolio; onNewProject?: () => void }) {
  const form = useRiskAssessmentForm();
  const s = p.summary;
  const stored = p.source === 'stored';
  // A saved team with no project yet: every tile and chart would read zero, so the page is its first steps instead.
  if (stored && p.projects.length === 0)
    return (
      <div className="space-y-6" data-testid="risk-portfolio">
        <RiskFirstSteps onNewProject={onNewProject} />
      </div>
    );
  return (
    <div className="space-y-6" data-testid="risk-portfolio">
      {stored ? (
        // Every number is counted on the server over the whole team; the table's filters leave them alone.
        <StatCardGrid>
          <CountTile label="Projects" value={p.projects.length} icon={FolderKanban} footer={`Uses AI: ${s.projectsUsingAi} of ${p.projects.length}`} />
          <CountTile label="High or critical" value={p.residualMix.critical + p.residualMix.high} icon={Gauge} footer={`of ${plural(p.projects.length, 'project')}, ${p.residualMix.critical} critical`} />
          <CountTile label="Open risks" value={s.openRisks} icon={AlertTriangle} footer={`${s.mitigationsOverdue} overdue on ${plural(s.projectsWithOverdueMitigations, 'project')}`} />
          <CountTile
            label="Median days to sign-off"
            value={p.notTracked?.includes('medianDaysToSignOff') ? 'No sign-offs yet' : s.medianDaysToSignOff}
            icon={CheckCircle2}
            footer={`${plural(s.openQuestions, 'open question')}, ${s.questionsOlderThanAWeek} older than a week`}
          />
        </StatCardGrid>
      ) : (
      <StatCardGrid>
        <StatCard label="Open risks" value={s.openRisks.toLocaleString()} icon={AlertTriangle} footer={{ text: change(s.openRisksChange, 'risks'), subtext: `${plural(s.projectsInReview, 'project')} in review` }} />
        <StatCard label="Above appetite" value={s.aboveAppetite} icon={Gauge} footer={{ text: change(s.aboveAppetiteChange, 'risks'), subtext: `${p.residualMix.critical} critical, ${p.residualMix.high} high risk level` }} />
        <StatCard label="Median days to sign-off" value={s.medianDaysToSignOff} icon={CheckCircle2} footer={{ text: `Was ${s.previousMedianDaysToSignOff} days last quarter`, subtext: `${plural(s.projectsUsingAi, 'project')} ${s.projectsUsingAi === 1 ? 'uses' : 'use'} AI` }} />
        <StatCard label="Mitigations overdue" value={s.mitigationsOverdue} icon={Clock} footer={{ text: `On ${plural(s.projectsWithOverdueMitigations, 'project')}`, subtext: `${plural(s.openQuestions, 'open question')}, ${s.questionsOlderThanAWeek} older than a week` }} />
      </StatCardGrid>
      )}

      {!stored && (
      <Card>
        <CardHeader>
          <CardTitle className="text-base font-medium">Risks opened and closed by week</CardTitle>
          <CardDescription>
            {p.origin.internal} internal and {p.origin.thirdParty} third-party risks open
          </CardDescription>
        </CardHeader>
        <CardContent>
          {p.weeks.length === 0 ? (
            <EmptyState icon={Gauge} title="No weeks yet" description="The trend appears once assessments open risks." testId="risk-trend-empty" />
          ) : (
            <ChartContainer config={TREND} className="aspect-auto h-64 w-full" data-testid="risk-trend-chart">
              <BarChart data={p.weeks} margin={{ left: 0, right: 8, top: 8 }}>
                <CartesianGrid vertical={false} />
                <XAxis dataKey="weekOf" tickLine={false} axisLine={false} tickMargin={8} tickFormatter={week} minTickGap={24} />
                <YAxis tickLine={false} axisLine={false} width={32} />
                <ChartTooltip content={<ChartTooltipContent indicator="dot" labelFormatter={(l) => `Week of ${week(String(l))}`} />} />
                <ChartLegend content={<ChartLegendContent />} />
                <Bar dataKey="opened" fill="var(--color-opened)" radius={4} />
                <Bar dataKey="closed" fill="var(--color-closed)" radius={4} />
              </BarChart>
            </ChartContainer>
          )}
        </CardContent>
      </Card>
      )}

      <div className={stored ? 'grid grid-cols-1 gap-4' : 'grid grid-cols-1 gap-4 lg:grid-cols-2'}>
        <Card className="min-w-0">
          <CardHeader>
            <CardTitle className="text-base font-medium">By business line</CardTitle>
          </CardHeader>
          <CardContent>
            <div data-testid="risk-business-lines">
              <DataTableWithViews columns={stored ? lineColumns.filter((c) => !UNTRACKED_LINE.has(columnKey(c))) : lineColumns} data={p.businessLines} getRowId={(b) => b.name} hideToolbar hideViewSwitcher hidePaginationOnOnePage rowNoun="business line" />
            </div>
          </CardContent>
        </Card>

        {!stored && (
        <Card className="min-w-0">
          <CardHeader>
            <CardTitle className="text-base font-medium">Risk level by category</CardTitle>
          </CardHeader>
          <CardContent>
            {p.categories.length === 0 ? (
              <EmptyState icon={ChartBar} title="No categories yet" description="Categories appear once an assessment rates a risk." testId="risk-categories-empty" />
            ) : (
              <ChartContainer config={MIX} className="aspect-auto h-64 w-full" data-testid="risk-category-chart">
                <BarChart data={p.categories} layout="vertical" margin={{ left: 8, right: 8 }}>
                  <CartesianGrid horizontal={false} />
                  <XAxis type="number" tickLine={false} axisLine={false} />
                  <YAxis type="category" dataKey="name" tickLine={false} axisLine={false} width={112} />
                  <ChartTooltip content={<ChartTooltipContent indicator="dot" />} />
                  <ChartLegend content={<ChartLegendContent />} />
                  <Bar dataKey="high" stackId="r" fill="var(--color-high)" />
                  <Bar dataKey="medium" stackId="r" fill="var(--color-medium)" />
                  <Bar dataKey="low" stackId="r" fill="var(--color-low)" radius={[0, 4, 4, 0]} />
                </BarChart>
              </ChartContainer>
            )}
          </CardContent>
        </Card>
        )}
      </div>

      {!stored && (
      <Card>
        <CardHeader>
          <CardTitle className="text-base font-medium">Needs a decision</CardTitle>
          <CardDescription>What the second line owes an answer on this week</CardDescription>
        </CardHeader>
        <CardContent>
          {p.attention.length === 0 ? (
            <EmptyState icon={CheckCircle2} title="Nothing waiting" description="No overdue mitigations or open decisions." testId="risk-attention-empty" />
          ) : (
            <ul className="divide-y" data-testid="risk-attention">
              {p.attention.map((a) => {
                const Icon = ATTENTION_ICON[a.kind];
                return (
                  <li key={`${a.kind}-${a.projectId}-${a.title}`} className="flex items-start gap-3 py-3">
                    <Icon className="mt-0.5 h-4 w-4 shrink-0 text-warning-text" aria-hidden />
                    <div className="min-w-0 flex-1">
                      <Link href={`/risk/hub/${a.projectId}`} className="text-sm font-medium hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                        {a.title}
                      </Link>
                      <p className="text-sm text-muted-foreground">{a.detail}</p>
                    </div>
                    <span className="hidden shrink-0 text-xs text-muted-foreground sm:block">{a.owner}</span>
                  </li>
                );
              })}
            </ul>
          )}
        </CardContent>
      </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="text-base font-medium">Projects</CardTitle>
          <CardDescription>Highest risk level first</CardDescription>
        </CardHeader>
        <CardContent>
          {stored ? (
            <StoredProjects />
          ) : p.projects.length === 0 ? (
            <EmptyState
              icon={Gauge}
              title="No projects yet"
              description={stored ? 'Add a project for each agent, workflow, outside system, vendor feature or model the second line reviews.' : 'Projects appear here once the first line starts an assessment.'}
              action={onNewProject ? { label: 'New project', onClick: onNewProject } : undefined}
              testId="risk-projects-empty"
            />
          ) : (
            <div data-testid="risk-projects">
              <DataTableWithViews
                columns={projectColumns.filter((c) => c.id !== 'kind')}
                data={p.projects}
                getRowId={(x) => x.id}
                searchColumn="name"
                searchPlaceholder="Search projects…"
                filters={[{ column: 'residual', title: 'Risk level', options: levelOptions(form.data) }]}
                hideViewSwitcher
                hidePaginationOnOnePage
                rowNoun="project"
              />
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
