'use client';

// The one renderer set for chat widgets: every generic kind, every shaped tool result (converted to a kind in
// lib/widgets/kinds.ts) and every kind placed in a template or composed layout draws here. Composed from AI Elements,
// shadcn chart and shadcn components on the console's tokens; the industry is only ever in the data.

import * as React from 'react';
import Link from 'next/link';
import type { ColumnDef } from '@tanstack/react-table';
import { ArrowDownRight, ArrowUpRight, BookOpen, CalendarClock, Check, CircleDashed, CircleX, Clock, Copy, ExternalLink, FileText, Loader2, Mail, MapPin, Phone, Search, Star } from 'lucide-react';
import { Area, AreaChart, Bar, BarChart, CartesianGrid, LabelList, Line, LineChart, XAxis, YAxis } from 'recharts';

import { ChatButton } from '@/components/shared/chat-button';
import { Artifact, ArtifactAction, ArtifactActions, ArtifactContent, ArtifactDescription, ArtifactHeader, ArtifactTitle } from '@/components/ai-elements/artifact';
import { ChainOfThought, ChainOfThoughtContent, ChainOfThoughtHeader, ChainOfThoughtSearchResult, ChainOfThoughtSearchResults, ChainOfThoughtStep } from '@/components/ai-elements/chain-of-thought';
import { Plan, PlanContent, PlanDescription, PlanFooter, PlanHeader, PlanTitle, PlanTrigger } from '@/components/ai-elements/plan';
import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { FinishedLine } from '@/components/chat/finished-line';
import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { type ChartConfig, ChartContainer, ChartLegend, ChartLegendContent, ChartTooltip, ChartTooltipContent } from '@/components/ui/chart';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Progress } from '@/components/ui/progress';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Separator } from '@/components/ui/separator';
import { Switch } from '@/components/ui/switch';
import { Table, TableBody, TableCell, TableFooter, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { Textarea } from '@/components/ui/textarea';
import { DocumentReadSection, type ReadChecks, type ReadEdits } from '@/components/reviews/document-read';
import { FileViewer } from '@/components/files/file-viewer';
import { documentCore } from '@/components/knowledge/document-core';
import { EmailPreview } from '@/components/shared/email-preview';
import { useChatRun } from '@/hooks/engine-queries';
import { useFile } from '@/hooks/file-queries';
import { type ChatRunView, followed, type RunStep, stepRun, stepsByRuns } from '@/lib/chat-run';
import { initials, money, shortNumber } from '@/lib/format';
import { shown } from '@/lib/masked-values';
import { cn } from '@/lib/utils';
import { BriefKind, EntityKind, FormKind } from './app-cards';
import { BODY, Card, CardAction, CardContent, CardDescription, CardFooter, CardHeader, CardTitle, FACTS, FOOTER, FRAME, HEADER, NOTE, ROWS, TITLE } from './widget-card';
import { dateCell, inWords, isEmptyColumn, isIsoDate, readingOrder, shownLabel } from '@/lib/widgets/table-columns';
import type { Cell, ChartNode, ColumnFormat, KindAction, KindNode, KindStatus, MetricNode, Rows, StepStateKind, TableNode, Tone } from '@/lib/types/widgets';

/** What the thread lets a widget do. Undefined when the conversation is read-only. */
export interface KindActions {
  /** Sends a button's, slot's or form's message back to the agent as the person's next message. */
  onReply?: (text: string) => void;
  /** A shaped form (a tool's form) submits its values to that tool instead of sending a message. */
  onSubmit?: (values: Record<string, Cell>) => Promise<unknown>;
  /** A shaped decision (a held write) is decided on its review instead of sending a message. */
  onAnswer?: (approved: boolean) => Promise<unknown>;
}

const TONE_BADGE: Record<Tone, string> = {
  neutral: '',
  info: 'border-primary/30 bg-primary/10 text-primary',
  success: 'border-success/30 bg-success/10 text-success-text',
  warning: 'border-warning/30 bg-warning/10 text-warning-text',
  danger: 'border-destructive/30 bg-destructive/10 text-destructive-text',
};
const TONE_DOT: Record<Tone, string> = { neutral: 'bg-muted-foreground', info: 'bg-primary', success: 'bg-success', warning: 'bg-warning', danger: 'bg-destructive' };
const COLORS = ['var(--chart-1)', 'var(--chart-2)', 'var(--chart-4)', 'var(--chart-3)', 'var(--chart-5)'];
/** Every kind arrives the same way; off when the person asks for reduced motion. */
const ENTER = 'animate-in fade-in-0 slide-in-from-bottom-1 duration-300 motion-reduce:animate-none';

export const cellText = (v: Cell | undefined) => (v === null || v === undefined ? '—' : typeof v === 'boolean' ? (v ? 'Yes' : 'No') : typeof v === 'number' ? v.toLocaleString() : v);

function formatted(v: Cell, format?: ColumnFormat): string {
  if (isIsoDate(v)) return dateCell(v);
  if (typeof v !== 'number') return cellText(v);
  if (format === 'money') return v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (format === 'percent') return `${v.toLocaleString()}%`;
  return v.toLocaleString();
}

const amount = (n: number, currency: string) => money(n, currency);

function StatusBadge({ status }: { status?: KindStatus }) {
  return status ? (
    <Badge variant="outline" className={TONE_BADGE[status.tone ?? 'neutral']}>
      {status.text}
    </Badge>
  ) : null;
}

function ActionButtons({ actions, onReply, primaryLast = true }: { actions?: KindAction[]; onReply?: (t: string) => void; primaryLast?: boolean }) {
  if (!actions?.length) return null;
  return (
    <div className="flex flex-wrap justify-end gap-2">
      {actions.map((a, i) => (
        <ChatButton key={a.label} variant={primaryLast && i === actions.length - 1 ? 'default' : 'outline'} disabled={!onReply} onClick={() => onReply?.(a.reply)} title={onReply ? `Sends: ${shown(a.reply)}` : undefined}>
          {a.label}
        </ChatButton>
      ))}
    </div>
  );
}

/** The words StepIcon already gives as its labels, shown beside it so a state is not told by an icon alone. */
const STEP_WORD: Record<StepStateKind, string> = { done: 'Done', active: 'In progress', waiting: 'Waiting', failed: 'Failed', pending: 'Not started', unknown: 'State unknown' };

function StepIcon({ state }: { state: StepStateKind | 'done' | 'active' | 'pending' }) {
  if (state === 'done') return <Check className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-label="Done" />;
  if (state === 'active') return <Loader2 className="mt-0.5 size-4 shrink-0 animate-spin text-primary motion-reduce:animate-none" aria-label="In progress" />;
  if (state === 'waiting') return <Clock className="mt-0.5 size-4 shrink-0 text-warning-text" aria-label="Waiting" />;
  if (state === 'failed') return <CircleX className="mt-0.5 size-4 shrink-0 text-destructive-text" aria-label="Failed" />;
  return <CircleDashed className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-label={STEP_WORD[state]} />;
}

/**
 * Steps drawn from the workflow runs they name. A reply ends before a long run does, so a step it left being worked is
 * read from its run, through the one read the run's card makes; each run is read by one level here, since a card can
 * name any number of them.
 */
function StepsByRuns<S extends RunStep>({ steps, children }: { steps: S[]; children: (steps: S[]) => React.ReactNode }) {
  const ids = steps.flatMap(followed);
  return <RunsRead ids={ids} read={[]} then={(runs) => children(stepsByRuns(steps, runs))} />;
}

function RunsRead({ ids, read, then }: { ids: string[]; read: ChatRunView[]; then: (runs: ChatRunView[]) => React.ReactNode }) {
  return ids.length > read.length ? <RunRead id={ids[read.length]} ids={ids} read={read} then={then} /> : <>{then(read)}</>;
}

function RunRead({ id, ...rest }: { id: string; ids: string[]; read: ChatRunView[]; then: (runs: ChatRunView[]) => React.ReactNode }) {
  const run = useChatRun(stepRun(id), { follow: false });
  return <RunsRead {...rest} read={[...rest.read, run]} />;
}

// ── figures and data ──

function MetricKind({ node }: { node: MetricNode }) {
  const delta = node.delta ?? 0;
  const good = node.goodWhen ? (node.goodWhen === 'up' ? delta > 0 : delta < 0) : undefined;
  const config = { v: { label: node.label, color: 'var(--chart-1)' } } satisfies ChartConfig;
  return (
    <Card className={cn(ENTER, 'min-w-36 flex-1')} data-kind="metric">
      <CardHeader className="border-b-0">
        <CardDescription>{node.label}</CardDescription>
        <CardTitle className="text-xl leading-7 font-semibold tabular-nums">
          {typeof node.value === 'number' ? node.value.toLocaleString() : node.value}
          {node.unit && <span className="ml-1 text-sm font-normal text-muted-foreground">{node.unit}</span>}
        </CardTitle>
        {delta !== 0 && (
          <CardAction>
            <Badge variant="outline" className={good === undefined ? '' : good ? 'text-success-text' : 'text-destructive-text'}>
              {delta > 0 ? <ArrowUpRight /> : <ArrowDownRight />}
              {delta > 0 ? '+' : ''}
              {delta.toLocaleString()}
              {node.deltaLabel ? ` ${node.deltaLabel}` : ''}
            </Badge>
          </CardAction>
        )}
      </CardHeader>
      {node.trend && (
        <CardContent className="pt-0">
          <ChartContainer config={config} className="aspect-auto h-10 w-full">
            <AreaChart data={node.trend.map((v, i) => ({ i, v }))} margin={{ top: 2, bottom: 2, left: 0, right: 0 }}>
              <Area dataKey="v" type="monotone" fill="var(--color-v)" fillOpacity={0.15} stroke="var(--color-v)" strokeWidth={1.5} />
            </AreaChart>
          </ChartContainer>
        </CardContent>
      )}
    </Card>
  );
}

/** Rows on the console's data table, sortable and paged (10 a page); columns named and formatted when given. */
function TableKind({ node, truncatedFrom }: { node: TableNode; truncatedFrom?: number }) {
  // Columns the result named stay as given; inferred ones read name first, with ids behind the View menu.
  const reading = React.useMemo(() => readingOrder(Object.keys(node.rows[0] ?? {}), node.rows), [node]);
  // Every column reads in words, and one with nothing in any row is left out, named or inferred.
  const cols = React.useMemo(
    () =>
      (node.columns ?? reading.order.map((key) => ({ key, label: undefined as string | undefined, format: undefined as ColumnFormat | undefined })))
        .filter((c) => !isEmptyColumn(c.key, node.rows))
        .map((c) => ({ ...c, label: shownLabel(c.key, c.label) })),
    [node, reading],
  );
  const hidden = React.useMemo(() => (node.columns ? {} : Object.fromEntries(reading.hidden.map((k) => [k, false]))), [node, reading]);
  const columns = React.useMemo<ColumnDef<Rows[number]>[]>(
    () =>
      cols.map((c) => ({
        // Keys can hold dots, which an accessorKey would read as a path.
        id: c.key,
        accessorFn: (r) => r[c.key],
        header: ({ column }) => <DataTableColumnHeader column={column} title={c.label} />,
        cell: ({ row }) => {
          const v = row.original[c.key] ?? null;
          if (typeof v === 'number') return <span className="block text-right text-xs tabular-nums">{formatted(v, c.format)}</span>;
          // Trimmed to one line with the whole value on hover; the column a phone pins wraps it to two (data-table-column-kinds).
          // A nowrap span would overflow the pinned column on a phone and draw over the next one.
          const text = formatted(v, c.format);
          return (
            <span className="block max-w-80 truncate text-xs" title={text}>
              {text}
            </span>
          );
        },
      })),
    [cols],
  );
  return (
    <div className="p-1 in-data-widget-body:px-0 [&_[data-testid=data-table-container]]:space-y-2 [&_[data-testid=data-table-container]]:py-0 in-data-widget-body:[&_[data-testid=table-view]]:rounded-none in-data-widget-body:[&_[data-testid=table-view]]:border-0 [&_th]:h-8 [&_th]:text-xs [&_th_button]:text-xs" data-kind="table" data-testid="widget-table">
      {node.rows.length === 1 ? (
        // One record reads as its fields; a one-row grid has nothing to compare.
        <dl className={cn(FACTS, 'px-2 py-1.5')} data-testid="widget-record">
          {cols
            // Ids are details read once: the record view leaves them out, as the table keeps them behind View.
            .filter((c) => hidden[c.key] !== false && !reading.hidden.includes(c.key))
            .map((c) => (
              <React.Fragment key={c.key}>
                <dt className="text-muted-foreground">{c.label}</dt>
                <dd className="min-w-0 break-words">{formatted(node.rows[0][c.key] ?? null, c.format)}</dd>
              </React.Fragment>
            ))}
        </dl>
      ) : (
        <DataTableWithViews
          columns={columns}
          data={node.rows}
          hideViewSwitcher
          hidePaginationOnOnePage
          // View is there only when it brings back a hidden column.
          hideToolbar={!Object.keys(hidden).length}
          initialColumnVisibility={hidden}
        />
      )}
      {truncatedFrom && truncatedFrom > node.rows.length && (
        <p className="px-2 pt-1 text-xs text-muted-foreground" data-testid="widget-truncated">
          Showing {node.rows.length.toLocaleString()} of {truncatedFrom.toLocaleString()} rows
        </p>
      )}
    </div>
  );
}

function ChartKind({ node }: { node: ChartNode }) {
  const kind = node.kind ?? 'line';
  // Series keys can hold spaces, so each is drawn as s0, s1, … and labelled with its name.
  const keys = node.y.map((_, i) => `s${i}`);
  const config = Object.fromEntries(node.y.map((name, i) => [`s${i}`, { label: inWords(name), color: COLORS[i % COLORS.length] }])) satisfies ChartConfig;
  // A number sent as text is a number here, so the axis and the tooltip can write it with separators.
  const rows = node.rows.map((r) => Object.fromEntries([['x', r[node.x]], ...node.y.map((name, i) => [`s${i}`, typeof r[name] === 'string' && r[name].trim() && Number.isFinite(Number(r[name])) ? Number(r[name]) : r[name]])]));
  const label = `${kind[0].toUpperCase()}${kind.slice(1)} chart of ${node.y.map(inWords).join(' and ')} by ${inWords(node.x)}`;
  const grid = (
    <>
      <CartesianGrid vertical={false} />
      <XAxis dataKey="x" tickLine={false} axisLine={false} tickMargin={8} fontSize={11} interval="preserveStartEnd" />
      <YAxis tickLine={false} axisLine={false} width="auto" fontSize={11} tickFormatter={shortNumber} />
      <ChartTooltip cursor={false} content={<ChartTooltipContent indicator={kind === 'bar' ? 'dot' : 'line'} />} />
      {keys.length > 1 && <ChartLegend content={<ChartLegendContent />} />}
    </>
  );
  return (
    <ChartContainer config={config} className={cn(ENTER, 'aspect-auto h-56 w-full p-3')} role="img" aria-label={label} data-kind="chart" data-testid={`widget-${kind}`}>
      {kind === 'bar' ? (
        <BarChart data={rows} margin={{ left: 0, right: 8, top: 16 }}>
          {grid}
          {keys.map((k) => (
            <Bar key={k} dataKey={k} fill={`var(--color-${k})`} radius={4}>
              {keys.length === 1 && <LabelList dataKey={k} position="top" fill="var(--foreground)" fontSize={11} />}
            </Bar>
          ))}
        </BarChart>
      ) : kind === 'area' ? (
        <AreaChart data={rows} margin={{ left: 0, right: 8, top: 8 }}>
          {grid}
          {keys.map((k) => (
            <Area key={k} dataKey={k} type="natural" stroke={`var(--color-${k})`} fill={`var(--color-${k})`} fillOpacity={0.25} />
          ))}
        </AreaChart>
      ) : (
        <LineChart data={rows} margin={{ left: 0, right: 8, top: 8 }}>
          {grid}
          {keys.map((k) => (
            <Line key={k} dataKey={k} type="monotone" stroke={`var(--color-${k})`} strokeWidth={2} dot={false} />
          ))}
        </LineChart>
      )}
    </ChartContainer>
  );
}

// ── processes and activity ──

function TimelineKind({ node }: { node: Extract<KindNode, { type: 'timeline' }> }) {
  return (
    <Card className={ENTER} data-kind="timeline">
      {node.title && (
        <CardHeader>
          <CardTitle>{node.title}</CardTitle>
        </CardHeader>
      )}
      <CardContent>
        <ol className="relative ml-1 flex flex-col gap-2.5 border-l pl-4">
          {node.events.map((e, i) => (
            <li key={i} className="relative">
              <span className={cn('absolute top-1 -left-5 size-2 rounded-full ring-3 ring-card', TONE_DOT[e.tone ?? 'neutral'])} aria-hidden />
              <p className="text-xs text-muted-foreground tabular-nums">{e.at}</p>
              <p className="text-sm font-medium">{e.title}</p>
              {e.detail && <p className="text-xs text-muted-foreground">{e.detail}</p>}
            </li>
          ))}
        </ol>
      </CardContent>
    </Card>
  );
}

const doneOf = (steps: { state: StepStateKind }[]) => steps.filter((s) => s.state === 'done').length;

function TrackerKind({ node }: { node: Extract<KindNode, { type: 'tracker' }> }) {
  const done = doneOf(node.steps);
  const current = node.steps.find((s) => s.state === 'active' || s.state === 'waiting' || s.state === 'failed');
  return (
    <Card className={ENTER} data-kind="tracker">
      <CardHeader>
        <CardTitle>{node.title ?? 'Progress'}</CardTitle>
        <CardDescription>
          {node.reference ? `${node.reference} · ` : ''}
          {done} of {node.steps.length} done{current ? ` · ${current.label}` : ''}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-2.5">
        <Progress value={(done / node.steps.length) * 100} aria-label={`${done} of ${node.steps.length} steps done`} />
        <ol className="flex flex-col gap-1.5">
          {node.steps.map((s, i) => (
            <li key={i} className="flex gap-2">
              <StepIcon state={s.state} />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-baseline justify-between gap-x-2">
                  <span className={cn('text-sm', s.state === 'pending' ? 'text-muted-foreground' : 'font-medium')}>{s.label}</span>
                  {s.at && <span className="text-xs text-muted-foreground tabular-nums">{s.at}</span>}
                </div>
                {s.detail && <p className="text-xs text-muted-foreground">{s.detail}</p>}
              </div>
            </li>
          ))}
        </ol>
      </CardContent>
    </Card>
  );
}

/** Where a plan stands, in a few words: the step being worked, and what holds it up. */
function standing(steps: { state: StepStateKind; word?: string }[]): string {
  const at = steps.findIndex((s) => s.state !== 'done');
  if (at < 0) return `${steps.length} of ${steps.length} done`;
  const now = steps.findIndex((s) => s.state === 'failed' || s.state === 'waiting' || s.state === 'active');
  const step = steps[now < 0 ? at : now];
  const held = step.word ?? (step.state === 'failed' || step.state === 'waiting' ? STEP_WORD[step.state] : '');
  return `Step ${(now < 0 ? at : now) + 1} of ${steps.length}${held ? ` · ${held}` : ''}`;
}

/** The reply's own plan as one small line that opens to its steps, each with its state. */
export function PlanLine({ kind, title, steps: given }: { kind: 'plan' | 'tracker'; title?: string; steps: Extract<KindNode, { type: 'plan' }>['steps'] | Extract<KindNode, { type: 'tracker' }>['steps'] }) {
  return (
    <StepsByRuns steps={given as (RunStep & { label: string; detail?: string; word?: string })[]}>
      {(steps) => (
        <div data-kind={kind}>
          <FinishedLine keep line={standing(steps)} testId="plan-line">
            <div className="flex flex-col gap-1.5 pl-6">
              <p className="text-xs text-muted-foreground">
                {title ? `${title} · ` : ''}
                {doneOf(steps)} of {steps.length} done
              </p>
              <ol className="flex flex-col gap-1.5 text-sm">
                {steps.map((s, i) => (
                  <li key={i} className="flex items-start gap-2">
                    <StepIcon state={s.state} />
                    <span className={cn('min-w-0 flex-1', s.state === 'pending' && 'text-muted-foreground')}>
                      {s.label}
                      {s.detail && <span className="block text-xs text-muted-foreground">{s.detail}</span>}
                    </span>
                    {s.word && <span className="shrink-0 text-xs leading-5 text-muted-foreground">{s.word}</span>}
                  </li>
                ))}
              </ol>
            </div>
          </FinishedLine>
        </div>
      )}
    </StepsByRuns>
  );
}

function ChecklistKind({ node }: { node: Extract<KindNode, { type: 'checklist' }> }) {
  const done = node.items.filter((i) => i.done).length;
  return (
    <Card className={ENTER} data-kind="checklist">
      <CardHeader>
        <CardTitle>{node.title ?? 'Checklist'}</CardTitle>
        <CardDescription>
          {done} of {node.items.length} done
        </CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="flex flex-col gap-1.5">
          {node.items.map((it, i) => (
            <li key={i} className="flex items-start gap-2">
              <Checkbox checked={it.done} disabled aria-label={it.label} className="mt-0.5" />
              <div>
                <p className={cn('text-sm', it.done && 'text-muted-foreground line-through')}>{it.label}</p>
                {it.detail && <p className="text-xs text-muted-foreground">{it.detail}</p>}
              </div>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

function PlanKind({ node, onReply }: { node: Extract<KindNode, { type: 'plan' }>; onReply?: (t: string) => void }) {
  return (
    <Plan defaultOpen className={cn(ENTER, FRAME)} data-kind="plan">
      <PlanHeader className={HEADER}>
        <div>
          <PlanTitle className={TITLE}>{node.title}</PlanTitle>
          {node.description && <PlanDescription className={NOTE}>{node.description}</PlanDescription>}
        </div>
        <PlanTrigger className="size-6" />
      </PlanHeader>
      <PlanContent className={BODY}>
        <ol className="flex flex-col gap-1.5 text-sm">
          {node.steps.map((s, i) => (
            <li key={i} className="flex items-start gap-2">
              <StepIcon state={s.state} />
              <span className={cn('min-w-0 flex-1', s.state === 'pending' && 'text-muted-foreground')}>
                {s.label}
                {s.detail && <span className="block text-xs text-muted-foreground">{s.detail}</span>}
              </span>
              <span className="shrink-0 text-xs leading-5 text-muted-foreground" data-testid="plan-step-status">
                {s.word ?? STEP_WORD[s.state]}
              </span>
            </li>
          ))}
        </ol>
      </PlanContent>
      {node.action && (
        <PlanFooter className={cn(FOOTER, 'justify-end')}>
          <ActionButtons actions={[node.action]} onReply={onReply} />
        </PlanFooter>
      )}
    </Plan>
  );
}

function ReasoningKind({ node }: { node: Extract<KindNode, { type: 'reasoning' }> }) {
  const status = { done: 'complete', active: 'active', pending: 'pending' } as const;
  return (
    <ChainOfThought defaultOpen className={ENTER} data-kind="reasoning">
      <ChainOfThoughtHeader>{node.title ?? 'How the agent worked this out'}</ChainOfThoughtHeader>
      <ChainOfThoughtContent>
        {node.steps.map((s, i) => (
          <ChainOfThoughtStep key={i} label={s.label} description={s.detail} status={status[s.state]} icon={s.results?.length ? Search : undefined}>
            {!!s.results?.length && (
              <ChainOfThoughtSearchResults>
                {s.results.map((r) => (
                  <ChainOfThoughtSearchResult key={r}>{r}</ChainOfThoughtSearchResult>
                ))}
              </ChainOfThoughtSearchResults>
            )}
          </ChainOfThoughtStep>
        ))}
      </ChainOfThoughtContent>
    </ChainOfThought>
  );
}

// ── things and people ──

function CopyLine({ icon: Icon, text }: { icon: typeof Phone; text: string }) {
  const [copied, setCopied] = React.useState(false);
  return (
    <div className="flex items-center gap-2 text-sm">
      <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      <span className="min-w-0 flex-1 truncate">{text}</span>
      <Button
        size="icon"
        variant="ghost"
        className="size-6"
        aria-label={`Copy ${text}`}
        onClick={() => navigator.clipboard?.writeText(text).then(() => (setCopied(true), setTimeout(() => setCopied(false), 1500)), () => undefined)}
      >
        {copied ? <Check /> : <Copy />}
      </Button>
    </div>
  );
}

function ContactKind({ node, onReply }: { node: Extract<KindNode, { type: 'contact' }>; onReply?: (t: string) => void }) {
  return (
    <Card className={ENTER} data-kind="contact">
      <CardHeader className="flex flex-row items-center gap-2">
        <Avatar className="size-8 text-xs">
          <AvatarFallback>{initials(node.name)}</AvatarFallback>
        </Avatar>
        <div className="min-w-0">
          <CardTitle className="truncate">{node.name}</CardTitle>
          {(node.role || node.organisation) && <CardDescription className="truncate">{[node.role, node.organisation].filter(Boolean).join(' · ')}</CardDescription>}
        </div>
      </CardHeader>
      <CardContent className="flex flex-col gap-0.5">
        {/* Shown as text to copy: a kind carries no link (ops_agent_kernel.kinds). */}
        {node.phone && <CopyLine icon={Phone} text={node.phone} />}
        {node.email && <CopyLine icon={Mail} text={node.email} />}
        {node.address && <CopyLine icon={MapPin} text={node.address} />}
        {node.hours && (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <CalendarClock className="size-4" aria-hidden /> {node.hours}
          </p>
        )}
      </CardContent>
      {!!node.actions?.length && (
        <CardFooter className="justify-end">
          <ActionButtons actions={node.actions} onReply={onReply} />
        </CardFooter>
      )}
    </Card>
  );
}

function ComparisonKind({ node, onReply }: { node: Extract<KindNode, { type: 'comparison' }>; onReply?: (t: string) => void }) {
  return (
    <Card className={ENTER} data-kind="comparison">
      {node.title && (
        <CardHeader>
          <CardTitle>{node.title}</CardTitle>
        </CardHeader>
      )}
      <CardContent className="overflow-x-auto p-1">
        <Table className={ROWS}>
          <TableHeader>
            <TableRow>
              <TableHead className="w-36" />
              {node.options.map((o) => (
                <TableHead key={o.name} className={cn('min-w-32 align-bottom', o.recommended && 'bg-primary/5')}>
                  <span className="flex flex-col gap-1 py-1">
                    {o.badge && (
                      <Badge variant={o.recommended ? 'default' : 'secondary'} className="w-fit">
                        {o.recommended && <Star />}
                        {o.badge}
                      </Badge>
                    )}
                    <span className="font-medium text-foreground">{o.name}</span>
                  </span>
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {node.attributes.map((a) => (
              <TableRow key={a}>
                <TableCell className="text-muted-foreground">{a}</TableCell>
                {node.options.map((o) => (
                  <TableCell key={o.name} className={cn('tabular-nums', o.recommended && 'bg-primary/5 font-medium')}>
                    {cellText(o.values[a])}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
          {node.options.some((o) => o.action) && (
            <TableFooter className="bg-transparent">
              <TableRow>
                <TableCell />
                {node.options.map((o) => (
                  <TableCell key={o.name}>
                    {o.action && (
                      <ChatButton variant={o.recommended ? 'default' : 'outline'} className="h-auto w-full py-1 whitespace-normal" disabled={!onReply} onClick={() => onReply?.(o.action!.reply)}>
                        {o.action.label}
                      </ChatButton>
                    )}
                  </TableCell>
                ))}
              </TableRow>
            </TableFooter>
          )}
        </Table>
      </CardContent>
    </Card>
  );
}

function ReceiptKind({ node }: { node: Extract<KindNode, { type: 'receipt' }> }) {
  return (
    <Card className={ENTER} data-kind="receipt">
      <CardHeader>
        <CardTitle>{node.title}</CardTitle>
        <CardDescription>{[node.number, node.date, node.party].filter(Boolean).join(' · ')}</CardDescription>
        {node.status && (
          <CardAction>
            <StatusBadge status={node.status} />
          </CardAction>
        )}
      </CardHeader>
      <CardContent className="p-1">
        <Table className={ROWS}>
          <TableHeader>
            <TableRow>
              <TableHead>Item</TableHead>
              <TableHead className="text-right">Qty</TableHead>
              <TableHead className="text-right">Amount</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {node.lines.map((l, i) => (
              <TableRow key={i}>
                <TableCell className="whitespace-normal">
                  {l.label}
                  {l.unitPrice != null && <span className="block text-xs text-muted-foreground">{amount(l.unitPrice, node.currency)} each</span>}
                </TableCell>
                <TableCell className="text-right tabular-nums">{l.quantity ?? ''}</TableCell>
                <TableCell className="text-right tabular-nums">{amount(l.amount, node.currency)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        <dl className="mt-1 ml-auto grid w-full max-w-56 grid-cols-2 gap-y-0.5 px-2 pb-1.5 text-xs tabular-nums">
          {node.subtotal != null && (
            <>
              <dt className="text-muted-foreground">Subtotal</dt>
              <dd className="text-right">{amount(node.subtotal, node.currency)}</dd>
            </>
          )}
          {node.tax != null && (
            <>
              <dt className="text-muted-foreground">Tax</dt>
              <dd className="text-right">{amount(node.tax, node.currency)}</dd>
            </>
          )}
          <dt className="border-t pt-1 text-sm font-medium">Total</dt>
          <dd className="border-t pt-1 text-right text-sm font-medium">{amount(node.total, node.currency)}</dd>
        </dl>
      </CardContent>
    </Card>
  );
}

// ── sources ──

function EmailKind({ node }: { node: Extract<KindNode, { type: 'email' }> }) {
  return (
    <EmailPreview
      className={ENTER}
      label={node.label}
      from={node.from}
      to={node.to}
      subject={node.subject}
      date={node.date}
      body={node.body}
      html={node.html}
      attachments={node.attachments?.map((a) => ({
        name: a.name,
        href: a.fileId ? `/data/files/${encodeURIComponent(a.fileId)}` : undefined,
        type: a.type,
        size: a.size,
      }))}
    />
  );
}

function DocumentKind({ node, onOpenFile }: { node: Extract<KindNode, { type: 'document' }>; onOpenFile?: (fileId: string, page?: number) => void }) {
  return (
    <Artifact className={cn(ENTER, FRAME, 'bg-card')} data-kind="document">
      <ArtifactHeader className={cn(HEADER, 'bg-transparent')}>
        <div className="min-w-0">
          <ArtifactTitle className={cn(TITLE, 'flex items-center gap-2')}>
            <FileText className="size-4 shrink-0" aria-hidden /> <span className="truncate">{node.name}</span>
          </ArtifactTitle>
          {node.page && (
            <ArtifactDescription className={NOTE}>
              Page {node.page}
              {node.pages ? ` of ${node.pages}` : ''}
            </ArtifactDescription>
          )}
        </div>
        {node.fileId && onOpenFile && (
          <ArtifactActions>
            <ArtifactAction tooltip="Open the file at this page" label="Open" className="size-6" icon={ExternalLink} onClick={() => onOpenFile(node.fileId!, node.page)} />
          </ArtifactActions>
        )}
      </ArtifactHeader>
      <ArtifactContent className={BODY}>
        <div className="font-serif text-sm">
          {node.before}
          <mark className="rounded-sm bg-warning/25 px-0.5 text-foreground">{node.passage}</mark>
          {node.after}
        </div>
      </ArtifactContent>
    </Artifact>
  );
}

function QuoteKind({ node, onOpenFile }: { node: Extract<KindNode, { type: 'quote' }>; onOpenFile?: (fileId: string, page?: number) => void }) {
  const pct = node.confidence != null ? Math.round(node.confidence * 100) : undefined;
  return (
    <Card className={ENTER} data-kind="quote">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <BookOpen className="size-4 shrink-0" aria-hidden /> {node.source}
        </CardTitle>
        {node.page && <CardDescription>Page {node.page}</CardDescription>}
        {pct !== undefined && (
          <CardAction>
            <Badge variant="outline" className="tabular-nums">
              {pct}% match
            </Badge>
          </CardAction>
        )}
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        <blockquote className="border-l-2 border-primary pl-3 text-sm">{node.passage}</blockquote>
        {pct !== undefined && <Progress value={pct} aria-label="How closely the chunk matches" />}
      </CardContent>
      {node.fileId && onOpenFile && (
        <CardFooter className="justify-end">
          <ChatButton variant="ghost" onClick={() => onOpenFile(node.fileId!, node.page)}>
            Open source <ExternalLink />
          </ChatButton>
        </CardFooter>
      )}
    </Card>
  );
}

// ── asking the person ──

function ConfirmKind({ node, actions }: { node: Extract<KindNode, { type: 'confirm' }>; actions: KindActions }) {
  const [answered, setAnswered] = React.useState<'confirmed' | 'cancelled'>();
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string>();
  const answer = (yes: boolean) => {
    const a = yes ? node.confirm : node.cancel;
    setError(undefined);
    if (actions.onAnswer) {
      setBusy(true);
      actions
        .onAnswer(yes)
        .then(
          () => setAnswered(yes ? 'confirmed' : 'cancelled'),
          (e: unknown) => setError(e instanceof Error ? e.message : 'The answer was not saved. Try again.'),
        )
        .finally(() => setBusy(false));
      return;
    }
    if (a && actions.onReply) {
      actions.onReply(a.reply);
      setAnswered(yes ? 'confirmed' : 'cancelled');
    }
  };
  const can = !!(actions.onAnswer || actions.onReply) && !answered;
  return (
    <Card className={cn(ENTER, node.tone === 'warning' && 'border-warning/40', node.tone === 'danger' && 'border-destructive/40')} data-kind="confirm">
      <CardHeader>
        <CardTitle>{node.title}</CardTitle>
        {node.summary && <CardDescription>{node.summary}</CardDescription>}
        {answered && (
          <CardAction>
            <Badge variant="outline" className={answered === 'confirmed' ? 'text-success-text' : ''}>
              {answered === 'confirmed' ? (node.confirm.done ?? node.confirm.label) : (node.cancel?.done ?? node.cancel?.label ?? 'Cancelled')}
            </Badge>
          </CardAction>
        )}
      </CardHeader>
      {!!node.details?.length && (
        <CardContent>
          <dl className={FACTS}>
            {node.details.map((d, i) => (
              <React.Fragment key={i}>
                <dt className="text-muted-foreground">{d.label}</dt>
                <dd className="min-w-0 break-words whitespace-pre-line tabular-nums">{cellText(d.value)}</dd>
              </React.Fragment>
            ))}
          </dl>
        </CardContent>
      )}
      {!node.actionsOff && (
      <CardFooter className="justify-end gap-2">
        {error && (
          <p className="mr-auto text-xs text-destructive-text" role="alert">
            {error}
          </p>
        )}
        {node.cancel && (
          <ChatButton variant="outline" disabled={!can || busy} onClick={() => answer(false)}>
            {node.cancel.label}
          </ChatButton>
        )}
        <ChatButton disabled={!can || busy} onClick={() => answer(true)}>
          {busy ? <Loader2 className="animate-spin" /> : null}
          {node.confirm.label}
        </ChatButton>
      </CardFooter>
      )}
    </Card>
  );
}

function SlotsKind({ node, onReply }: { node: Extract<KindNode, { type: 'slots' }>; onReply?: (t: string) => void }) {
  const [picked, setPicked] = React.useState<string>();
  return (
    <Card className={ENTER} data-kind="slots">
      <CardHeader>
        <CardTitle>{node.title}</CardTitle>
        {node.timezone && <CardDescription>Times in {node.timezone}</CardDescription>}
      </CardHeader>
      <CardContent className="flex flex-col gap-2.5">
        {node.days.map((d) => (
          <div key={d.day} className="flex flex-col gap-1">
            <p className="text-xs text-muted-foreground">{d.day}</p>
            <div className="flex flex-wrap gap-1.5" role="group" aria-label={d.day}>
              {d.slots.map((s) => {
                const key = `${d.day} ${s.label}`;
                return (
                  <ChatButton
                    key={s.label}
                    variant={picked === key ? 'default' : 'outline'}
                    className="tabular-nums"
                    disabled={!s.available || !onReply || !!picked}
                    aria-label={s.available ? `${d.day} ${s.label}` : `${d.day} ${s.label}, taken`}
                    onClick={() => {
                      setPicked(key);
                      onReply?.(`${node.reply} ${key}`);
                    }}
                  >
                    {s.label}
                  </ChatButton>
                );
              })}
            </div>
          </div>
        ))}
      </CardContent>
    </Card>
  );
}

export interface KindViewProps {
  node: MetricNode | TableNode | ChartNode | KindNode;
  actions?: KindActions;
  /** Opens a cited file in the console's Files panel; absent where there is none, and Open is then not shown. */
  onOpenFile?: (fileId: string, page?: number) => void;
  /** Table only: how many rows the result had before agents-service cut it. */
  truncatedFrom?: number;
  /** field_check only: the person's typed corrections, and whether the values are open for editing. */
  fieldEdits?: { open: boolean; edits: ReadEdits; onEdit: (record: number, key: string, text: string) => void; checks?: ReadChecks };
}

/** Draws one kind node. */
export function KindView({ node, actions = {}, onOpenFile, truncatedFrom, fieldEdits }: KindViewProps) {
  const reply = actions.onReply;
  switch (node.type) {
    case 'metric':
      return <MetricKind node={node} />;
    case 'table':
      return <TableKind node={node} truncatedFrom={truncatedFrom} />;
    case 'chart':
      return <ChartKind node={node} />;
    case 'timeline':
      return <TimelineKind node={node} />;
    case 'tracker':
      return <StepsByRuns steps={node.steps}>{(steps) => <TrackerKind node={{ ...node, steps }} />}</StepsByRuns>;
    case 'entity':
      return <EntityKind node={node} onReply={reply} />;
    case 'brief':
      return <BriefKind node={node} />;
    case 'comparison':
      return <ComparisonKind node={node} onReply={reply} />;
    case 'checklist':
      return <ChecklistKind node={node} />;
    case 'form':
      return <FormKind node={node} onReply={reply} onSubmit={actions.onSubmit} />;
    case 'confirm':
      return <ConfirmKind node={node} actions={actions} />;
    case 'document':
      return <DocumentKind node={node} onOpenFile={onOpenFile} />;
    case 'email':
      return <EmailKind node={node} />;
    case 'quote':
      return <QuoteKind node={node} onOpenFile={onOpenFile} />;
    case 'plan':
      return <PlanKind node={node} onReply={reply} />;
    case 'reasoning':
      return <ReasoningKind node={node} />;
    case 'slots':
      return <SlotsKind node={node} onReply={reply} />;
    case 'receipt':
      return <ReceiptKind node={node} />;
    case 'contact':
      return <ContactKind node={node} onReply={reply} />;
    case 'viewer':
      return <ViewerKind node={node} />;
    case 'field_check':
      return (
        <DocumentReadSection
          read={node.read}
          open={fieldEdits?.open ?? false}
          edits={fieldEdits?.edits ?? NO_EDITS}
          onEdit={fieldEdits?.onEdit ?? IGNORE_EDIT}
          confirmed={fieldEdits?.checks?.confirmed}
          onConfirm={fieldEdits?.checks?.onConfirm}
        />
      );
  }
}

const NO_EDITS: ReadEdits = {};
const IGNORE_EDIT = () => {};

/** A file shown by the one document viewer through the stored-file adapter, so a file the scan has not cleared is not
 * drawn here either; each value in question is boxed, and a box click outlines it. */
function ViewerKind({ node }: { node: Extract<KindNode, { type: 'viewer' }> }) {
  const file = useFile(node.fileId);
  const [selected, setSelected] = React.useState<string | null>(null);
  if (file.isError) return <p className="rounded-lg border p-4 text-sm text-destructive-text">{documentCore.refusal((file.error as { status?: number }).status ?? 0, 'file')}</p>;
  if (!file.data) return <KindLoading label={`Loading ${node.name ?? 'the document'}`} />;
  // max-h: where the parent has no height of its own (the task pane below 2xl, a chat message), h-full is auto, the viewer
  // grows to its content, and every page of a long document counts as in view and is drawn.
  return <FileViewer file={file.data} boxes={node.boxes} selected={selected} onSelect={setSelected} className="h-full min-h-[60vh] max-h-[85vh] w-full rounded-lg border bg-muted/30" />;
}

/** Loading, empty and error for any kind: the same three everywhere, with the kind's own words. */
export function KindLoading({ label = 'Loading' }: { label?: string }) {
  return (
    <Card aria-busy="true" aria-label={label} data-state="loading">
      <CardHeader className="gap-2">
        <div className="h-4 w-40 animate-pulse rounded bg-muted motion-reduce:animate-none" />
        <div className="h-3 w-24 animate-pulse rounded bg-muted motion-reduce:animate-none" />
      </CardHeader>
      <CardContent>
        <div className="h-24 w-full animate-pulse rounded bg-muted motion-reduce:animate-none" />
      </CardContent>
    </Card>
  );
}

export function KindEmpty({ text }: { text: string }) {
  return (
    <Card data-state="empty">
      <CardContent className="py-4 text-center text-sm text-muted-foreground">{text}</CardContent>
    </Card>
  );
}

export function KindError({ text, onRetry }: { text: string; onRetry?: () => void }) {
  return (
    <Card className="border-destructive/40" role="alert" data-state="error">
      <CardContent className="flex flex-col items-start gap-1.5 text-sm">
        <span className="font-medium text-destructive-text">{text}</span>
        <span className="text-xs text-muted-foreground">The service did not answer in time.</span>
        {onRetry && (
          <ChatButton variant="outline" onClick={onRetry}>
            Try again
          </ChatButton>
        )}
      </CardContent>
    </Card>
  );
}

