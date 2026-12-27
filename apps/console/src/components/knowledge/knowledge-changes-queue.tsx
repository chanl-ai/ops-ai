'use client';

import * as React from 'react';
import { BookOpenCheck, CheckCircle2, CircleHelp, Inbox, ListChecks, UserCheck, Wrench, XCircle } from 'lucide-react';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { toast } from 'sonner';

import { DataTableWithViews } from '@/components/data-table-with-views';
import { ORIGIN_OPTIONS, OriginChip, statusWord, TrustChip } from '@/components/knowledge/changes/change-chips';
import { type ChangeRow, changeColumns } from '@/components/knowledge/changes/change-columns';
import { decidable } from '@/components/knowledge/changes/change-decisions';
import { ChangeDetailBody } from '@/components/knowledge/changes/change-detail';
import { FaqDraftEditor, needsSave } from '@/components/knowledge/changes/faq-draft-editor';
import { QuestionsToFix } from '@/components/knowledge/questions-to-fix';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { ListEmpty, QueryError } from '@/components/shared/query-states';
import { countLabel, SavedViewTabs } from '@/components/shared/saved-view-tabs';
import { serverPagination } from '@/components/shared/server-pagination';
import { Badge } from '@/components/ui/badge';
import { useDecideChanges, useEditChange, useKnowledgeChange, useKnowledgeChanges } from '@/hooks/knowledge-change-queries';
import { useOpenQuestions } from '@/hooks/knowledge-question-queries';
import { useListParams } from '@/hooks/use-list-params';
import { ApiError } from '@/lib/api/contract';
import { plural } from '@/lib/format';
import type { KnowledgeBaseDetail } from '@/lib/types/knowledge';
import type { ChangeFilters, ChangeView, KnowledgeChange } from '@/lib/types/knowledge-changes';

/**
 * Knowledge changes: the FAQ drafts and changed documents waiting for review beside the versions syncs applied.
 * Rendered across all knowledge bases under Reviews, and for one base on its Changes tab (`kbId`). Each is approved or
 * rejected here (a draft can also be edited), one at a time from its sheet or many at once from the selection. The open
 * change lives in `?change=`.
 */
