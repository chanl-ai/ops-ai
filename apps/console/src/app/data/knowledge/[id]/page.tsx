'use client';

import * as React from 'react';
import { useParams, useRouter } from 'next/navigation';
import { ChevronDown, FlaskConical, RefreshCw, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { documentCore } from '@/components/knowledge/document-core';
import { ApiError } from '@/lib/api/contract';

import { KbDot, KbHealthBadge } from '@/components/knowledge/knowledge-meta';
import { KbOverview } from '@/components/knowledge/kb-overview';
import { retireBase } from '@/components/knowledge/retire-base';
import { PageLayout } from '@/components/page-layout';
import { PageTabPanel, PageTabs } from '@/components/shared/page-tabs';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { Button } from '@/components/ui/button';
import { BuilderFieldset } from '@/components/shared/builder-only';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { TabsList, TabsTrigger } from '@/components/ui/tabs';
import { useDeleteKb, useKnowledgeBase, useRefreshKb, useRetryKbFailed } from '@/hooks/knowledge-queries';
import { useKnowledgeChanges } from '@/hooks/knowledge-change-queries';
import { useCanBuild } from '@/hooks/me-queries';
import { useTabParam } from '@/hooks/use-tab-param';
import { baseHeader } from '@/lib/fact-line';
import { count, relativeTime } from '@/lib/format';

import { KbDocumentsTab } from '../_parts/kb-documents-tab';
import { KbSettingsTab } from '../_parts/kb-settings-tab';
import { KbSourcesTab } from '../_parts/kb-sources-tab';
import { KnowledgeChangesQueue } from '@/components/knowledge/knowledge-changes-queue';
import { reopenKey, TestSheet } from '@/components/knowledge/test-sheet';

// Documents first, Overview last. `?tab=playground` (older links) opens the Test sheet over Documents.
const TABS = ['documents', 'sources', 'changes', 'settings', 'overview', 'playground'] as const;
type Tab = (typeof TABS)[number];
const SHOWN = TABS.filter((t) => t !== 'playground');
const LABEL: Record<Tab, string> = { overview: 'Overview', sources: 'Sources', documents: 'Documents', changes: 'Changes', settings: 'Settings', playground: 'Documents' };

export default function KnowledgeBasePage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const [tab, setTab] = useTabParam(TABS, 'documents');
  const changes = useKnowledgeChanges({ page: 1, pageSize: 1, view: 'open', kbId: id });
  const query = useKnowledgeBase(id);
  const refresh = useRefreshKb();
  const retry = useRetryKbFailed();
  const remove = useDeleteKb();
  const [deleteOpen, setDeleteOpen] = React.useState(false);
  const teamCanBuild = useCanBuild();
  // The Test sheet reopens when the person comes Back from a page it cited: after following a citation (flag "link") or
  // on a browser Back. A visit by address starts with the sheet closed, whatever an earlier visit left behind.
  const testKey = reopenKey(id);
  const [testing, setTestingNow] = React.useState(false);
  const setTesting = React.useCallback(
    (open: boolean) => {
      setTestingNow(open);
      try {
        if (open) sessionStorage.setItem(testKey, 'open');
        else sessionStorage.removeItem(testKey);
      } catch {}
    },
    [testKey],
  );
  React.useEffect(() => {
    try {
      const flag = sessionStorage.getItem(testKey);
      const back = (performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming | undefined)?.type === 'back_forward';
      if (flag && (flag === 'link' || back)) {
        setTestingNow(true);
        sessionStorage.setItem(testKey, 'open');
      } else sessionStorage.removeItem(testKey);
    } catch {}
  }, [testKey]);
  React.useEffect(() => {
    if (tab !== 'playground') return;
    setTesting(true);
    setTab('documents');
  }, [tab, setTab]);

  if (query.isPending)
    return (
      <PageLayout title="Knowledge base" backHref="/data/knowledge">
        <PageSkeleton statCards={5} tableRows={4} showToolbar={false} />
      </PageLayout>
    );
  if (query.isError && query.error instanceof ApiError && (query.error.status === 403 || query.error.status === 404))
    return (
      <PageLayout title="Knowledge base" backHref="/data/knowledge">
        <p className="rounded-lg border p-6 text-sm" data-testid="knowledge-base-refused" role="alert">
          {documentCore.refusal(query.error.status, 'knowledge base')}
        </p>
      </PageLayout>
    );
  if (query.isError)
    return (
      <PageLayout title="Knowledge base" backHref="/data/knowledge">
        <QueryError what="this knowledge base" onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error} back={{ label: 'Back to knowledge bases', href: '/data/knowledge' }} />
      </PageLayout>
    );

  const kb = query.data;
  const header = baseHeader({ description: kb.description, collections: kb.collections, synced: kb.lastSyncAt ? relativeTime(kb.lastSyncAt) : 'never' });
  // The knowledge base's own flags (its detail asks the write routes' check); the team's permission until they load.
  const canBuild = kb.canEdit ?? teamCanBuild;
  const canDelete = kb.canDelete ?? teamCanBuild;
  const fail = (what: string) => (e: Error) => toast.error(`Couldn’t ${what}`, { description: e.message });
  const doRefresh = () => refresh.mutate(kb.id, { onSuccess: () => toast.success(kb.health === 'never' ? 'Index build started' : 'Index refresh started'), onError: fail('refresh the index') });
  const tabHref = (t: string, q?: string) => `/data/knowledge/${kb.id}?tab=${t}${q ? `&${q}` : ''}`;

  return (
    <PageTabs value={tab} onValueChange={(t) => setTab(t as Tab)}>
      <PageLayout
        icon={<KbDot color={kb.color} className="size-3.5" />}
        title={kb.name}
        badge={<KbHealthBadge health={kb.health} />}
        description={
          <span>
            {header.lead}
            <span className="text-xs">{header.facts}</span>
          </span>
        }
        backHref="/data/knowledge"
        actions={
          <div className="flex items-center">
            <Button className={canBuild ? 'rounded-r-none' : undefined} onClick={() => setTesting(true)} data-testid="kb-test">
              <FlaskConical className="size-4" /> Test
            </Button>
            {canBuild && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button className="rounded-l-none border-l border-primary-foreground/20 px-2" aria-label="More actions">
                  <ChevronDown className="size-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem disabled={!!kb.indexing} onClick={doRefresh}>
                  <RefreshCw className="size-4" /> Refresh index
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem className="text-destructive-text" disabled={!canDelete} onClick={() => setDeleteOpen(true)}>
                  <Trash2 className="size-4" /> Delete
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
            )}
          </div>
        }
        tabs={
          <>
            <TabsList>
              {SHOWN.map((t) => (
                <TabsTrigger key={t} value={t}>
                  {LABEL[t]}
                  {t === 'documents' && <span className="ml-1 text-muted-foreground tabular-nums">{kb.stats.documents}</span>}
                  {t === 'sources' && <span className="ml-1 text-muted-foreground tabular-nums">{kb.sources.length}</span>}
                  {t === 'changes' && !!changes.data?.viewCounts.open && (
                    <span className="ml-1 rounded-full bg-primary px-1.5 text-[10px] text-primary-foreground tabular-nums">
                      {changes.data.viewCounts.open}
                      <span className="sr-only"> open</span>
                    </span>
                  )}
                </TabsTrigger>
              ))}
            </TabsList>
          </>
        }
      >
        <PageTabPanel value={tab}>
          {/* Searching (documents, the Test sheet) is reading; refreshing, retrying and changing sources are a builder's. */}
          <BuilderFieldset canEdit={kb.canEdit}>
          {tab === 'overview' && (
            <KbOverview
              kb={kb}
              busy={refresh.isPending || retry.isPending}
              onRefresh={doRefresh}
              onRetryFailed={() => retry.mutate(kb.id, { onSuccess: () => toast.success('Retrying failed documents'), onError: fail('retry') })}
              tabHref={tabHref}
            />
          )}
          {tab === 'sources' && <KbSourcesTab kb={kb} canBuild={canBuild} />}
          {tab === 'settings' && <KbSettingsTab kb={kb} />}
          </BuilderFieldset>
          {(tab === 'documents' || tab === 'playground') && <KbDocumentsTab kb={kb} canBuild={canBuild} />}
          <TestSheet kb={kb} open={testing} onOpenChange={setTesting} />
          {tab === 'changes' && <KnowledgeChangesQueue kbId={kb.id} />}

          <DeleteDialog
            open={deleteOpen}
            onOpenChange={setDeleteOpen}
            entityType="knowledge base"
            entityName={kb.name}
            requireNameConfirmation={retireBase(kb).requireName}
            description={retireBase(kb).description}
            isLoading={remove.isPending}
            onConfirm={async () => {
              try {
                await remove.mutateAsync(kb.id);
                toast.success(`Deleted ${kb.name}`);
                router.push('/data/knowledge');
              } catch (e) {
                toast.error(`Couldn’t delete ${kb.name}`, { description: (e as Error).message });
              }
            }}
          />
        </PageTabPanel>
      </PageLayout>
    </PageTabs>
  );
}
