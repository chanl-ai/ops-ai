'use client';

import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';

import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { TextCell } from '@/components/shared/table-cells';
import type { TraceStep } from '@/hooks/trace-queries';

import { RunStatus } from './run-status';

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

type Row = TraceStep & { onRowClick: (r: Row) => void };

/** "1.4 s" or "320 ms"; a step with no duration (a mode, a pause) shows a dash. */
export const tookText = (ms: number | null | undefined) => (ms == null ? '—' : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);

/** The steps of one chat run in the order they happened, as the server read them back; a row opens the step. */
export function TraceStepsTable({ steps, onOpen, emptyState }: { steps: TraceStep[]; onOpen: (index: number) => void; emptyState?: React.ReactNode }) {
  const rows: Row[] = React.useMemo(() => steps.map((s, i) => ({ ...s, onRowClick: () => onOpen(i) })), [steps, onOpen]);
  const columns = React.useMemo<ColumnDef<Row>[]>(
    () => [
      {
        accessorKey: 'kind',
        header: ({ column }) => <DataTableColumnHeader column={column} title="Step" />,
        cell: ({ row }) => (
          <span data-testid="trace-step" data-kind={row.original.kind}>
            {STEP_KIND[row.original.kind]}
          </span>
        ),
      },
      { accessorKey: 'title', header: 'What happened', cell: ({ row }) => <TextCell>{row.original.title}</TextCell> },
      { accessorKey: 'status', header: 'Result', cell: ({ row }) => (row.original.status ? <RunStatus status={row.original.status} /> : <span className="text-muted-foreground">—</span>) },
      { accessorKey: 'durationMs', header: 'Took', cell: ({ row }) => <span className="whitespace-nowrap tabular-nums">{tookText(row.original.durationMs)}</span> },
    ],
    [],
  );
  return <DataTableWithViews columns={columns} data={rows} getRowId={(r) => String(r.index)} hideViewSwitcher emptyState={emptyState} />;
}
