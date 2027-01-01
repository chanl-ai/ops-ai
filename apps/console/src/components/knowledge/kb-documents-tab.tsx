'use client';

import * as React from 'react';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import type { ColumnDef } from '@tanstack/react-table';
import { Archive, ArchiveRestore, BadgeCheck, CalendarClock, Download, ExternalLink, FileText, RefreshCw, Settings2, Unlink, Upload, UserRound } from 'lucide-react';
import { toast } from 'sonner';

import { toastSync } from '@/components/knowledge/sync-toast';
import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableRowActions } from '@/components/data-table-row-actions';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { DOC_TYPE_LABEL, FreshnessBadge, ITEM_STATUS_LABEL, ItemStatusBadge, ItemStatusReason, MimeIcon, SensitivityBadge } from '@/components/knowledge/knowledge-meta';
import { emptyDocumentsHint } from '@/components/knowledge/add-choices';
import { useAddDataSource } from '@/components/knowledge/add-data-source';
import { DetachSourceDialog } from '@/components/knowledge/detach-source-dialog';
import { stillAnswers } from '@/components/knowledge/still-answers';
import { DropZone, uploadRule } from '@/components/shared/file-upload';
import { StopRowClick } from '@/components/shared/form-field';
import { PageDropTarget } from '@/components/shared/page-drop-target';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { EmptyState } from '@/components/shared/empty-state';
import { SavedViewTabs } from '@/components/shared/saved-view-tabs';
import { selectColumn } from '@/components/shared/select-column';
import { ListEmpty, QueryError } from '@/components/shared/query-states';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import type { StartNarrowing } from '@/components/knowledge/test-sheet';
import { useExportDocuments, useKbDocuments, useSyncSource } from '@/hooks/knowledge-queries';
import { useUploadLimits } from '@/hooks/file-queries';
import { useCan } from '@/hooks/me-queries';
import { useCreatedRows } from '@/hooks/use-created-rows';
import { facetFilterFn, useListParams } from '@/hooks/use-list-params';
import { count, relativeTime } from '@/lib/format';
import type { DocType, DocumentFilters, DocumentRow, ItemStatus, KbSourceView, KnowledgeBaseDetail } from '@/lib/types/knowledge';

import { DocumentPanel } from '@/components/knowledge/document-panel';
import { DocumentsBulk, type BulkAsk } from '@/components/knowledge/documents-bulk';
import { TrustBadges } from '@/components/knowledge/document-trust';
import { serverPagination } from '@/components/shared/server-pagination';

type Row = DocumentRow & { onRowClick: (d: DocumentRow) => void };

