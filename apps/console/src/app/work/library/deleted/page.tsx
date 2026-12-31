'use client';

import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { SearchX, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { KINDS, KindTabs } from '@/components/documents/kind-tabs';
import { PageLayout } from '@/components/page-layout';
import { EmptyState } from '@/components/shared/empty-state';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { ListEmpty, NoAccess, QueryError } from '@/components/shared/query-states';
import { serverPagination } from '@/components/shared/server-pagination';
import { TextCell } from '@/components/shared/table-cells';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { useCan } from '@/hooks/me-queries';
import { useListParams, wordsFilterFn } from '@/hooks/use-list-params';
import { useTabParam } from '@/hooks/use-tab-param';
import { isMocked, isOffered, useDeletedList, useUndelete } from '@/hooks/written-queries';
import { relativeTime } from '@/lib/format';
import { LIBRARY } from '@/lib/nav';
import type { WrittenRow } from '@/lib/types/written';

const BACK = { label: 'Back to Library', href: '/work/library' };

/** Asked only to know whether any slides were deleted. */
const ONE = { page: 1, pageSize: 1 };

/** The deleted documents and slides that can still be brought back. */
export default function DeletedDocumentsPage() {
  const canView = useCan(LIBRARY.area, LIBRARY.action);
  const list = useListParams('title');
  const [kind, setKind] = useTabParam(KINDS, 'document');
  const query = useDeletedList(kind, list.params, canView === true);
  const decks = useDeletedList('deck', ONE, canView === true);
  const slides = kind === 'deck';
  const undelete = useUndelete();
  const [filterResetKey, setFilterResetKey] = React.useState(0);
  const offered = isOffered('listDeleted');

  const columns: ColumnDef<WrittenRow>[] = [
    {
      accessorKey: 'title',
      header: ({ column }) => <DataTableColumnHeader column={column} title="Title" />,
      // The date sits under the title, so that "Bring back" stays on screen on a phone.
      cell: ({ row }) => (
        <div className="min-w-0">
          {/* Narrower on a phone, so the button beside it fits. */}
          <TextCell className="max-w-48 text-sm font-medium sm:max-w-md">{row.original.title}</TextCell>
          {row.original.restorableUntil && <p className="text-xs text-muted-foreground tabular-nums">Removed for good {relativeTime(row.original.restorableUntil)}</p>}
        </div>
      ),
      filterFn: wordsFilterFn<WrittenRow>(['title']),
      enableSorting: false,
      enableHiding: false,
    },
    {
      id: 'actions',
      enableSorting: false,
      enableHiding: false,
      cell: ({ row }) =>
        isOffered('undelete') && (
          <Button
            variant="outline"
            size="sm"
            disabled={undelete.isPending}
            onClick={() =>
              undelete.mutate(row.original.id, {
                onSuccess: () => toast.success(`Brought back “${row.original.title}”`),
                onError: (e) => toast.error('Couldn’t bring it back', { description: e.message }),
              })
            }
            data-testid={`library-bring-back-${row.original.id}`}
          >
            Bring back
          </Button>
        ),
    },
  ];

  return (
    <PageLayout icon={Trash2} title="Deleted" description="Each one can be brought back until it is removed for good." backHref={BACK.href} badge={isMocked('listDeleted') ? <Badge variant="outline">Mocked</Badge> : undefined}>
      {!offered ? (
        <EmptyState icon={SearchX} title="Not found" description="Deleted documents cannot be listed here yet." action={BACK} />
      ) : canView === false ? (
        <NoAccess what="the library" needs={LIBRARY} />
      ) : query.isPending ? (
        <PageSkeleton statCards={0} tableRows={5} />
      ) : query.isError && !query.data ? (
        <QueryError what="deleted documents" onRetry={() => void query.refetch()} retrying={query.isFetching} error={query.error} back={BACK} />
      ) : (
        <KindTabs kind={kind} onKind={(next) => (setFilterResetKey((k) => k + 1), list.reset(), setKind(next))} shown={slides || !!decks.data?.data.length}>
        <DataTableWithViews
          columns={columns}
          data={query.data.data}
          getRowId={(d) => d.id}
          searchColumn="title"
          searchPlaceholder={slides ? 'Search deleted slides…' : 'Search deleted documents…'}
          filterResetKey={filterResetKey}
          onColumnFiltersChange={list.onColumnFiltersChange}
          serverPagination={serverPagination(list, query)}
          rowNoun={slides ? 'deleted deck' : 'deleted document'}
          emptyState={<ListEmpty icon={Trash2} noun={slides ? 'deleted slides' : 'deleted documents'} filtered={list.isFiltered} onClear={() => setFilterResetKey((k) => k + 1)} description="Nothing is waiting to be brought back." />}
        />
        </KindTabs>
      )}
    </PageLayout>
  );
}
