'use client';

import * as React from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { FileText, LibraryBig, Palette, Plus, Presentation, Trash2 } from 'lucide-react';
import { nanoid } from 'nanoid';
import Link from 'next/link';
import { useRouter } from 'next/navigation';

import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { AskNewBox } from '@/components/documents/ask-new-box';
import { KINDS, KindTabs } from '@/components/documents/kind-tabs';
import { DocumentMenu, LibraryCard, LibrarySkeleton } from '@/components/documents/library-card';
import { NewDocumentDialog } from '@/components/documents/new-document-dialog';
import { PageLayout } from '@/components/page-layout';
import { DisabledReason } from '@/components/shared/disabled-reason';
import { ListEmpty, NoAccess, QueryError } from '@/components/shared/query-states';
import { serverPagination } from '@/components/shared/server-pagination';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { useCan } from '@/hooks/me-queries';
import { useCreateParam } from '@/hooks/use-create-param';
import { useListParams, wordsFilterFn } from '@/hooks/use-list-params';
import { useTabParam } from '@/hooks/use-tab-param';
import { isOffered, useCreateWritten, useWrittenList } from '@/hooks/written-queries';
import { relativeTime } from '@/lib/format';
import { LIBRARY, NEW_DOCUMENT } from '@/lib/nav';
import type { WrittenRow } from '@/lib/types/written';
import { leaveAsk } from '@/lib/written/ask';

const COLUMNS: ColumnDef<WrittenRow>[] = [
  {
    accessorKey: 'title',
    header: ({ column }) => <DataTableColumnHeader column={column} title="Title" />,
    cell: ({ row }) => (
      <span className="flex min-w-0 items-center gap-2 text-sm font-medium">
        {row.original.kind === 'deck' ? <Presentation className="size-4 shrink-0 text-muted-foreground" aria-hidden /> : <FileText className="size-4 shrink-0 text-muted-foreground" aria-hidden />}
        <span className="truncate">{row.original.title}</span>
      </span>
    ),
    filterFn: wordsFilterFn<WrittenRow>(['title']),
    enableSorting: false,
    enableHiding: false,
  },
  { id: 'revision', header: 'Version', cell: ({ row }) => <span className="text-sm text-muted-foreground tabular-nums">{row.original.version}</span> },
  { id: 'changed', header: 'Changed', cell: ({ row }) => <span className="text-sm text-muted-foreground tabular-nums">{relativeTime(row.original.updatedAt)}</span> },
  { id: 'actions', cell: ({ row }) => <DocumentMenu item={row.original} />, enableSorting: false, enableHiding: false },
];

/** Asked only to know whether there are any slides. */
const ONE = { page: 1, pageSize: 1 };
const GRID = 'grid grid-cols-1 gap-6 @xl/main:grid-cols-2 @4xl/main:grid-cols-3';

export default function LibraryPage() {
  const router = useRouter();
  const canView = useCan(LIBRARY.area, LIBRARY.action);
  const canCreate = useCan(NEW_DOCUMENT.area, NEW_DOCUMENT.action) === true;
  const list = useListParams('title');
  const [kind, setKind] = useTabParam(KINDS, 'document');
  const query = useWrittenList(kind, list.params, canView === true);
  const decks = useWrittenList('deck', ONE, canView === true);
  const slides = kind === 'deck';
  const create = useCreateWritten();
  // Why "New" is off is the server's to say.
  const mayMake = query.data?.can.create;
  const [naming, setNaming] = React.useState(false);
  // A link opens New with one template chosen: `?create=<template id>`.
  const [linked, setLinked, template] = useCreateParam();
  const [filterResetKey, setFilterResetKey] = React.useState(0);
  // One key for one title, so pressing Create again after a lost answer opens the document already made.
  const attempt = React.useRef({ title: '', key: '' });
  const start = () => {
    attempt.current = { title: '', key: '' };
    create.reset();
    setNaming(true);
  };
  const make = (title: string) => {
    if (attempt.current.title !== title) attempt.current = { title, key: nanoid() };
    create.mutate({ kind: 'document', title, key: attempt.current.key }, { onSuccess: (item) => router.push(`/work/library/${encodeURIComponent(item.id)}`) });
  };

  return (
    <PageLayout icon={LibraryBig} title="Library" description="Documents and slides you have written."
      actions={
        <>
          {isOffered('brand') && canView === true && (
            <Button variant="ghost" asChild>
              <Link href="/work/library/brand" data-testid="library-brand">
                <Palette aria-hidden /> Brand
              </Link>
            </Button>
          )}
          {isOffered('listDeleted') && canView === true && (
            <Button variant="ghost" asChild>
              <Link href="/work/library/deleted" data-testid="library-deleted">
                <Trash2 aria-hidden /> Deleted
              </Link>
            </Button>
          )}
          {mayMake && (!mayMake.ok || query.data?.data.length || list.isFiltered) ? (
            <DisabledReason reason={mayMake.ok ? undefined : (mayMake.reason ?? undefined)}>
              <Button type="button" onClick={start} disabled={!mayMake.ok} data-testid="library-new">
                <Plus aria-hidden /> New
              </Button>
            </DisabledReason>
          ) : null}
        </>
      }
    >
      {canView === false ? (
        <NoAccess what="the library" needs={LIBRARY} />
      ) : query.isPending ? (
        <div className="flex flex-col gap-4">
          <Skeleton className="h-9 w-64" />
          <LibrarySkeleton className={GRID} />
        </div>
      ) : query.isError && !query.data ? (
        <QueryError what="documents" onRetry={() => void query.refetch()} retrying={query.isFetching} error={query.error} />
      ) : (
        <div className="flex flex-col gap-2">
          {mayMake?.ok && (
            <AskNewBox
              onAsk={(content) => {
                leaveAsk('new', { content });
                router.push('/chat');
              }}
            />
          )}
          <KindTabs kind={kind} onKind={(next) => (setFilterResetKey((k) => k + 1), list.reset(), setKind(next))} shown={slides || !!decks.data?.data.length}>
          <DataTableWithViews
            columns={COLUMNS}
            data={query.data.data.map((d) => ({ ...d, onRowClick: (x: WrittenRow) => router.push(`/work/library/${encodeURIComponent(x.id)}`), href: `/work/library/${encodeURIComponent(d.id)}` }))}
            getRowId={(d) => d.id}
            searchColumn="title"
            searchPlaceholder={slides ? 'Search slides…' : 'Search documents…'}
            filterResetKey={filterResetKey}
            onColumnFiltersChange={list.onColumnFiltersChange}
            serverPagination={serverPagination(list, query)}
            defaultView="grid"
            gridClassName={GRID}
            renderGridItem={(d) => <LibraryCard item={d} />}
            rowNoun={slides ? 'deck' : 'document'}
            emptyState={
              <ListEmpty
                icon={slides ? Presentation : FileText}
                noun={slides ? 'slides' : 'documents'}
                filtered={list.isFiltered}
                onClear={() => setFilterResetKey((k) => k + 1)}
                createLabel={canCreate && !slides ? 'New document' : undefined}
                onCreate={start}
                description={slides ? 'Open a document and choose Make slides.' : 'Type one, or ask for it.'}
              />
            }
          />
          </KindTabs>
        </div>
      )}
      {canCreate && <NewDocumentDialog open={naming || linked} onOpenChange={(open) => { setNaming(open); if (linked && !open) setLinked(false); }} from={template ?? undefined} onCreate={make} creating={create.isPending} problem={create.error} onMade={(id) => router.push(`/chat?document=${encodeURIComponent(id)}`)} />}
    </PageLayout>
  );
}
