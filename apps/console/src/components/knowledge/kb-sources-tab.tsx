'use client';

import * as React from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useQueryClient } from '@tanstack/react-query';
import type { ColumnDef } from '@tanstack/react-table';
import { ExternalLink, Loader2, Plug, RefreshCw, Unlink } from 'lucide-react';

import { toastSync } from '@/components/knowledge/sync-toast';
import { DataTableColumnHeader } from '@/components/data-table-column-header';
import { DataTableRowActions } from '@/components/data-table-row-actions';
import { DataTableWithViews } from '@/components/data-table-with-views';
import { retryLine, RUN_LABEL, scheduleLabel, SourceHealthText, SourceKindIcon, waitingWords } from '@/components/knowledge/knowledge-meta';
import { emptySources } from '@/components/knowledge/add-choices';
import { useAddDataSource } from '@/components/knowledge/add-data-source';
import { DetachSourceDialog } from '@/components/knowledge/detach-source-dialog';
import { ListCell, TextCell } from '@/components/shared/table-cells';
import { EmptyState } from '@/components/shared/empty-state';
import { StopRowClick } from '@/components/shared/form-field';
import { Badge } from '@/components/ui/badge';
import { kk, useSource, useSyncAsked, useSyncSource } from '@/hooks/knowledge-queries';
import { facetFilterFn } from '@/hooks/use-list-params';
import { count, relativeTime } from '@/lib/format';
import type { KbSourceView, KnowledgeBaseDetail, Source, SourceHealth, SyncRun } from '@/lib/types/knowledge';

type Row = KbSourceView & { onRowClick: (r: KbSourceView) => void };

/** Likely questions are "Questions", FAQ drafts are "drafts"; a step waiting for the knowledge owner says so. */
function faqLabel(s: Source) {
  const q = s.ingest.strategies.includes('faq');
  const p = s.ingest.strategies.includes('faq_pairs');
  if (!q && !p) return null;
  return q && p ? 'Questions + drafts' : q ? 'Questions' : 'Drafts';
}

const HEALTH_OPTIONS: { label: string; value: SourceHealth['state'] }[] = [
  { label: 'Healthy', value: 'healthy' },
  { label: 'Failing', value: 'failing' },
  { label: 'Needs reconnect', value: 'needs_reconnect' },
  { label: 'Never synced', value: 'never' },
];

/** A run's progress in words: how many items it has checked of how many it found. */
function runProgress(run: SyncRun) {
  const done = run.counts.checked ?? run.counts.upserted ?? 0;
  return run.counts.total ? `Syncing ${count(done)} of ${count(run.counts.total)}` : 'Syncing';
}

/** The words the source's Runs give a run nothing is working on: queued, or due another try. */
const notWorking = (run: SyncRun) => retryLine(run) ?? waitingWords(run) ?? (run.status === 'queued' ? RUN_LABEL.queued : undefined);

/**
 * When the source last synced, or that it is syncing now. A sync asked for here shows from the click, since a short one
 * has ended before its run is first read.
 */
function LastSync({ source, run }: { source: KbSourceView; run: SyncRun | null }) {
  const asked = useSyncAsked(source.sourceId);
  const waits = run && notWorking(run);
  if (waits)
    return (
      <div data-testid="kb-source-syncing">
        <TextCell className="text-muted-foreground">{waits}</TextCell>
      </div>
    );
  if (run || asked)
    return (
      <span className="inline-flex items-center gap-1.5 whitespace-nowrap text-primary" data-testid="kb-source-syncing">
        <Loader2 className="size-3.5 animate-spin" /> {run ? runProgress(run) : 'Syncing'}
      </span>
    );
  return <span className="whitespace-nowrap text-muted-foreground">{relativeTime(source.source.lastSyncAt)}</span>;
}

/**
 * The run this tab started, with its progress, read from the source's own detail while it runs; the base is refetched
 * once that run has ended. Runs started elsewhere (the schedule) show through the base's own polling.
 */
