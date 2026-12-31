'use client';

import type { ColumnDef } from '@tanstack/react-table';
import { CheckCircle2, PencilLine, XCircle } from 'lucide-react';

import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableRowActions } from '@/components/data-table-row-actions';
import { StopRowClick } from '@/components/shared/form-field';
import { selectColumn } from '@/components/shared/select-column';
import { facetFilterFn } from '@/hooks/use-list-params';
import { relativeTime } from '@/lib/format';
import type { KnowledgeChange } from '@/lib/types/knowledge-changes';

import { FaqCheck, OriginChip, statusWord } from './change-chips';
import { decidable, editable } from './change-decisions';
import { ChangedWords } from './diff';

export type ChangeRow = KnowledgeChange & { onRowClick: (c: KnowledgeChange) => void; rowTestId: string };

/** The Changes queue's columns: the drafted pair or the words that changed, the source, the type, status and when. */
export function changeColumns({ onEdit, onApprove, onReject }: { onEdit: (c: KnowledgeChange) => void; onApprove: (c: KnowledgeChange) => void; onReject: (c: KnowledgeChange) => void }): ColumnDef<ChangeRow>[] {
  return [
    selectColumn<ChangeRow>((c) => c.summary, decidable),
    {
      id: 'summary',
      accessorFn: (c) => `${c.summary} ${c.documentTitle}`,
      header: ({ column }) => <DataTableColumnHeader column={column} title="Change" />,
      cell: ({ row }) => {
        const c = row.original;
        return (
          <div className="flex max-w-xl min-w-64 flex-col items-start gap-1 whitespace-normal">
            <div className="font-medium break-words">{c.faq?.question ?? c.documentTitle}</div>
            {c.faq ? <div className="line-clamp-2 text-sm break-words text-muted-foreground">{c.faq.answer}</div> : <ChangedWords before={c.before} after={c.after} />}
            {c.faq && <FaqCheck change={c} />}
          </div>
        );
      },
      enableHiding: false,
    },
    {
      id: 'source',
      header: 'Source',
      cell: ({ row }) => {
        const c = row.original;
        return (
          <div className="flex max-w-56 flex-col text-sm">
            <span className="truncate">{c.faq ? c.documentTitle : c.sourceName}</span>
            {!c.faq && (
              <span className="text-xs text-muted-foreground tabular-nums">
                {c.fromVersion} → {c.toVersion}
              </span>
            )}
          </div>
        );
      },
    },
    {
      accessorKey: 'origin',
      header: 'Type',
      cell: ({ row }) => <OriginChip origin={row.original.origin} />,
      filterFn: facetFilterFn,
      enableSorting: false,
    },
    {
      id: 'status',
      header: 'Status',
      cell: ({ row }) => <span className="text-sm whitespace-nowrap">{statusWord(row.original.status)}</span>,
    },
    {
      accessorKey: 'createdAt',
      header: ({ column }) => <DataTableColumnHeader column={column} title="When" />,
      cell: ({ row }) => <span className="text-xs whitespace-nowrap text-muted-foreground tabular-nums">{relativeTime(row.original.decidedAt ?? row.original.createdAt)}</span>,
    },
    {
      id: 'actions',
      meta: { className: 'w-10' },
      cell: ({ row }) =>
        decidable(row.original) ? (
          <StopRowClick>
            <DataTableRowActions
              row={row}
              actions={[
                editable(row.original)
                  ? { label: 'Edit', icon: PencilLine, onClick: (r) => onEdit(r.original) }
                  : { label: 'Approve', icon: CheckCircle2, onClick: (r) => onApprove(r.original) },
                { label: 'Reject', icon: XCircle, variant: 'destructive', onClick: (r) => onReject(r.original) },
              ]}
            />
          </StopRowClick>
        ) : null,
      enableHiding: false,
    },
  ];
}