/** Where a document came from, under its title: a web page's address, who typed a page, else its source. */
function origin(d: DocumentRow) {
  if (d.docType === 'web' && d.url) return d.url.replace(/^https?:\/\//, '');
  // The typist, never the owner: a page with no typist recorded shows its source.
  const from = d.docType === 'typed' && d.typedBy ? `Typed by ${d.typedByName || d.typedBy}` : d.sourceName;
  // Files of one name from different folders are told apart by the folder; an app's path is its own id, not a folder.
  const folder = d.docType === 'app' ? '' : d.path.split('/').slice(0, -1).join('/');
  return folder ? `${from} · ${folder}` : from;
}

/** How a document is kept current, by the `feed` kb-service gives it: added by hand, or by a website, app or push. */
const FEED_LABEL: Record<DocumentRow['feed'], string> = { uploaded: 'Uploaded', synced: 'Synced' };

const answersNote = (d: DocumentRow) => (d.answeringVersion ? stillAnswers(d.answeringVersion) : undefined);

/** The table's columns the server sorts by, each with its `sortBy` value. */
const SORT_COLUMNS = { title: 'title', refreshed: 'processedAt' };

/** The clean-up views: each is the filters it sends, and what an empty one says. */
const VIEWS: { id: string; label: string; filters: DocumentFilters; empty?: [string, string] }[] = [
  { id: 'all', label: 'All documents', filters: {} },
  { id: 'empty', label: 'Empty', filters: { empty: ['true'] }, empty: ['No empty documents', 'Documents with no readable text appear here.'] },
  { id: 'unused', label: 'Unused', filters: { unused: ['true'] }, empty: ['No unused documents', 'Documents not cited in the last 90 days appear here.'] },
  { id: 'unowned', label: 'Unowned', filters: { unowned: ['true'] }, empty: ['No unowned documents', 'Documents whose owner has left appear here.'] },
  { id: 'stale', label: 'Stale', filters: { freshness: ['stale'] }, empty: ['No stale documents', 'Documents past their sync or review date appear here.'] },
  { id: 'needs_check', label: 'Needs my check', filters: { needsCheck: ['true'] }, empty: ['Nothing needs your check', 'Documents you own that are flagged or due for review appear here.'] },
  { id: 'retired', label: 'Retired', filters: { state: ['retired'] }, empty: ['No retired documents', 'A retired document leaves search and answers, and can be restored from here.'] },
];

/**
 * The base's one data sources table: every document with its type, source, status, pieces, freshness, collection and
 * last refresh, filtered by kb-service. Builders add data from the Add data source menu or by dropping files or folders
 * anywhere on the tab. `?status=`, `?freshness=` and `?feed=` preset the filters; `?doc=` opens one.
 */
export function KbDocumentsTab({ kb, canBuild, onNarrowed }: { kb: KnowledgeBaseDetail; canBuild: boolean; /** Told the one collection, source and tag the list is filtered to, for a test opened over it. */ onNarrowed?: (narrowing: StartNarrowing) => void }) {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const created = useCreatedRows<Row>();
  const sync = useSyncSource();
  const limits = useUploadLimits();
  const limit = limits.data?.perPurpose.find((l) => l.purpose === 'knowledge_source');
  const add = useAddDataSource(kb, { pageAdded: (d) => created.show({ ...d, onRowClick: (x: DocumentRow) => setDoc(x.id) }) });
  const initialFilters = React.useMemo(
    () => (['status', 'freshness', 'feed'] as const).flatMap((k) => (params.get(k) ? [{ id: k, value: [params.get(k)!] }] : [])),
    // Only the URL at mount presets filters; later changes come from the toolbar.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );
  const list = useListParams<DocumentFilters>('title', 20, undefined, SORT_COLUMNS);
  const canEdit = useCan('knowledge', 'edit') === true;
  // A test narrows to one of each, so a filter holding several is left out of it.
  const only = (values?: string[]) => (values?.length === 1 ? values[0] : undefined);
  const oneCollection = only(list.params.filters?.collection);
  const oneSource = only(list.params.filters?.sourceId);
  const oneTag = only(list.params.filters?.tags);
  const sourceName = kb.attached.find((a) => a.source.id === oneSource)?.source.name;
  React.useEffect(() => {
    onNarrowed?.({ collection: oneCollection, source: oneSource ? { id: oneSource, label: sourceName ?? oneSource } : null, tag: oneTag ?? null });
  }, [onNarrowed, oneCollection, oneSource, sourceName, oneTag]);
  const [viewId, setViewId] = React.useState('all');
  const view = VIEWS.find((v) => v.id === viewId) ?? VIEWS[0];
  const views = canEdit ? VIEWS : VIEWS.filter((v) => v.id !== 'needs_check');
  const params2 = { ...list.params, filters: { ...list.params.filters, ...view.filters } };
  const query = useKbDocuments(kb.id, params2, !!kb.indexing || kb.attached.some((a) => a.running));
  const exportCsv = useExportDocuments(kb.id);
  const [ask, setAsk] = React.useState<BulkAsk | null>(null);
  const [resetKey, setResetKey] = React.useState(0);
  const [detaching, setDetaching] = React.useState<KbSourceView | null>(null);
  const download = () =>
    exportCsv.mutate(params2, {
      onSuccess: ({ url, name }) => {
        const link = document.createElement('a');
        link.href = url;
        link.download = name;
        link.click();
        URL.revokeObjectURL(url);
      },
      onError: (e) => toast.error('Couldn’t export the documents', { description: e.message }),
    });
  const docId = params.get('doc');
  const setDoc = (id: string | null) => {
    const next = new URLSearchParams(params.toString());
    if (id) next.set('doc', id);
    else next.delete('doc');
    router.replace(`${pathname}?${next.toString()}`, { scroll: false });
  };

  const docs = query.data?.data ?? [];
  const rows: Row[] = React.useMemo(() => docs.map((d) => ({ ...d, onRowClick: (x: DocumentRow) => setDoc(x.id) })), [docs]); // eslint-disable-line react-hooks/exhaustive-deps
  const idx = docs.findIndex((d) => d.id === docId);
  const facets = query.data?.facets ?? {};

  const refresh = React.useCallback(
    (d: DocumentRow) =>
      // A document is refreshed by syncing the source it came from; kb-service has no per-document refresh.
      toastSync(sync.mutateAsync({ id: d.sourceId }), `Refreshing ${d.sourceName}, the source of ${d.title}…`, `Couldn’t refresh ${d.title}`),
    [sync],
  );

  const attached = kb.attached;
  // `add` is a new object each render; the ref keeps the columns from being rebuilt with it.
  const showAdd = React.useRef(add.show);
  showAdd.current = add.show;

  const columns = React.useMemo<ColumnDef<Row>[]>(
    () => [
      ...(canBuild ? [selectColumn<Row>((d) => d.title)] : []),
      {
        accessorKey: 'title',
        header: ({ column }) => <DataTableColumnHeader column={column} title="Title" />,
        cell: ({ row }) => (
          <div className="flex min-w-56 max-w-80 items-center gap-2">
            <MimeIcon mime={row.original.mimeType} />
            <div className="min-w-0">
              <div className="truncate font-medium">{row.original.title}</div>
              <div className="truncate text-xs text-muted-foreground" title={origin(row.original)}>{origin(row.original)}</div>
              {/* On a phone the Status column sits behind the table's sideways scroll, so the reason shows here. */}
              {row.original.status === 'failed' ? (
                <ItemStatusReason status="failed" reason={row.original.error ?? ''} note={answersNote(row.original)} className="mt-1 sm:hidden" testId={`doc-failed-note-${row.original.id}`} />
              ) : (
                row.original.answeringVersion && <ItemStatusReason status={row.original.status} note={answersNote(row.original)} className="mt-1 sm:hidden" testId={`doc-answering-note-${row.original.id}`} />
              )}
            </div>
          </div>
        ),
        enableHiding: false,
      },
      { accessorKey: 'docType', header: 'Type', cell: ({ row }) => <span className="whitespace-nowrap">{DOC_TYPE_LABEL[row.original.docType] ?? row.original.docType}</span>, filterFn: facetFilterFn },
      { accessorKey: 'feed', header: 'Origin', cell: ({ row }) => <span className="whitespace-nowrap text-muted-foreground">{FEED_LABEL[row.original.feed]}</span>, filterFn: facetFilterFn },
      { accessorKey: 'sourceId', header: 'Source', cell: ({ row }) => <span className="whitespace-nowrap text-muted-foreground">{row.original.sourceName}</span>, filterFn: facetFilterFn },
      {
        accessorKey: 'status',
        header: 'Status',
        // A status column stays on one line at its own width; the reason under a failed badge wraps inside min-w-48.
        meta: { kind: 'status' },
        cell: ({ row }) =>
          row.original.status === 'failed' ? (
            // The reason shows in the row, so a document that never indexed says why without a hover.
            <ItemStatusReason status="failed" reason={row.original.error ?? ''} note={answersNote(row.original)} className="min-w-48 max-w-64" testId={`doc-failed-${row.original.id}`} />
          ) : row.original.warning ? (
            // Indexed, but some pages could not be read; they say so in the row as a failure's reason does.
            <ItemStatusReason status={row.original.status} reason={row.original.warning} note={answersNote(row.original)} className="min-w-48 max-w-64" testId={`doc-warning-${row.original.id}`} />
          ) : row.original.state === 'retired' ? (
            <TrustBadges item={{ state: 'retired', verified: false }} />
          ) : row.original.answeringVersion ? (
            <ItemStatusReason status={row.original.status} note={answersNote(row.original)} className="min-w-48 max-w-64" testId={`doc-answering-${row.original.id}`} />
          ) : (
            <div className="flex flex-wrap items-center gap-1">
              <ItemStatusBadge status={row.original.status} />
              {(row.original.state === 'check_requested' || row.original.state === 'outdated') && <TrustBadges item={{ state: row.original.state, verified: false }} />}
            </div>
          ),
        filterFn: facetFilterFn,
      },
      { accessorKey: 'chunkCount', header: ({ column }) => <DataTableColumnHeader column={column} title="Chunks" />, cell: ({ row }) => (row.original.status === 'held' ? <span className="text-muted-foreground">Not indexed</span> : <span className="tabular-nums">{count(row.original.chunkCount)}</span>), meta: { label: 'Chunks' } },
      { accessorKey: 'freshness', header: 'Freshness', cell: ({ row }) => (row.original.staleReason === 'Review overdue' ? <TrustBadges item={{ state: 'unverified', verified: false, staleReason: 'Review overdue' }} /> : <FreshnessBadge reviewBy={row.original.reviewBy} freshness={row.original.freshness} />), filterFn: facetFilterFn },
      { id: 'staleReason', accessorFn: (r) => r.staleReason ?? '', header: 'Stale reason', cell: ({ row }) => <span className="whitespace-nowrap text-muted-foreground">{row.original.staleReason}</span>, filterFn: () => true },
      {
        accessorKey: 'collection',
        header: 'Collection',
        cell: ({ row }) => (
          <Badge variant="secondary" className="font-normal whitespace-nowrap">
            {row.original.collection || 'All'}
          </Badge>
        ),
        filterFn: facetFilterFn,
      },
      { id: 'refreshed', accessorFn: (r) => r.processedAt ?? r.modifiedAt, header: ({ column }) => <DataTableColumnHeader column={column} title="Last refreshed" />, cell: ({ row }) => <span className="whitespace-nowrap text-muted-foreground">{relativeTime(row.original.processedAt ?? row.original.modifiedAt)}</span> },
      { accessorKey: 'sensitivity', header: 'Sensitivity', cell: ({ row }) => <SensitivityBadge level={row.original.sensitivity} />, filterFn: facetFilterFn },
      {
        id: 'tags',
        accessorFn: (r) => r.tags.join(','),
        header: () => <span className="text-xs">Tags</span>,
        cell: ({ row }) => (
          <div className="flex flex-wrap gap-1">
            {row.original.tags.slice(0, 3).map((t) => (
              <Badge key={t} variant="secondary" className="font-normal">
                {t}
              </Badge>
            ))}
          </div>
        ),
        filterFn: () => true,
      },
      {
        id: 'actions',
        meta: { className: 'sticky right-0 z-[1] w-10 bg-card shadow-[-8px_0_8px_-8px_rgb(0_0_0/0.12)]' },
        cell: ({ row }) => (
          <StopRowClick>
            <DataTableRowActions
              row={row}
              actions={[
                { label: 'Open', icon: ExternalLink, onClick: (r) => r.original.onRowClick(r.original) },
                ...(canBuild
                  ? [
                      // An uploaded document has nowhere to be read again from; it changes when its file is uploaded again.
                      ...(row.original.feed === 'synced'
                        ? [{ label: 'Refresh', icon: RefreshCw, onClick: (r: { original: Row }) => refresh(r.original) }]
                        : row.original.docType === 'typed'
                          ? []
                          : [{ label: 'Upload again', icon: Upload, onClick: () => showAdd.current('files') }]),
                      { label: 'Settings', icon: Settings2, onClick: (r: { original: Row }) => router.push(`/data/sources/${r.original.sourceId}?tab=settings`) },
                      // A synced source is detached from its own row under Sources.
                      ...(row.original.feed === 'uploaded'
                        ? [{ label: `Detach ${row.original.sourceName}`, icon: Unlink, variant: 'destructive' as const, onClick: (r: { original: Row }) => setDetaching(attached.find((a) => a.sourceId === r.original.sourceId) ?? null) }]
                        : []),
                    ]
                  : []),
              ]}
            />
          </StopRowClick>
        ),
        enableHiding: false,
      },
    ],
    [canBuild, refresh, router, attached],
  );

  if (query.isPending) return <PageSkeleton statCards={0} tableRows={8} />;
  if (query.isError && !query.data) return <QueryError what="documents" onRetry={() => query.refetch()} error={query.error} retrying={query.isFetching} />;

  const rule = `${limits.isPending ? 'Loading limits…' : `${uploadRule(limit)}.`} Uploaded files do not sync: to change one, upload it again.`;
  const facet = (key: keyof DocumentFilters, value: string) => facets[key]?.[value] ?? 0;
  const types = Object.keys(facets.docType ?? {}).sort() as DocType[];

  return (
    <PageDropTarget onFiles={add.addFiles} label={`Drop to add to ${kb.name}`} disabled={!canBuild} className="flex flex-col gap-3">
      {canBuild && <DropZone title="Drop files or a folder here to add them" rule={rule} scanning={limits.data?.scanning} onChoose={() => add.show('files')} onFiles={add.addFiles} testId="kb-documents-drop" />}
      <SavedViewTabs
        ariaLabel="Document views"
        presets={views.map((v) => ({ id: v.id, label: v.label }))}
        savedViews={[]}
        activePresetId={viewId}
        activeSavedViewId={null}
        onSelectPreset={(id) => {
          setViewId(id);
          list.reset();
          setResetKey((k) => k + 1);
        }}
        onSelectSavedView={() => undefined}
        onSaveView={() => undefined}
        onDeleteView={() => undefined}
        canSave={false}
      />
      <DataTableWithViews
        selectionResetKey={resetKey}
        bulkActions={
          canBuild
            ? [
                { label: 'Verify documents', icon: BadgeCheck, onClick: (rows: Row[]) => setAsk({ action: 'verify', rows }) },
                { label: 'Set document owner', icon: UserRound, onClick: (rows: Row[]) => setAsk({ action: 'owner', rows }) },
                { label: 'Set review dates', icon: CalendarClock, onClick: (rows: Row[]) => setAsk({ action: 'review', rows }) },
                { label: 'Retire documents', icon: Archive, onClick: (rows: Row[]) => setAsk({ action: 'retire', rows }) },
                { label: 'Restore documents', icon: ArchiveRestore, onClick: (rows: Row[]) => setAsk({ action: 'restore', rows }) },
              ]
            : undefined
        }
        columns={columns}
        data={rows}
        getRowId={(r) => r.id}
        created={created}
        searchColumn="title"
        searchPlaceholder="Search documents…"
        hideViewSwitcher
        rowNoun="document"
        toolbarExtra={
          <>
            <Button variant="outline" size="sm" data-testid="documents-export" disabled={exportCsv.isPending} onClick={download}>
              <Download className="size-4" /> Export CSV
            </Button>
            {canBuild && add.menu}
          </>
        }
        initialColumnFilters={initialFilters}
        initialColumnVisibility={{ docType: true, feed: true, sourceId: true, status: true, chunkCount: true, freshness: true, staleReason: false, collection: true, refreshed: true, sensitivity: false, tags: false }}
        filters={[
          { column: 'feed', title: 'Origin', options: (Object.keys(FEED_LABEL) as DocumentRow['feed'][]).map((f) => ({ label: FEED_LABEL[f], value: f, count: facet('feed', f) })) },
          { column: 'docType', title: 'Type', options: types.map((t) => ({ label: DOC_TYPE_LABEL[t] ?? t, value: t, count: facet('docType', t) })) },
          { column: 'status', title: 'Status', options: (['indexed', 'pending', 'processing', 'failed', 'partial'] as ItemStatus[]).map((s) => ({ label: ITEM_STATUS_LABEL[s], value: s, count: facet('status', s) })) },
          { column: 'sourceId', title: 'Source', options: kb.attached.map((a) => ({ label: a.source.name, value: a.sourceId, count: facet('sourceId', a.sourceId) })) },
          { column: 'collection', title: 'Collection', options: Object.keys(facets.collection ?? {}).sort().map((c) => ({ label: c, value: c, count: facet('collection', c) })) },
          { column: 'freshness', title: 'Freshness', options: [{ label: 'Fresh', value: 'fresh', count: facet('freshness', 'fresh') }, { label: 'Stale', value: 'stale', count: facet('freshness', 'stale') }, { label: 'No schedule', value: 'no_schedule', count: facet('freshness', 'no_schedule') }] },
          { column: 'staleReason', title: 'Stale reason', options: [{ label: 'Sync overdue', value: 'sync_overdue', count: facet('staleReason', 'sync_overdue') }, { label: 'Review overdue', value: 'review_overdue', count: facet('staleReason', 'review_overdue') }] },
        ]}
        onColumnFiltersChange={list.onColumnFiltersChange}
        serverPagination={serverPagination(list, query)}
        serverSorting={list.serverSort}
        emptyState={
          view.empty && !list.isFiltered ? (
            <EmptyState icon={FileText} title={view.empty[0]} description={view.empty[1]} action={{ label: 'Show all documents', onClick: () => setViewId('all') }} />
          ) : (
          <ListEmpty
            icon={FileText}
            noun="documents"
            filtered={list.isFiltered}
            description={canBuild ? emptyDocumentsHint() : 'A document is one item a source produced: a file, a page or a set of rows.'}
          />
          )
        }
      />
      {canBuild && query.data?.bulkMax ? <p className="text-xs text-muted-foreground">Up to {query.data.bulkMax} documents at a time.</p> : null}
      <DetachSourceDialog kb={kb} source={detaching} onClose={() => setDetaching(null)} />
      <DocumentsBulk ask={ask} onClose={() => setAsk(null)} onDone={() => setResetKey((k) => k + 1)} />

      <DocumentPanel
        itemId={docId}
        onClose={() => setDoc(null)}
        onOpenItem={setDoc}
        navigation={
          idx >= 0
            ? {
                currentIndex: idx,
                totalCount: docs.length,
                onPrev: idx > 0 ? () => setDoc(docs[idx - 1].id) : undefined,
                onNext: idx < docs.length - 1 ? () => setDoc(docs[idx + 1].id) : undefined,
              }
            : undefined
        }
      />
      {add.dialogs}
    </PageDropTarget>
  );
}