function useWatchedRun(kbId: string) {
  const qc = useQueryClient();
  const [id, setId] = React.useState<string | null>(null);
  const watched = useSource(id ?? '', !!id);
  const running = watched.data?.running ?? null;
  React.useEffect(() => {
    if (!id || !watched.data || running) return;
    setId(null);
    void qc.invalidateQueries({ queryKey: kk.kb(kbId) });
  }, [id, watched.data, running, qc, kbId]);
  return { watch: setId, sourceId: id, run: running };
}

/**
 * The sources that keep feeding this knowledge base (a website, an app, a push), each with its kind, schedule, last
 * sync, health as kb-service keeps it, items and FAQ steps. Read from the base's own detail, which lists every
 * attached source; uploaded files and typed pages change only when added again, so they are listed under Documents.
 */
/** `canBuild` is the knowledge base's own edit flag; adding, attaching, syncing and detaching are hidden from anyone without it. */
export function KbSourcesTab({ kb, canBuild }: { kb: KnowledgeBaseDetail; canBuild: boolean }) {
  const router = useRouter();
  const syncSource = useSyncSource();
  const [detaching, setDetaching] = React.useState<KbSourceView | null>(null);

  const watched = useWatchedRun(kb.id);
  const add = useAddDataSource(kb, { sourceCreated: (s) => watched.watch(s.id) });
  const empty = emptySources();
  const openSource = React.useCallback((r: KbSourceView) => router.push(`/data/sources/${r.sourceId}`), [router]);
  const syncNow = React.useCallback(
    (r: KbSourceView) =>
      toastSync(
        syncSource.mutateAsync({ id: r.sourceId }).then((run) => (watched.watch(r.sourceId), run)),
        `Syncing ${r.source.name}…`,
        `Couldn’t sync ${r.source.name}`,
      ),
    [syncSource, watched.watch],
  );
  const rows: Row[] = React.useMemo(() => kb.attached.filter((a) => a.source.feed === 'synced').map((a) => ({ ...a, onRowClick: openSource })), [kb.attached, openSource]);
  const uploads = kb.attached.length - rows.length;

  const columns = React.useMemo<ColumnDef<Row>[]>(
    () => [
      {
        id: 'name',
        accessorFn: (r) => r.source.name,
        header: ({ column }) => <DataTableColumnHeader column={column} title="Source" />,
        cell: ({ row }) => (
          <div className="min-w-48">
            <div className="truncate font-medium">{row.original.source.name}</div>
            <div className="truncate text-xs text-muted-foreground">{row.original.source.scopeSummary}</div>
            {row.original.source.waitingHosts.length > 0 && (
              <div className="flex items-center gap-1 text-xs text-warning-text" data-testid="kb-source-host-waiting">
                <span className="shrink-0">Waiting for an admin to approve</span>
                <ListCell values={row.original.source.waitingHosts.map((w) => w.host)} shown={1} label="Hosts waiting for approval" />
              </div>
            )}
          </div>
        ),
        enableHiding: false,
      },
      {
        id: 'kind',
        accessorFn: (r) => r.source.kindLabel,
        filterFn: facetFilterFn,
        header: 'Kind',
        cell: ({ row }) => (
          <span className="flex items-center gap-1.5 whitespace-nowrap">
            <SourceKindIcon kind={row.original.source.kind} />
            {row.original.source.kindLabel}
          </span>
        ),
      },
      { id: 'schedule', header: 'Schedule', cell: ({ row }) => <span className="whitespace-nowrap">{row.original.source.status === 'paused' ? 'Paused' : scheduleLabel(row.original.source.schedule)}</span> },
      {
        id: 'sync',
        header: 'Last sync',
        cell: ({ row }) => <LastSync source={row.original} run={watched.sourceId === row.original.sourceId ? watched.run : null} />,
      },
      {
        id: 'health',
        accessorFn: (r) => r.source.health?.state ?? 'never',
        filterFn: facetFilterFn,
        // Sorted by the last good sync, newest first by default; a source never synced well sorts last.
        sortingFn: (a, b) => (a.original.source.health?.lastGoodSyncAt ?? '').localeCompare(b.original.source.health?.lastGoodSyncAt ?? ''),
        header: ({ column }) => <DataTableColumnHeader column={column} title="Health" />,
        cell: ({ row }) => (
          <div className="flex flex-col">
            <SourceHealthText health={row.original.source.health} failed={row.original.source.itemsFailed} />
            {row.original.source.health?.lastGoodSyncAt && <span className="text-xs text-muted-foreground">Last good {relativeTime(row.original.source.health.lastGoodSyncAt)}</span>}
          </div>
        ),
      },
      { id: 'items', header: 'Items', cell: ({ row }) => <span className="tabular-nums">{count(row.original.source.itemsIndexed)}</span> },
      {
        id: 'faqs',
        header: 'FAQs',
        cell: ({ row }) => {
          const label = faqLabel(row.original.source);
          if (!label) return <span className="text-muted-foreground">Off</span>;
          return (
            <span className="flex flex-col items-start gap-1">
              <Badge variant="secondary" className="font-normal whitespace-nowrap">
                {label}
              </Badge>
              {row.original.source.ingest.approval.status === 'pending' && <span className="text-xs whitespace-nowrap text-warning-text">Approval pending</span>}
            </span>
          );
        },
      },
      {
        id: 'actions',
        meta: { className: 'sticky right-0 z-[1] w-10 bg-card shadow-[-8px_0_8px_-8px_rgb(0_0_0/0.12)]' },
        cell: ({ row }) => (
          <StopRowClick>
            <DataTableRowActions
              row={row}
              actions={[
                { label: 'Open source', icon: ExternalLink, onClick: (r) => openSource(r.original) },
                ...(canBuild
                  ? [
                      { label: 'Sync now', icon: RefreshCw, onClick: (r: { original: KbSourceView }) => syncNow(r.original) },
                      { label: 'Detach', icon: Unlink, variant: 'destructive' as const, onClick: (r: { original: KbSourceView }) => setDetaching(r.original) },
                    ]
                  : []),
              ]}
            />
          </StopRowClick>
        ),
        enableHiding: false,
      },
    ],
    [openSource, syncNow, canBuild, watched.run, watched.sourceId],
  );

  // Facet values come from the base's own detail, which lists every source it reads, so nothing is fetched to fill them.
  const kindOptions = [...new Set(rows.map((r) => r.source.kindLabel))].map((t) => ({ label: t, value: t }));

  return (
    <div className="flex flex-col gap-3">
      <DataTableWithViews
        columns={columns}
        data={rows}
        getRowId={(r) => r.sourceId}
        searchColumn="name"
        searchPlaceholder="Search sources…"
        hideViewSwitcher
        rowNoun="source"
        initialColumnVisibility={{ kind: true, schedule: true, sync: true, health: true, items: true, faqs: true }}
        initialSorting={[{ id: 'health', desc: true }]}
        filters={[
          { column: 'kind', title: 'Kind', options: kindOptions },
          { column: 'health', title: 'Health', options: HEALTH_OPTIONS },
        ]}
        toolbarExtra={canBuild && add.menu}
        emptyState={
          <EmptyState
            icon={Plug}
            title="Nothing keeps this knowledge base up to date yet"
            description={canBuild ? empty.description : 'No website or app feeds it.'}
            action={canBuild ? { label: empty.action.label, onClick: () => add.show(empty.action.opens) } : undefined}
            secondaryAction={canBuild ? { label: 'Attach existing source', onClick: () => add.show('attach') } : undefined}
          />
        }
      />

      {uploads > 0 && (
        <p className="text-xs text-muted-foreground" data-testid="kb-sources-uploads">
          Uploaded files and typed pages do not sync, so they are not listed here.{' '}
          <Link href={`/data/knowledge/${kb.id}?tab=documents&feed=uploaded`} className="underline underline-offset-2">
            Show them in Documents
          </Link>
        </p>
      )}

      {add.dialogs}

      <DetachSourceDialog kb={kb} source={detaching} onClose={() => setDetaching(null)} />
    </div>
  );
}
