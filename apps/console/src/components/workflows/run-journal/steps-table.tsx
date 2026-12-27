'use client';

import * as React from 'react';
import type { ColumnDef, ColumnFiltersState } from '@tanstack/react-table';

import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { TextCell } from '@/components/shared/table-cells';
import type { TraceStep } from '@/hooks/trace-queries';
import { capReached } from '@/lib/tool-use';
import type { EngineRunStep } from '@/lib/types/engine';

import { RunStatus } from './run-status';

type Row<T> = T & { rowId: string; onRowClick: (r: Row<T>) => void };

/**
 * A run's steps in order, one row a step; a row opens the step. The columns say what a step is: a workflow run's
 * nodes (`engineStepColumns`) or a chat turn's model calls, tools and pauses (`traceStepColumns`).
 */
export function StepsTable<T>({
  steps,
  columns,
  rowId,
  onOpen,
  emptyState,
  filters,
  onColumnFiltersChange,
}: {
  steps: T[];
  columns: ColumnDef<Row<T>>[];
  rowId: (step: T, index: number) => string;
  onOpen: (index: number) => void;
  emptyState?: React.ReactNode;
  filters?: React.ComponentProps<typeof DataTableWithViews>['filters'];
  onColumnFiltersChange?: (filters: ColumnFiltersState) => void;
}) {
  const rows: Row<T>[] = React.useMemo(() => steps.map((s, i) => ({ ...s, rowId: rowId(s, i), onRowClick: () => onOpen(i) })), [steps, rowId, onOpen]);
  return (
    <DataTableWithViews
      columns={columns}
      data={rows}
      getRowId={(r) => r.rowId}
      hideViewSwitcher
      hideToolbar={!filters}
      filters={filters}
      onColumnFiltersChange={onColumnFiltersChange}
      emptyState={emptyState}
    />
  );
}

// ── A workflow run's steps ──

const started = (s: EngineRunStep) => s.attempts[0]?.startedAt ?? null;
const ended = (s: EngineRunStep) => s.attempts[s.attempts.length - 1]?.finishedAt ?? null;
const time = (iso: string) => new Date(iso).toLocaleTimeString('en-CA', { hour: '2-digit', minute: '2-digit', second: '2-digit' });

/** From the first attempt's start to the last one's end; Running while it has none. */
function took(s: EngineRunStep): string {
  const a = started(s);
  const b = ended(s);
  if (!a) return '—';
  if (!b) return 'Running';
  const ms = new Date(b).getTime() - new Date(a).getTime();
  return ms < 1000 ? `${ms} ms` : ms < 60_000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`;
}

export const engineStepRowId = (s: EngineRunStep) => `${s.nodeId}-${s.iteration}`;

/** A workflow run's columns, in the order its steps started; `nodeName` names each node as the canvas does. */
export function engineStepColumns(nodeName: (id: string) => string): ColumnDef<Row<EngineRunStep>>[] {
  return [
    { id: 'name', accessorFn: (r) => nodeName(r.nodeId), header: ({ column }) => <DataTableColumnHeader column={column} title="Step" />, cell: ({ row }) => <span data-testid="run-step" data-node-id={row.original.nodeId}>{nodeName(row.original.nodeId)}</span> },
    { accessorKey: 'status', header: ({ column }) => <DataTableColumnHeader column={column} title="Status" />, cell: ({ row }) => <RunStatus status={row.original.status} /> },
    { id: 'started', header: 'Started', cell: ({ row }) => <span className="whitespace-nowrap text-muted-foreground tabular-nums">{started(row.original) ? time(started(row.original)!) : '—'}</span> },
    { id: 'took', header: 'Took', cell: ({ row }) => <span className="whitespace-nowrap tabular-nums" data-testid="run-step-took">{took(row.original)}</span> },
    { id: 'attempts', header: 'Attempts', cell: ({ row }) => <span className="tabular-nums">{row.original.attempts.length}</span> },
    { accessorKey: 'port', header: 'Port', cell: ({ row }) => <span className="font-mono text-xs">{row.original.port ?? '—'}</span> },
    { accessorKey: 'iteration', header: 'Iteration', cell: ({ row }) => <span className="tabular-nums">{row.original.iteration}</span> },
  ];
}

// ── A chat turn's steps ──

export const STEP_KIND: Record<TraceStep['kind'], string> = {
  model: 'Model call',
  tool: 'Tool call',
  mode: 'Mode chosen',
  plan: 'Plan',
  agent_asked: 'Asked a helper',
  handoff: 'Handed over',
  interrupt: 'Waiting for a person',
  guardrail: 'Guardrail',
};

/** "1.4 s" or "320 ms"; a step with no duration (a mode, a pause) shows a dash. */
export const tookText = (ms: number | null | undefined) => (ms == null ? '—' : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);

/** "1,240 tokens", from the server's count; a step that called no model shows a dash. */
export const tokensText = (u: TraceStep['usage']) => (u ? `${(u.inputTokens + u.outputTokens).toLocaleString('en-CA')} tokens` : '—');

export const traceStepRowId = (s: TraceStep) => String(s.index);

/** A chat turn's columns: what each step was, what happened, its result, its time and the tokens it used. */
export const traceStepColumns: ColumnDef<Row<TraceStep>>[] = [
  {
    accessorKey: 'kind',
    header: ({ column }) => <DataTableColumnHeader column={column} title="Step" />,
    cell: ({ row }) => (
      <span data-testid="trace-step" data-kind={row.original.kind}>
        {STEP_KIND[row.original.kind]}
        {row.original.replayed ? <span className="text-muted-foreground"> · replayed</span> : null}
      </span>
    ),
    filterFn: (row, id, value: string[]) => !value?.length || value.includes(row.getValue(id)),
  },
  {
    accessorKey: 'title',
    header: 'What happened',
    cell: ({ row }) => (
      <>
        <TextCell>{row.original.title}</TextCell>
        {capReached(row.original.detail) && (
          <span className="block text-xs text-warning-text" data-testid="trace-tool-search-limit">
            Tool search limit reached
          </span>
        )}
      </>
    ),
  },
  { accessorKey: 'status', header: 'Result', cell: ({ row }) => (row.original.status ? <RunStatus status={row.original.status} /> : <span className="text-muted-foreground">—</span>) },
  { accessorKey: 'durationMs', header: 'Took', cell: ({ row }) => <span className="whitespace-nowrap tabular-nums">{tookText(row.original.durationMs)}</span> },
  { id: 'usage', header: 'Used', cell: ({ row }) => <span className="whitespace-nowrap tabular-nums text-muted-foreground">{tokensText(row.original.usage)}</span> },
];
