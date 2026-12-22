'use client';

import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { ListChecks, MoreHorizontal, Plus } from 'lucide-react';
import { toast } from 'sonner';

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { EmptyState } from '@/components/shared/empty-state';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { SaveProblem } from '@/components/shared/save-problem';
import { serverPagination } from '@/components/shared/server-pagination';
import { RiskBadge } from '@/components/status-badges';
import { useCan } from '@/hooks/me-queries';
import { type PaginationState, PAGINATION_DEFAULTS } from '@/lib/types/pagination';
import { riskOwnerOptions, useOptionLabels } from '@/hooks/options-queries';
import { type RiskEntry, useCloseRisk, useRiskRegister } from '@/hooks/risk-queries';

import { SampleSourceBadge } from './risk-parts';
import { BAND_SCALE, RiskEditSheet } from './risk-edit-sheet';

const ORIGIN_WORDS: Record<RiskEntry['origin'], string> = { internal: 'Internal', third_party: 'Third party' };
const STATUS_WORDS: Record<RiskEntry['status'], string> = { open: 'Open', closed: 'Closed' };

type Row = RiskEntry & { ownerName: string };

/**
 * A stored project's risk register: each risk with its rating before and after controls, its owner and due date, open
 * ones first. A person holding AI Risk's manage cell adds, changes and closes risks; while AI Risk shows sample data
 * nothing is saved, so the writes are not offered.
 */
