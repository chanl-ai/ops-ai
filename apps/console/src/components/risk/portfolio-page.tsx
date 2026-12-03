'use client';

import Link from 'next/link';
import type { ColumnDef } from '@tanstack/react-table';
import { AlertTriangle, CheckCircle2, Clock, Gauge, MessageCircleQuestion } from 'lucide-react';
import { Bar, BarChart, CartesianGrid, XAxis, YAxis } from 'recharts';

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { type ChartConfig, ChartContainer, ChartLegend, ChartLegendContent, ChartTooltip, ChartTooltipContent } from '@/components/ui/chart';
import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { StatCard, StatCardGrid } from '@/components/shared/stat-card';
import { RiskBadge, RiskReviewStatusBadge } from '@/components/status-badges';
import { useBrand } from '@/hooks/queries';
import { type RiskPortfolio, type RiskProjectRow, useRiskPortfolio } from '@/hooks/risk-queries';

import { change, outOf, SampleSourceBadge } from './risk-parts';

const TREND: ChartConfig = { opened: { label: 'Opened', color: 'var(--chart-4)' }, closed: { label: 'Closed', color: 'var(--chart-2)' } };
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

const RESIDUAL_RANK = { high: 0, medium: 1, low: 2 } as const;
const projectColumns: ColumnDef<RiskProjectRow>[] = [
  {
    accessorKey: 'name',
    header: ({ column }) => <DataTableColumnHeader column={column} title="Project" />,
    cell: ({ row }) => (
      <div className="min-w-0">
        <Link href={`/risk/hub/${row.original.id}`} className="font-medium hover:underline focus-visible:ring-2 focus-visible:ring-ring" data-testid={`risk-project-link-${row.original.id}`}>
          {row.original.name}
        </Link>
        <p className="text-xs text-muted-foreground">
          {row.original.businessLine}
          {row.original.usesAi ? ' · uses AI' : ''}
        </p>
      </div>
    ),
    enableHiding: false,
  },
  {
    accessorKey: 'residual',
    header: ({ column }) => <DataTableColumnHeader column={column} title="Residual" />,
    sortingFn: (a, b) => RESIDUAL_RANK[a.original.residual] - RESIDUAL_RANK[b.original.residual],
    filterFn: (row, id, value: string[]) => value.includes(row.getValue(id)),
    cell: ({ row }) => <RiskBadge risk={row.original.residual} />,
  },
  { accessorKey: 'status', header: 'Status', cell: ({ row }) => <RiskReviewStatusBadge status={row.original.status} /> },
  { id: 'risks', header: () => <div className="text-right">Internal / third-party</div>, cell: ({ row }) => <div className="text-right tabular-nums">{row.original.internalRisks} / {row.original.thirdPartyRisks}</div> },
  { id: 'documents', header: 'Documents approved', cell: ({ row }) => <span className="tabular-nums">{outOf(row.original.documentsApproved, row.original.documentsRequired)}</span> },
];

/** The second line's view across projects: headline numbers, the weekly trend, risk by business line and by category,
 * what needs a decision, and every project, highest residual first. Everything comes from GET /v1/risk/portfolio. */
export function RiskPortfolioPage() {
  const brand = useBrand();
  const q = useRiskPortfolio();
  const description = `Risk across ${brand.name ? `${brand.name}'s` : 'the team’s'} AI and change projects`;
  const shell = (body: React.ReactNode, badge?: React.ReactNode) => (
    <PageLayout icon={Gauge} title="Risk portfolio" description={description} badge={badge}>
      {body}
    </PageLayout>
  );
  if (q.isPending) return shell(<PageSkeleton statCards={4} tableRows={6} showToolbar={false} />);
  if (q.isError) return shell(<QueryError what="the risk portfolio" error={q.error} onRetry={() => void q.refetch()} retrying={q.isFetching} testId="risk-portfolio-error" />);
  const p = q.data;
  return shell(<PortfolioBody p={p} />, <SampleSourceBadge source={p.source} />);
}

