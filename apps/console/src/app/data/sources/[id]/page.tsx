'use client';

import * as React from 'react';
import Link from 'next/link';
import { useParams, useRouter } from 'next/navigation';
import { ChevronDown, CircleDashed, Layers, Pause, PenLine, Play, RefreshCw, ShieldAlert, ShieldCheck, Trash2, Upload } from 'lucide-react';
import { toast } from 'sonner';

import { AddPageDialog } from '@/components/knowledge/add-page-dialog';
import { lookUpTitle, pageName } from '@/components/knowledge/page-title';
import { toastAdded, toastSync } from '@/components/knowledge/sync-toast';
import { SensitivityBadge, SourceKindIcon, SourceStatusBadge } from '@/components/knowledge/knowledge-meta';
import { SourceHostsWaiting } from '@/components/knowledge/source-hosts-waiting';
import { ConnectionChip } from '@/components/integrations/integration-meta';
import { PageLayout } from '@/components/page-layout';
import { PageTabPanel, PageTabs } from '@/components/shared/page-tabs';
import { SourceOverview } from '@/components/sources/source-overview';
import { AddDocumentsDialog } from '@/components/shared/add-documents-dialog';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { DialogShell } from '@/components/shared/dialog-shell';
import { LoadingButton } from '@/components/shared/loading-button';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { BuilderFieldset } from '@/components/shared/builder-only';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { TabsList, TabsTrigger } from '@/components/ui/tabs';
import { STRATEGY_LABEL } from '@/components/sources/ingest-meta';
import { useKnowledgeApiUrl } from '@/hooks/knowledge-address';
import { useAddSourceFiles, useDeleteSource, useFindItemsTitled, usePauseSource, usePutSourceItem, useSource, useSyncAsked, useSyncSource } from '@/hooks/knowledge-queries';
import { useTabParam } from '@/hooks/use-tab-param';
import { copiesOf } from '@/lib/added-files';
import { count, plural } from '@/lib/format';
import type { SyncOptions } from '@/lib/types/knowledge';
import type { IngestStrategy } from '@/lib/types/knowledge-ingest';

import { SourceHistoryTab } from '../_parts/source-history-tab';
import { SourceItemsTab } from '../_parts/source-items-tab';
import { SourceSettingsTab } from '../_parts/source-settings-tab';
import { appPageHref } from '@/lib/app-links';

/** Lower-cases a label for use inside a sentence, leaving acronyms such as FAQ alone. */
const midSentence = (l: string) => (/^[A-Z]{2}/.test(l) ? l : l.charAt(0).toLowerCase() + l.slice(1));
/** Where a source belongs: the tab that lists it in the one knowledge base that reads it, else the list of knowledge bases. */
const sourceHome = (s?: { feed: 'uploaded' | 'synced'; readers: { id: string }[] }) => (s?.readers.length === 1 ? `/data/knowledge/${s.readers[0]!.id}?tab=${s.feed === 'synced' ? 'sources' : 'documents'}` : '/data/knowledge');

const TABS = ['overview', 'items', 'history', 'settings'] as const;
type Tab = (typeof TABS)[number];
const LABEL: Record<Tab, string> = { overview: 'Overview', items: 'Items', history: 'Sync history', settings: 'Settings' };