export function RisksTab({ projectId, source }: { projectId: string; source: 'sample' | 'stored' }) {
  const [paging, setPaging] = React.useState<PaginationState>({ page: 1, pageSize: PAGINATION_DEFAULTS.PAGE_SIZE });
  const q = useRiskRegister(projectId, paging);
  const mayWrite = useCan('risk', 'manage') === true && source === 'stored';
  const entries = React.useMemo(() => q.data?.data ?? [], [q.data]);
  const owners = useOptionLabels(riskOwnerOptions, [...new Set(entries.flatMap((e) => (e.owner ? [e.owner] : [])))]);
  // "Former member" only once the lookup has answered without the person; until then the name is still loading.
  const ownerName = React.useCallback(
    (id: string | null) => {
      if (!id) return '—';
      if (!owners.data) return owners.isError ? 'Name not loaded' : 'Loading…';
      return owners.data.data.find((o) => o.id === id)?.label ?? 'Former member';
    },
    [owners.data, owners.isError],
  );
  const [editing, setEditing] = React.useState<{ id?: string } | null>(null);
  const [closing, setClosing] = React.useState<RiskEntry | null>(null);
  const close = useCloseRisk(projectId);

  // The server orders the page: open risks first, newest first in each.
  const rows: Row[] = React.useMemo(() => entries.map((e) => ({ ...e, ownerName: ownerName(e.owner) })), [entries, ownerName]);
  // The sheet reads the risk from the register so a reload after a stale save shows the other person's change.
  const entry = editing?.id ? entries.find((e) => e.id === editing.id) : undefined;

  const columns = React.useMemo<ColumnDef<Row>[]>(
    () => [
      {
        id: 'title',
        accessorFn: (e) => e.title,
        header: ({ column }) => <DataTableColumnHeader column={column} title="Risk" />,
        cell: ({ row }) => (
          <div className="w-56 max-w-56" title={row.original.title}>
            <div className="truncate font-medium">{row.original.title}</div>
            <div className="truncate text-xs text-muted-foreground">
              {row.original.category} · {ORIGIN_WORDS[row.original.origin]}
            </div>
          </div>
        ),
        enableHiding: false,
      },
      // The shared table shows five data columns by default and this tab hides its View control, so the two scores share
      // one column and the due date sits under the status; a sixth column would be hidden with no way to show it.
      {
        id: 'rating',
        accessorFn: (e) => e.inherentScore,
        header: ({ column }) => <DataTableColumnHeader column={column} title="Before → after controls" />,
        cell: ({ row }) => (
          <span className="whitespace-nowrap tabular-nums" data-testid={`risk-row-rating-${row.original.id}`}>
            {row.original.inherentScore} →{' '}
            {row.original.residualScore == null ? <span className="text-muted-foreground">Not assessed</span> : row.original.residualScore}
          </span>
        ),
        enableHiding: false,
      },
      { id: 'band', accessorFn: (e) => e.band, header: 'Band', cell: ({ row }) => <RiskBadge risk={row.original.band} />, enableSorting: false, enableHiding: false },
      { id: 'owner', accessorFn: (e) => e.ownerName, header: 'Owner', cell: ({ row }) => <span className="block max-w-40 truncate text-xs">{row.original.ownerName}</span>, enableSorting: false, enableHiding: false },
      {
        id: 'status',
        accessorFn: (e) => e.status,
        header: 'Status',
        cell: ({ row }) => (
          <div className="space-y-1" data-testid={`risk-row-status-${row.original.id}`}>
            <Badge variant={row.original.status === 'open' ? 'secondary' : 'outline'}>{STATUS_WORDS[row.original.status]}</Badge>
            {row.original.status === 'open' && <div className="whitespace-nowrap text-xs text-muted-foreground tabular-nums">Due {row.original.dueOn ?? '—'}</div>}
          </div>
        ),
        enableSorting: false,
        enableHiding: false,
      },
      ...(mayWrite
        ? [
            {
              id: 'actions',
              header: () => <span className="sr-only">Actions</span>,
              cell: ({ row }) =>
                row.original.status === 'open' ? (
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <Button variant="ghost" size="icon" aria-label={`Actions for ${row.original.title}`} data-testid={`risk-row-actions-${row.original.id}`}>
                        <MoreHorizontal className="size-4" aria-hidden />
                      </Button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent align="end">
                      <DropdownMenuItem onSelect={() => setEditing({ id: row.original.id })} data-testid={`risk-row-change-${row.original.id}`}>
                        Change
                      </DropdownMenuItem>
                      <DropdownMenuItem onSelect={() => setClosing(row.original)} data-testid={`risk-row-close-${row.original.id}`}>
                        Close risk
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>
                ) : null,
              enableSorting: false,
              enableHiding: false,
            } satisfies ColumnDef<Row>,
          ]
        : []),
    ],
    [mayWrite],
  );

  if (q.isPending) return <PageSkeleton statCards={0} tableRows={5} showToolbar={false} />;
  if (q.isError && !q.data)
    return <QueryError what="this project’s risk register" error={q.error} onRetry={() => void q.refetch()} retrying={q.isFetching} testId="risk-register-error" />;

  const addButton = mayWrite ? (
    <Button onClick={() => setEditing({})} data-testid="risk-add-button">
      <Plus className="size-4" aria-hidden /> Add risk
    </Button>
  ) : null;

  const doClose = async () => {
    if (!closing) return;
    try {
      await close.mutateAsync({ riskId: closing.id, revision: closing.revision });
      toast.success(`Closed ${closing.title}`);
      setClosing(null);
    } catch {
      // SaveProblem in the dialog says why; the risk stays open.
    }
  };

  return (
    <div className="space-y-4" data-testid="risk-register">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0 space-y-1">
          <p className="flex items-center gap-2 text-sm" data-testid="risk-register-summary">
            Open risks first, then closed ones, newest first in each.
            <SampleSourceBadge source={source} />
          </p>
          <p className="text-xs text-muted-foreground">{BAND_SCALE}</p>
        </div>
        {entries.length > 0 && addButton}
      </div>
      {entries.length === 0 ? (
        <EmptyState
          icon={ListChecks}
          title="No risks recorded"
          description={
            source === 'sample'
              ? 'Risks are saved once your install switches AI Risk to saved data.'
              : mayWrite
                ? 'Add each risk this project carries, with how likely it is and how much harm it would do.'
                : 'Risks this project carries show here once someone on the team adds them.'
          }
          action={mayWrite ? { label: 'Add risk', onClick: () => setEditing({}) } : undefined}
          testId="risk-register-empty"
        />
      ) : (
        <DataTableWithViews
          columns={columns}
          data={rows}
          getRowId={(r) => r.id}
          hideToolbar
          hideViewSwitcher
          hidePaginationOnOnePage
          rowNoun="risk"
          serverPagination={serverPagination({ pagination: paging, setPagination: setPaging }, q)}
        />
      )}

      {mayWrite && (
        <RiskEditSheet
          open={editing !== null}
          onOpenChange={(o) => !o && setEditing(null)}
          projectId={projectId}
          entry={entry}
          ownerLabel={entry?.owner ? ownerName(entry.owner) : undefined}
          onReload={() => q.refetch()}
        />
      )}

      <AlertDialog
        open={closing !== null}
        onOpenChange={(o) => {
          if (!o && !close.isPending) {
            setClosing(null);
            close.reset();
          }
        }}
      >
        <AlertDialogContent data-testid="risk-close-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>Close {closing?.title}?</AlertDialogTitle>
            <AlertDialogDescription>The risk stays in the register as closed, with your name and the time. A closed risk cannot be reopened; add it again if it returns.</AlertDialogDescription>
          </AlertDialogHeader>
          <SaveProblem error={close.error} />
          <AlertDialogFooter>
            <AlertDialogCancel disabled={close.isPending}>Keep open</AlertDialogCancel>
            <AlertDialogAction
              onClick={(e) => {
                e.preventDefault();
                void doClose();
              }}
              disabled={close.isPending}
              data-testid="risk-close-confirm"
            >
              {close.isPending ? 'Closing' : 'Close risk'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