function PortfolioBody({ p }: { p: RiskPortfolio }) {
  const s = p.summary;
  return (
    <div className="space-y-6" data-testid="risk-portfolio">
      <StatCardGrid>
        <StatCard label="Open risks" value={s.openRisks.toLocaleString()} icon={AlertTriangle} footer={{ text: change(s.openRisksChange, 'risks'), subtext: `${s.projectsInReview} projects in review` }} />
        <StatCard label="Above appetite" value={s.aboveAppetite} icon={Gauge} footer={{ text: change(s.aboveAppetiteChange, 'risks'), subtext: `${p.residualMix.high} rated high residual` }} />
        <StatCard label="Median days to sign-off" value={s.medianDaysToSignOff} icon={CheckCircle2} footer={{ text: `Was ${s.previousMedianDaysToSignOff} days last quarter`, subtext: `${s.projectsUsingAi} projects use AI` }} />
        <StatCard label="Mitigations overdue" value={s.mitigationsOverdue} icon={Clock} footer={{ text: `On ${s.projectsWithOverdueMitigations} projects`, subtext: `${s.openQuestions} open questions, ${s.questionsOlderThanAWeek} older than a week` }} />
      </StatCardGrid>

      <Card>
        <CardHeader>
          <CardTitle className="text-base font-medium">Risks opened and closed by week</CardTitle>
          <CardDescription>
            {p.origin.internal} internal and {p.origin.thirdParty} third-party risks open
          </CardDescription>
        </CardHeader>
        <CardContent>
          <WeeksChart weeks={p.weeks} />
        </CardContent>
      </Card>

      <LinesAndCategories businessLines={p.businessLines} categories={p.categories} />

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

      <Card>
        <CardHeader>
          <CardTitle className="text-base font-medium">Projects</CardTitle>
          <CardDescription>Highest residual risk first</CardDescription>
        </CardHeader>
        <CardContent>
          {p.projects.length === 0 ? (
            <EmptyState icon={Gauge} title="No projects yet" description="Projects appear here once the first line starts an assessment." testId="risk-projects-empty" />
          ) : (
            <div data-testid="risk-projects">
              <DataTableWithViews
                columns={projectColumns}
                data={p.projects}
                getRowId={(x) => x.id}
                searchColumn="name"
                searchPlaceholder="Search projects…"
                filters={[{ column: 'residual', title: 'Residual', options: [{ label: 'High', value: 'high' }, { label: 'Medium', value: 'medium' }, { label: 'Low', value: 'low' }] }]}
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

/** Risks opened and closed by week, or an empty state when there are no weeks. Shared with the overview. */
export function WeeksChart({ weeks }: { weeks: RiskPortfolio['weeks'] }) {
  return weeks.length === 0 ? (
    <EmptyState icon={Gauge} title="No weeks yet" description="The trend appears once assessments open risks." testId="risk-trend-empty" />
  ) : (
    <ChartContainer config={TREND} className="aspect-auto h-64 w-full" data-testid="risk-trend-chart">
      <BarChart data={weeks} margin={{ left: 0, right: 8, top: 8 }}>
        <CartesianGrid vertical={false} />
        <XAxis dataKey="weekOf" tickLine={false} axisLine={false} tickMargin={8} tickFormatter={week} minTickGap={24} />
        <YAxis tickLine={false} axisLine={false} width={32} />
        <ChartTooltip content={<ChartTooltipContent indicator="dot" labelFormatter={(l) => `Week of ${week(String(l))}`} />} />
        <ChartLegend content={<ChartLegendContent />} />
        <Bar dataKey="opened" fill="var(--color-opened)" radius={4} />
        <Bar dataKey="closed" fill="var(--color-closed)" radius={4} />
      </BarChart>
    </ChartContainer>
  );
}

/** Risk by business line beside residual risk by category. Shared with the overview. */
export function LinesAndCategories({ businessLines, categories }: { businessLines: RiskPortfolio['businessLines']; categories: RiskPortfolio['categories'] }) {
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <Card className="min-w-0">
        <CardHeader>
          <CardTitle className="text-base font-medium">By business line</CardTitle>
        </CardHeader>
        <CardContent>
          <div data-testid="risk-business-lines">
            <DataTableWithViews columns={lineColumns} data={businessLines} getRowId={(b) => b.name} hideToolbar hideViewSwitcher hidePaginationOnOnePage rowNoun="business line" />
          </div>
        </CardContent>
      </Card>

      <Card className="min-w-0">
        <CardHeader>
          <CardTitle className="text-base font-medium">Residual risk by category</CardTitle>
        </CardHeader>
        <CardContent>
          <ChartContainer config={MIX} className="aspect-auto h-64 w-full" data-testid="risk-category-chart">
            <BarChart data={categories} layout="vertical" margin={{ left: 8, right: 8 }}>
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
        </CardContent>
      </Card>
    </div>
  );
}
