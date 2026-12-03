'use client';

import { useState } from 'react';
import { format, parseISO } from 'date-fns';
import { AlertTriangle, CheckCircle2, Clock, Gauge, LayoutDashboard } from 'lucide-react';
import type { DateRange } from 'react-day-picker';

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { PageLayout } from '@/components/page-layout';
import { DateRangePicker } from '@/components/shared/date-range-picker';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { StatCard, StatCardGrid } from '@/components/shared/stat-card';
import { type RiskMetric, type RiskOverview, useRiskOverview } from '@/hooks/risk-queries';
import { cn } from '@/lib/utils';

import { LinesAndCategories, WeeksChart } from './portfolio-page';
import { change, SampleSourceBadge } from './risk-parts';

const METRICS: { value: RiskMetric; label: string; words: string }[] = [
  { value: 'open', label: 'Open', words: 'open risks' },
  { value: 'above_appetite', label: 'Above appetite', words: 'risks above appetite' },
  { value: 'overdue', label: 'Overdue', words: 'risks with an overdue mitigation' },
];

const LIKELIHOOD = ['Rare', 'Unlikely', 'Possible', 'Likely', 'Almost certain'];
const IMPACT = ['Minor', 'Moderate', 'Major', 'Severe', 'Critical'];

const day = (d: Date) => format(d, 'yyyy-MM-dd');

/** The second line's view of risk over a chosen range: headline numbers, the residual heat map counting one metric, the
 * weekly trend, and risk by business line and category. Everything comes from GET /v1/risk/overview. */
export function RiskOverviewPage() {
  const [range, setRange] = useState<DateRange | undefined>();
  const [metric, setMetric] = useState<RiskMetric>('open');
  const asked = range?.from && range.to ? { from: day(range.from), to: day(range.to) } : {};
  const q = useRiskOverview(asked, metric);
  const shown: DateRange | undefined = range ?? (q.data ? { from: parseISO(q.data.fromDate), to: parseISO(q.data.toDate) } : undefined);
  const shell = (body: React.ReactNode, badge?: React.ReactNode) => (
    <PageLayout
      icon={LayoutDashboard}
      title="Risk overview"
      description="Risk across every project the second line reviews, at most 13 months at a time"
      badge={badge}
      actions={<DateRangePicker value={shown} onChange={setRange} align="end" showPresets={false} placeholder="Pick a range" />}
    >
      {body}
    </PageLayout>
  );
  if (q.isPending) return shell(<PageSkeleton statCards={4} tableRows={5} showToolbar={false} />);
  if (q.isError) return shell(<QueryError what="the risk overview" error={q.error} onRetry={() => void q.refetch()} retrying={q.isFetching} testId="risk-overview-error" />);
  return shell(<OverviewBody o={q.data} metric={metric} onMetric={setMetric} />, <SampleSourceBadge source={q.data.source} />);
}