export function KnowledgeChangesQueue({ kb }: { kb?: KnowledgeBaseDetail }) {
  const kbId = kb?.id;
  const [view, setView] = React.useState<ChangeView>('open');
  // A base's tab also lists what it could not answer: two views of its own beside the changes.
  const [fix, setFix] = React.useState<'questions' | 'solved' | null>(null);
  // What a team's people asked is read only by those who may work the list.
  const works = !!kb?.canEdit;
  const openQuestions = useOpenQuestions(works ? kbId : undefined);
  const list = useListParams<ChangeFilters>('summary');
  const query = useKnowledgeChanges({ ...list.params, view, kbId });
  const decide = useDecideChanges();
  const edit = useEditChange();
  const [busy, setBusy] = React.useState<'save' | 'approve' | 'reject' | null>(null);
  const [reasonError, setReasonError] = React.useState<string>();
  const [clearSelection, setClearSelection] = React.useState(0);

  const searchParams = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const activeId = searchParams.get('change');
  const setActiveId = React.useCallback(
    (id: string | null) => {
      const next = new URLSearchParams(searchParams.toString());
      if (id) next.set('change', id);
      else next.delete('change');
      const q = next.toString();
      router.replace(q ? `${pathname}?${q}` : pathname, { scroll: false });
    },
    [router, pathname, searchParams],
  );

  const run = React.useCallback(
    async (changes: KnowledgeChange[], decision: 'approve' | 'reject', reason?: string) => {
      setReasonError(undefined);
      const ids = changes.map((c) => c.id);
      const drafts = changes.every((c) => c.origin === 'generated_faq');
      const noun = drafts ? 'FAQ draft' : 'change';
      const did = decision === 'approve' ? 'Approved' : 'Rejected';
      try {
        await decide.mutateAsync({ ids, decision, reason });
        toast.success(`${did} ${plural(ids.length, noun)}`, { description: decision === 'approve' && drafts ? 'Approved pairs are searchable now and cite their chunk.' : undefined });
        setClearSelection((n) => n + 1);
        return true;
      } catch (e) {
        // Each change is decided by itself: the refusal names the ones decided and why each other one was not.
        const left = e instanceof ApiError && e.code === 'some_not_decided' ? (e.details as { decided: string[]; refused: { message: string }[] }) : null;
        if (left || (e instanceof ApiError && e.code === 'document_changed')) {
          toast.warning(left ? `${did} ${left.decided.length} of ${plural(ids.length, noun)}` : 'Change not applied', { description: left ? [...new Set(left.refused.map((r) => r.message))].join(' ') : (e as Error).message });
          setClearSelection((n) => n + 1);
          return true;
        }
        if (e instanceof ApiError && e.status === 400) setReasonError(e.message);
        toast.error(`Couldn’t ${decision} ${plural(ids.length, noun)}`, { description: (e as Error).message });
        return false;
      }
    },
    [decide],
  );

  const rows = query.data?.data ?? [];
  const activeIndex = rows.findIndex((r) => r.id === activeId);
  const offPage = useKnowledgeChange(activeId && activeIndex < 0 ? activeId : null);
  const active = activeIndex >= 0 ? rows[activeIndex] : (offPage.data ?? null);
  const tableRows: ChangeRow[] = React.useMemo(() => rows.map((r) => ({ ...r, onRowClick: (x: KnowledgeChange) => setActiveId(x.id), rowTestId: `change-row-${r.id}` })), [rows, setActiveId]);
  const columns = React.useMemo(() => changeColumns({ onEdit: (c) => setActiveId(c.id), onApprove: (c) => void run([c], 'approve'), onReject: (c) => void run([c], 'reject') }), [setActiveId, run]);

  const act = async (what: 'save' | 'approve' | 'reject', pair: { question: string; answer: string }, reason?: string) => {
    if (!active) return;
    setBusy(what);
    try {
      if (what !== 'reject' && needsSave(active, pair)) await edit.mutateAsync({ id: active.id, ...pair });
      if (what === 'save') toast.success('Draft saved', { description: 'It still waits for review.' });
      else if (await run([active], what, reason)) setActiveId(null);
    } catch (e) {
      toast.error('Couldn’t save the draft', { description: (e as Error).message });
    } finally {
      setBusy(null);
    }
  };

  const decideHeld = async (decision: 'approve' | 'reject', reason?: string) => {
    if (!active) return;
    setBusy(decision);
    try {
      if (await run([active], decision, reason)) setActiveId(null);
    } finally {
      setBusy(null);
    }
  };

  const counts = query.data?.viewCounts;
  const facets = query.data?.facets ?? {};
  const withCounts = (column: string, options: { label: string; value: string }[]) => options.map((o) => ({ ...o, count: facets[column]?.[o.value] ?? 0 }));

  if (query.isPending) return <PageSkeleton statCards={0} tableRows={6} />;
  if (query.isError && !query.data) return <QueryError what="knowledge changes" onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error} />;

  return (
    <div className="flex flex-col gap-4">
      <SavedViewTabs
        ariaLabel="Change views"
        presets={[
          { id: 'open', label: countLabel('Open', counts?.open), icon: Inbox },
          { id: 'mine', label: countLabel('Mine', counts?.mine), icon: UserCheck },
          { id: 'resolved', label: countLabel('Decided', counts?.resolved), icon: CheckCircle2 },
          { id: 'all', label: 'All', icon: ListChecks },
          ...(works
            ? [
                { id: 'questions', label: countLabel('Questions to fix', openQuestions), icon: CircleHelp },
                { id: 'solved', label: 'Solved', icon: Wrench },
              ]
            : []),
        ]}
        savedViews={[]}
        activePresetId={fix ?? view}
        activeSavedViewId={null}
        onSelectPreset={(id) => {
          if (id === 'questions' || id === 'solved') return setFix(id);
          setFix(null);
          setView(id as ChangeView);
          list.reset();
        }}
        onSelectSavedView={() => undefined}
        onSaveView={() => undefined}
        onDeleteView={() => undefined}
        canSave={false}
      />

      {kb && fix ? (
        <QuestionsToFix key={fix} kb={kb} solved={fix === 'solved'} />
      ) : (
      <DataTableWithViews
        columns={columns}
        data={tableRows}
        getRowId={(r) => r.id}
        searchColumn="summary"
        searchPlaceholder="Search questions and documents…"
        hideViewSwitcher
        rowNoun="change"
        filters={[{ column: 'origin', title: 'From', options: withCounts('origin', ORIGIN_OPTIONS) }]}
        bulkActions={[
          { label: 'Reject', icon: XCircle, variant: 'outline', onClick: (picked) => void run(picked.filter(decidable), 'reject') },
          { label: 'Approve', icon: CheckCircle2, onClick: (picked) => void run(picked.filter(decidable), 'approve') },
        ]}
        selectionResetKey={clearSelection}
        onColumnFiltersChange={list.onColumnFiltersChange}
        serverPagination={serverPagination(list, query)}
        emptyState={
          <ListEmpty
            icon={BookOpenCheck}
            noun={view === 'resolved' ? 'decided changes' : view === 'open' || view === 'mine' ? 'changes waiting' : 'changes'}
            filtered={list.isFiltered}
            description={
              view === 'mine'
                ? 'FAQ drafts and changed documents of sources whose knowledge you own appear here.'
                : 'After a sync, FAQ drafts wait here, and so do changed documents of a knowledge base that reviews changes.'
            }
          />
        }
      />
      )}

      <DetailSheet
        open={!!active}
        onOpenChange={(o) => !o && setActiveId(null)}
        title={active?.faq ? 'FAQ draft' : active?.summary}
        description={active ? `${active.documentTitle} · ${active.sourceName} · ${active.toVersion}` : undefined}
        tags={
          active && (
            <>
              <OriginChip origin={active.origin} />
              {active.trust === 'draft' && active.status !== 'pending' ? <Badge variant="outline">{statusWord(active.status)}</Badge> : <TrustChip state={active.trust} />}
            </>
          )
        }
        navigation={
          active && activeIndex >= 0
            ? {
                currentIndex: activeIndex + (list.pagination.page - 1) * list.pagination.pageSize,
                totalCount: Math.max(query.data?.pagination.total ?? rows.length, 1),
                onPrev: activeIndex > 0 ? () => setActiveId(rows[activeIndex - 1].id) : undefined,
                onNext: activeIndex < rows.length - 1 ? () => setActiveId(rows[activeIndex + 1].id) : undefined,
              }
            : undefined
        }
        widthClass="sm:max-w-2xl"
        testId="change-sheet"
        scrollKey={active?.id}
      >
        {active && (active.faq ? <FaqDraftEditor change={active} busy={busy} onAct={act} reasonError={reasonError} /> : <ChangeDetailBody change={active} busy={busy} onDecide={(d, reason) => void decideHeld(d, reason)} reasonError={reasonError} />)}
      </DetailSheet>
    </div>
  );
}