export default function SourcePage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [tab, setTab] = useTabParam(TABS, 'overview');
  const query = useSource(id);
  const sync = useSyncSource();
  const asked = useSyncAsked(id);
  const pause = usePauseSource();
  const remove = useDeleteSource();
  const [fullOpen, setFullOpen] = React.useState(false);
  const [deleteOpen, setDeleteOpen] = React.useState(false);
  const [adding, setAdding] = React.useState<'files' | 'page' | null>(null);
  const addFiles = useAddSourceFiles();
  const putItem = usePutSourceItem();
  const findTitle = useFindItemsTitled(id);
  const replacing = React.useRef<{ path?: string | null } | null>(null);
  const apiBase = useKnowledgeApiUrl();

  if (query.isPending)
    return (
      <PageLayout title="Source" backHref={sourceHome()}>
        <PageSkeleton statCards={5} tableRows={5} showToolbar={false} />
      </PageLayout>
    );
  // A background read that fails leaves the page up: the Settings tab may hold changes not saved yet.
  if (query.isLoadingError)
    return (
      <PageLayout title="Source" backHref={sourceHome()}>
        <QueryError what="this source" onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error} back={{ label: 'Back to sources', href: '/sources' }} />
      </PageLayout>
    );

  const s = query.data;
  const running = !!s.running || asked;
  const fail = (what: string) => (e: Error) => toast.error(`Couldn’t ${what}`, { description: e.message });
  const startSync = (opts: SyncOptions | undefined, doing: string) => toastSync(sync.mutateAsync({ id: s.id, opts }), doing, 'Couldn’t sync');
  const togglePause = () =>
    pause.mutate({ id: s.id, paused: s.status !== 'paused' }, { onSuccess: (x) => toast.success(x.status === 'paused' ? 'Schedule paused' : 'Schedule resumed', { description: s.name }), onError: fail('change the schedule') });
  const tabHref = (t: string, q?: string) => `/data/sources/${s.id}?tab=${t}${q ? `&${q}` : ''}`;
  // A source waiting for its site's host to be approved fetches nothing until it is, so its sync waits too.
  const syncBlocked = running || s.status === 'revoked' || s.status === 'draft' || s.waitingHosts.length > 0;
  // The AI steps kb-service reports waiting for the knowledge owner's approval.
  const waits = s.aiStepsWaiting.map((x) => midSentence(STRATEGY_LABEL[x as IngestStrategy] ?? x));

  return (
    <PageTabs value={tab} onValueChange={(t) => setTab(t as Tab)}>
      <PageLayout
        icon={<SourceKindIcon kind={s.kind} className="size-5 text-muted-foreground" />}
        title={s.name}
        badge={<SourceStatusBadge status={s.status} />}
        description={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span>{s.kindLabel}</span>
            {s.connection && <ConnectionChip connection={s.connection} />}
            <SensitivityBadge level={s.sensitivity} />
            <span>Collection {s.collection}</span>
            <span>Owner {s.owner}</span>
            {s.reindexNeeded && !s.rebuild && <span className="text-warning-text">Re-index needed</span>}
          </span>
        }
        backHref={sourceHome(s)}
        actions={
          s.canEdit === false ? undefined : (
          <div className="flex items-center gap-2">
            {s.type === 'file' && (
              <Button variant="outline" onClick={() => setAdding('files')} data-testid="source-add-files">
                <Upload className="size-4" /> Add files
              </Button>
            )}
            {s.type === 'text' && (
              <Button variant="outline" onClick={() => setAdding('page')} data-testid="source-add-page">
                <PenLine className="size-4" /> Add page
              </Button>
            )}
            {/* A pushed source fetches nothing, so it offers no sync or schedule; Delete is in its Settings. */}
            {s.type !== 'push' && (
            <div className="flex items-center">
            <LoadingButton className="rounded-r-none" isLoading={sync.isPending} disabled={syncBlocked} onClick={() => startSync(undefined, `Syncing ${s.name}…`)}>
              <RefreshCw className="size-4" /> {running ? 'Syncing…' : 'Sync now'}
            </LoadingButton>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button className="rounded-l-none border-l border-primary-foreground/20 px-2" aria-label="More sync actions">
                  <ChevronDown className="size-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem disabled={syncBlocked} onClick={() => setFullOpen(true)}>
                  <RefreshCw className="size-4" /> Full resync
                </DropdownMenuItem>
                <DropdownMenuItem disabled={s.status === 'draft' || s.status === 'revoked'} onClick={togglePause}>
                  {s.status === 'paused' ? <Play className="size-4" /> : <Pause className="size-4" />} {s.status === 'paused' ? 'Resume schedule' : 'Pause schedule'}
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem className="text-destructive-text" disabled={s.canDelete === false} onClick={() => setDeleteOpen(true)}>
                  <Trash2 className="size-4" /> Delete
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
            </div>
            )}
          </div>
          )
        }
        tabs={
          <>
            <TabsList>
              {TABS.map((t) => (
                <TabsTrigger key={t} value={t}>
                  {LABEL[t]}
                  {t === 'items' && <span className="ml-1 text-muted-foreground tabular-nums">{count(s.itemCount)}</span>}
                </TabsTrigger>
              ))}
            </TabsList>
          </>
        }
      >
        <PageTabPanel value={tab}>
          <div className="flex flex-col gap-4">
            {s.status === 'revoked' && (
              <Alert variant="destructive">
                <ShieldAlert className="size-4" />
                <AlertTitle>The {s.connection?.name ?? s.kindLabel} connection was revoked</AlertTitle>
                <AlertDescription className="flex flex-col items-start gap-2">
                  <p>Syncs stop until it is reconnected in Integrations. Indexed items stay searchable but will not update.</p>
                  {s.connection && (
                    <Button size="sm" variant="outline" className="border-destructive/40 text-foreground" asChild>
                      <Link href={appPageHref(s.connection.id)}>Open {s.connection.name}</Link>
                    </Button>
                  )}
                </AlertDescription>
              </Alert>
            )}
            {s.status === 'paused' && (
              <Alert>
                <Pause className="size-4" />
                <AlertTitle>Schedule paused</AlertTitle>
                <AlertDescription className="flex flex-col items-start gap-2">
                  <p>Scheduled syncs are skipped.{s.canEdit === false ? '' : ' Sync now still runs a one-off sync.'}</p>
                  {s.canEdit !== false && (
                    <Button size="sm" variant="outline" onClick={togglePause}>
                      <Play className="size-4" /> Resume schedule
                    </Button>
                  )}
                </AlertDescription>
              </Alert>
            )}
            {s.status === 'draft' && (
              <Alert>
                <CircleDashed className="size-4" />
                <AlertTitle>Draft: finish setting it up</AlertTitle>
                <AlertDescription className="flex flex-col items-start gap-2">
                  <p>This source was saved before setup was complete and does not sync. Check its settings, then sync it once to activate it.</p>
                  <div className="flex gap-2">
                    <Button size="sm" variant="outline" asChild>
                      <Link href={tabHref('settings')}>Open settings</Link>
                    </Button>
                    {s.canEdit !== false && (
                      <LoadingButton size="sm" isLoading={sync.isPending} onClick={() => startSync(undefined, `Activated ${s.name}; running the first sync…`)}>
                        Activate and sync
                      </LoadingButton>
                    )}
                  </div>
                </AlertDescription>
              </Alert>
            )}

            {s.reindexNeeded && !s.rebuild && (
              <Alert data-testid="reindex-banner">
                <Layers className="size-4" />
                <AlertTitle>Some items wait for a rebuild</AlertTitle>
                <AlertDescription>
                  <p>They were built under earlier settings. The next sync rebuilds them from their stored readings; search uses the current chunks until then.</p>
                </AlertDescription>
              </Alert>
            )}
            <SourceHostsWaiting source={s} />
            {waits.length > 0 && tab !== 'settings' && (
              <Alert data-testid="ai-steps-waiting">
                <ShieldCheck className="size-4" />
                <AlertTitle>AI steps waiting for approval</AlertTitle>
                <AlertDescription className="flex flex-col items-start gap-2">
                  <p>
                    This source’s AI steps ({waits.join(' and ')}) call {s.ingest.model} at each sync. Syncs run without them until the knowledge owner approves.
                  </p>
                  <Button size="sm" variant="outline" asChild>
                    <Link href={tabHref('settings')}>Review in Settings</Link>
                  </Button>
                </AlertDescription>
              </Alert>
            )}

            {tab === 'overview' && (
              <SourceOverview
                source={s}
                busy={sync.isPending}
                onSync={() => startSync(undefined, `Syncing ${s.name}…`)}
                onRetryFailed={() => startSync({ retry: true }, `Retrying ${plural(s.itemsFailed, 'failed item')}…`)}
                tabHref={tabHref}
                apiBase={apiBase}
              />
            )}
            {tab === 'items' && <SourceItemsTab source={s} onSync={() => startSync(undefined, `Syncing ${s.name}…`)} />}
            {tab === 'history' && <SourceHistoryTab source={s} onSync={() => startSync(undefined, `Syncing ${s.name}…`)} />}
            {tab === 'settings' && (
              // The source's own flags (its detail asks the write routes' check): the settings stay readable, not editable.
              <BuilderFieldset area="knowledge" canEdit={s.canEdit}>
                <SourceSettingsTab source={s} onDelete={() => setDeleteOpen(true)} />
              </BuilderFieldset>
            )}
          </div>

          <DialogShell
            open={fullOpen}
            onOpenChange={setFullOpen}
            size="sm"
            title="Run a full resync?"
            description={`A full resync ignores the saved cursor and lists every item again, about ${plural(s.itemsIndexed + s.itemsFailed + s.itemsPending, 'item')}. Items no longer at the source are removed from the index.`}
            footer={
              <div className="flex w-full justify-end gap-2">
                <Button variant="outline" onClick={() => setFullOpen(false)}>
                  Cancel
                </Button>
                <LoadingButton
                  isLoading={sync.isPending}
                  onClick={() => {
                    setFullOpen(false);
                    toastSync(sync.mutateAsync({ id: s.id, opts: { full: true } }), `Full resync of ${s.name}…`, 'Couldn’t start the resync');
                  }}
                >
                  Full resync
                </LoadingButton>
              </div>
            }
          >
            <p className="text-sm text-muted-foreground">It takes longer than an incremental sync. Agents keep answering from the current index while it runs.</p>
          </DialogShell>

          <AddDocumentsDialog
            open={adding === 'files'}
            onOpenChange={(o) => !o && setAdding(null)}
            title="Add files"
            description={`Each file is stored in Files and added to ${s.name}; a sync then reads it.`}
            purpose="knowledge_source"
            noun="file"
            folder
            uploadTitle="Drop files or a folder here, or choose files"
            askDiscard
            isPending={addFiles.isPending || sync.isPending}
            onSubmit={async (fileIds, names, folders, replace) => {
              const taken = await addFiles.mutateAsync({ id: s.id, fileIds, names: folders, replace });
              const has = new Set(taken.map((f) => f.fileId));
              // The files are in the source from here on: a sync that cannot start must not read as a failed add.
              const run = await sync.mutateAsync({ id: s.id }).catch(() => null);
              const copies = copiesOf(taken, names);
              toastAdded({ what: 'files', into: s.name, added: taken.length - copies.length, copies, notAdded: fileIds.filter((id) => !has.has(id)).map((id) => names[id] ?? 'a file picked from Files'), run });
              setAdding(null);
            }}
          />
          <AddPageDialog
            open={adding === 'page'}
            onOpenChange={(o) => !o && setAdding(null)}
            title="Add page"
            saving={putItem.isPending}
            // Every item of a typed text source is a page, so a title found here is the page a save would replace.
            // Every item of a typed text source is a page. The page found is kept, so Replace writes under that
            // page's own name and never makes a second one beside it.
            findTitle={(title) =>
              lookUpTitle((search) => findTitle.mutateAsync(search).then((found) => ({ data: found.data.map((i) => ({ title: i.title, path: i.path, docType: 'typed' })) })), title).then((found) => {
                replacing.current = found.page;
                return found.clash;
              })
            }
            onSubmit={(input, replaces) =>
              putItem
                .mutateAsync({ id: s.id, input: { name: (replaces && replacing.current?.path) || pageName(input.title), title: input.title, text: input.text } })
                .then((w) => toastAdded({ what: 'page', title: input.title, outcome: w.outcome, status: w.item?.status }))
            }
          />

          <DeleteDialog
            open={deleteOpen}
            onOpenChange={setDeleteOpen}
            entityType="source"
            entityName={s.name}
            requireNameConfirmation={s.readers.length > 0}
            description={`Its sync history and ${plural(s.itemCount, 'item')} are removed.${s.readers.length ? ` Chunks leave ${s.readers.map((k) => k.name).join(', ')}.` : ''}`}
            isLoading={remove.isPending}
            onConfirm={async () => {
              try {
                await remove.mutateAsync(s.id);
                toast.success(`Deleted ${s.name}`);
                router.push(sourceHome(s));
              } catch (e) {
                toast.error(`Couldn’t delete ${s.name}`, { description: (e as Error).message });
              }
            }}
          />
        </PageTabPanel>
      </PageLayout>
    </PageTabs>
  );
}