function OverviewBody({ o, metric, onMetric }: { o: RiskOverview; metric: RiskMetric; onMetric: (m: RiskMetric) => void }) {
  const s = o.summary;
  const words = METRICS.find((m) => m.value === metric)?.words ?? '';
  return (
    <div className="space-y-6" data-testid="risk-overview">
      <StatCardGrid>
        <StatCard label="Open risks" value={s.openRisks.toLocaleString()} icon={AlertTriangle} footer={{ text: change(s.openRisksChange, 'risks'), subtext: `${s.projectsInReview} projects in review` }} />
        <StatCard label="Above appetite" value={s.aboveAppetite} icon={Gauge} footer={{ text: change(s.aboveAppetiteChange, 'risks') }} />
        <StatCard label="Median days to sign-off" value={s.medianDaysToSignOff} icon={CheckCircle2} footer={{ text: `Was ${s.previousMedianDaysToSignOff} days last quarter` }} />
        <StatCard label="Mitigations overdue" value={s.mitigationsOverdue} icon={Clock} footer={{ text: `On ${s.projectsWithOverdueMitigations} projects` }} />
      </StatCardGrid>

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div className="space-y-1.5">
            <CardTitle className="text-base font-medium">Residual risk heat map</CardTitle>
            <CardDescription>Count of {words}, by likelihood and impact after tested controls</CardDescription>
          </div>
          <ToggleGroup
            type="single"
            variant="outline"
            size="sm"
            value={metric}
            onValueChange={(v) => v && onMetric(v as RiskMetric)}
            aria-label="What the heat map counts"
            className="flex-wrap"
            data-testid="risk-metric"
          >
            {METRICS.map((m) => (
              <ToggleGroupItem key={m.value} value={m.value} data-testid={`risk-metric-${m.value}`}>
                {m.label}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        </CardHeader>
        <CardContent>
          <HeatMap cells={o.heatMap} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base font-medium">Risks opened and closed by week</CardTitle>
          <CardDescription>
            {format(parseISO(o.fromDate), 'MMM d, yyyy')} to {format(parseISO(o.toDate), 'MMM d, yyyy')}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <WeeksChart weeks={o.weeks} />
        </CardContent>
      </Card>

      <LinesAndCategories businessLines={o.businessLines} categories={o.categories} />
    </div>
  );
}

/** Shade steps by share of the busiest cell; the count is always written, so colour is never the only signal. */
const SHADES = ['bg-muted text-muted-foreground', 'bg-primary/15 text-foreground', 'bg-primary/35 text-foreground', 'bg-primary/60 text-primary-foreground', 'bg-primary text-primary-foreground'];

/** A 5x5 grid: likelihood rows (almost certain at the top) by impact columns (minor on the left). No chart in
 * components/ draws a matrix, so it is a CSS grid of token-coloured cells. */
function HeatMap({ cells }: { cells: RiskOverview['heatMap'] }) {
  const max = Math.max(1, ...cells.map((c) => c.count));
  const at = (l: number, i: number) => cells.find((c) => c.likelihood === l && c.impact === i)?.count ?? 0;
  return (
    <div className="min-w-0 space-y-2" data-testid="risk-heat-map">
      <div className="grid grid-cols-[auto_repeat(5,minmax(0,1fr))] gap-1" role="table" aria-label="Residual risk by likelihood and impact">
        {[5, 4, 3, 2, 1].map((l) => (
          <div key={l} role="row" className="contents">
            <div role="rowheader" className="flex items-center pr-2 text-xs text-muted-foreground">
              <span className="hidden sm:inline">{LIKELIHOOD[l - 1]}</span>
              <span className="tabular-nums sm:hidden">{l}</span>
            </div>
            {[1, 2, 3, 4, 5].map((i) => {
              const n = at(l, i);
              const shade = n === 0 ? 0 : Math.min(4, Math.ceil((n / max) * 4));
              return (
                <div
                  key={i}
                  role="cell"
                  aria-label={`Likelihood ${LIKELIHOOD[l - 1]}, impact ${IMPACT[i - 1]}: ${n}`}
                  className={cn('flex h-10 items-center justify-center rounded-md text-sm font-medium tabular-nums sm:h-12', SHADES[shade])}
                  data-testid={`risk-heat-${l}-${i}`}
                >
                  {n}
                </div>
              );
            })}
          </div>
        ))}
        <div role="row" className="contents">
          <div />
          {IMPACT.map((w, i) => (
            <div key={w} role="columnheader" className="truncate pt-1 text-center text-xs text-muted-foreground">
              <span className="hidden sm:inline">{w}</span>
              <span className="tabular-nums sm:hidden">{i + 1}</span>
            </div>
          ))}
        </div>
      </div>
      <p className="text-xs text-muted-foreground">Likelihood runs up, impact runs right; 1 is lowest, 5 highest.</p>
    </div>
  );
}
