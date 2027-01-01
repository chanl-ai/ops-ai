'use client';

import { Bar, BarChart, CartesianGrid, Cell, getNiceTickValues, LabelList, Line, LineChart, Pie, PieChart, ReferenceLine, XAxis, YAxis } from 'recharts';

import { ChartContainer, ChartLegend, ChartLegendContent, ChartTooltip, ChartTooltipContent, type ChartConfig } from '@/components/ui/chart';
import { cn } from '@/lib/utils';
import type { ChartData } from '@/lib/written/chart-data';

const COLORS = ['var(--chart-1)', 'var(--chart-2)', 'var(--chart-4)', 'var(--chart-3)', 'var(--chart-5)'];
/** The document's series colour where it has a look (lib/written/theme.ts), else the console's. */
const color = (i: number) => `var(--doc-chart-${i}, ${COLORS[i % COLORS.length]})`;
/** A number on the chart reads as it does in a table: 1,182. */
const grouped = (value: unknown) => (typeof value === 'number' ? value.toLocaleString() : String(value ?? ''));

/**
 * How wide the column of axis numbers is, from the numbers themselves. The library's own "auto" measures them on
 * the screen, so on a page drawn smaller beside the chat the column came out too narrow and cut the first figures off.
 */
function axisWidth(values: number[]) {
  const ticks = getNiceTickValues([Math.min(0, ...values), Math.max(0, ...values)], 5);
  // At 11px a figure is 5.8px wide, a comma, point or minus 3.5px.
  const widths = ticks.map(grouped).map((tick) => tick.replace(/\D/g, '').length * 5.8 + tick.replace(/\d/g, '').length * 3.5);
  return Math.ceil(Math.max(...widths)) + 8;
}

/** A document's chart, drawn from its numbers. A pie shows its first series. */
export function ChartDrawing({ chart }: { chart: ChartData }) {
  const { type, categories, series, target } = chart;
  const { labels, height } = chart.attrs ?? {};
  // The values written on the chart stand under keys of their own, so "first and last" leaves the others out.
  const written = (c: number) => labels === true || (labels === 'ends' && (c === 0 || c === categories.length - 1));
  const pie = type === 'pie';
  // Names can hold spaces and repeat, so each is drawn under a key of its own and labelled with its name.
  const config = Object.fromEntries((pie ? categories : series.map((s) => s.name)).map((name, i) => [`s${i}`, { label: name, color: color(i) }])) satisfies ChartConfig;
  const label = `${type[0].toUpperCase()}${type.slice(1)} chart of ${series.map((s) => s.name).join(' and ')} by ${categories.join(', ')}${target && !pie ? `, with a target of ${target.value}` : ''}`;
  const rows = categories.map((x, c) => ({ x, ...Object.fromEntries(series.flatMap((s, i) => [[`s${i}`, s.values[c]], ...(written(c) ? [[`w${i}`, s.values[c]]] : [])])) }));
  // A value written over the highest bar or point needs its own room, or its top is cut off.
  const margin = { left: 0, right: 8, top: labels ? 20 : 8 };
  const axes = (
    <>
      <CartesianGrid vertical={false} />
      {/* A value written on a line's first point would lie over the axis numbers, so the points stand inside. */}
      <XAxis dataKey="x" tickLine={false} axisLine={false} tickMargin={8} fontSize={11} interval="preserveStartEnd" padding={type === 'line' && labels ? { left: 28, right: 20 } : undefined} />
      <YAxis tickLine={false} axisLine={false} width={axisWidth([...series.flatMap((s) => s.values), ...(target ? [target.value] : [])])} fontSize={11} tickFormatter={grouped} />
      <ChartTooltip cursor={false} content={<ChartTooltipContent />} />
      {series.length > 1 && <ChartLegend content={<ChartLegendContent />} />}
      {target && <ReferenceLine y={target.value} ifOverflow="extendDomain" stroke="var(--foreground)" strokeDasharray="6 4" />}
    </>
  );
  // A chart still to be filled says so: axes with nothing on them read as a hole in the page.
  if (!categories.length || !series.some((s) => s.values.length)) {
    return (
      <div className="flex h-24 items-center justify-center rounded-md border border-dashed text-sm text-muted-foreground" data-testid="document-chart-empty">
        No figures yet
      </div>
    );
  }
  return (
    <>
    {/* Hidden once the chart has a title (part-class.ts). */}
    <figcaption className="mb-2 text-sm font-medium" data-series-caption>{series.map((s) => s.name).join(', ')}</figcaption>
    {/* A set height is a percent of the width; a pie takes two thirds of the width, as in Word. */}
    <ChartContainer config={config} className={cn('aspect-auto w-full [&_.recharts-surface]:overflow-visible [&_.recharts-text]:text-[calc(11px*var(--doc-scale,1))] [&_.recharts-legend-wrapper]:[font-size:calc(0.75rem*var(--doc-scale,1))]', !height&& 'h-64 in-data-paged:aspect-[100/34] in-data-paged:h-auto', height && pie && 'mx-auto w-2/3')} style={height ? { aspectRatio: `100 / ${height}` } : undefined} role="img" aria-label={label} data-testid={`document-chart-${type}`}>
      {pie ? (
        <PieChart>
          <ChartTooltip content={<ChartTooltipContent nameKey="key" hideLabel />} />
          <Pie data={categories.map((_, i) => ({ key: `s${i}`, value: series[0]?.values[i] ?? 0, ...(written(i) ? { written: series[0]?.values[i] } : {}) }))} dataKey="value" nameKey="key" isAnimationActive={false}>
            {categories.map((_, i) => (
              <Cell key={i} fill={`var(--color-s${i})`} />
            ))}
            {labels && <LabelList dataKey="written" position="inside" fill="var(--background)" fontSize={11} formatter={grouped} />}
          </Pie>
          <ChartLegend content={<ChartLegendContent nameKey="key" className="flex-wrap" />} />
        </PieChart>
      ) : type === 'line' ? (
        <LineChart data={rows} margin={margin}>
          {axes}
          {series.map((_, i) => (
            <Line key={i} dataKey={`s${i}`} type="monotone" stroke={`var(--color-s${i})`} strokeWidth={2} dot={{ r: 3.5, fill: `var(--color-s${i})`, stroke: 'var(--doc-paper, var(--card))', strokeWidth: 1.5 }} isAnimationActive={false}>
              {labels && <LabelList dataKey={`w${i}`} position="top" offset={8} fill="var(--foreground)" className="font-semibold" fontSize={11} formatter={grouped} />}
            </Line>
          ))}
        </LineChart>
      ) : (
        <BarChart data={rows} margin={margin}>
          {axes}
          {series.map((_, i) => (
            <Bar key={i} dataKey={`s${i}`} fill={`var(--color-s${i})`} maxBarSize={56} isAnimationActive={false}>
              {labels && <LabelList dataKey={`w${i}`} position="top" fill="var(--foreground)" className="font-semibold" fontSize={11} formatter={grouped} />}
            </Bar>
          ))}
        </BarChart>
      )}
    </ChartContainer>
    {/* Said under the drawing: on it, the words lie over whatever bar or line reaches the target. */}
    {target && !pie && (
      <p className="mt-1 text-xs text-muted-foreground" data-chart-target-said="" data-testid="document-chart-target">
        Dashed line: {target.label || 'target'}, <span className="tabular-nums">{target.value.toLocaleString()}</span>
      </p>
    )}
    </>
  );
}
