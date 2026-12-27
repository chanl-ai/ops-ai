'use client';

import * as React from 'react';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { Layers } from 'lucide-react';
import { toast } from 'sonner';

import { DataTableWithViews } from '@/components/data-table-with-views';
import { JOB_COLUMN_VISIBILITY, JOB_COLUMNS, type JobRow } from '@/components/jobs/job-columns';
import { JobFilters } from '@/components/jobs/job-filters';
import { JobSheet } from '@/components/jobs/job-sheet';
import { PageLayout } from '@/components/page-layout';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { ListEmpty, NoAccess, QueryError } from '@/components/shared/query-states';
import { serverPagination } from '@/components/shared/server-pagination';
import { Note } from '@/components/shared/setting/note';
import { useJob, useJobActions, useJobs } from '@/hooks/jobs-queries';
import { useCan, useNavAllows } from '@/hooks/me-queries';
import { useListParams } from '@/hooks/use-list-params';
import { JOB_KIND_LABEL, JOB_STATE_LABEL, type JobKind, jobServiceLabel, type JobSince, type JobState, KNOWLEDGE_SERVICE, unreachableLine } from '@/lib/jobs';
import { JOBS_NEEDS } from '@/lib/nav';

/**
 * Jobs: what is waiting, running or failed in the background, from one list platform-service joins from the services
 * that run the work. `?job=<id>` opens one job beside the list.
 */
export default function JobsPage() {
  const router = useRouter();
  const pathname = usePathname();
  const openId = useSearchParams().get('job');
  const allows = useNavAllows();
  const held = JOBS_NEEDS.map((need) => allows(need));
  const may = held.includes(true) ? true : held.includes(undefined) ? undefined : false;
  const mayEveryTeam = useCan('activity', 'view', true) === true;

  const list = useListParams<{ state?: string[]; kind?: string[] }>('name');
  const [allChosen, setAllChosen] = React.useState(false);
  const [since, setSince] = React.useState<JobSince>('30d');
  const [resetKey, setResetKey] = React.useState(0);
  const everyTeam = mayEveryTeam && allChosen;
  const query = useJobs({ page: list.params.page, pageSize: list.params.pageSize, search: list.params.search, state: list.params.filters?.state, kind: list.params.filters?.kind, everyTeam, since }, may === true);

  const addressOf = React.useCallback((id: string) => `${pathname}?job=${encodeURIComponent(id)}`, [pathname]);
  const open = React.useCallback((id: string) => router.replace(addressOf(id), { scroll: false }), [router, addressOf]);
  const rows: JobRow[] = React.useMemo(
    () => (query.data?.data ?? []).map((job) => ({ ...job, href: addressOf(job.id), onRowClick: () => open(job.id), rowTestId: `job-row-${job.id}` })),
    [query.data, addressOf, open],
  );

  const one = useJob(may === true ? openId : null);
  const listedAt = rows.findIndex((row) => row.id === openId);
  // The row shows while the job is read, and stays when it is another team's, which only the list reaches.
  const shown = one.data ?? rows[listedAt];
  const { retry, cancel } = useJobActions();

  const counts = query.data?.counts;
  const unreachable = unreachableLine((query.data?.unreachable ?? []).map(jobServiceLabel));
  const clear = () => {
    setSince('30d');
    setResetKey((key) => key + 1);
  };

  return (
    <PageLayout icon={Layers} title="Jobs" description="What is waiting, running or failed in the background, and what you can do about it">
      {may === false ? (
        <NoAccess what="the jobs list" />
      ) : query.isPending ? (
        <PageSkeleton statCards={0} tableRows={8} />
      ) : query.isError && !query.data ? (
        <QueryError what="jobs" onRetry={() => query.refetch()} error={query.error} retrying={query.isFetching} testId="jobs-error" />
      ) : (
        <div className="flex flex-col gap-4">
          {unreachable && (
            <div data-testid="jobs-unreachable">
              <Note tone="warning">{unreachable}</Note>
            </div>
          )}
          {query.data && !query.data.sources.includes(KNOWLEDGE_SERVICE) && (
            <div data-testid="jobs-no-knowledge">
              <Note>Knowledge syncs are not listed here yet. Each knowledge base shows its own syncs.</Note>
            </div>
          )}
          <DataTableWithViews
            columns={JOB_COLUMNS}
            data={rows}
            getRowId={(row) => row.id}
            hideViewSwitcher
            searchColumn="name"
            searchPlaceholder="Search jobs…"
            initialColumnVisibility={JOB_COLUMN_VISIBILITY}
            filters={[
              { column: 'state', title: 'State', options: (Object.keys(JOB_STATE_LABEL) as JobState[]).map((s) => ({ label: JOB_STATE_LABEL[s], value: s, count: counts?.byState[s] ?? 0 })) },
              { column: 'kind', title: 'Kind', options: (Object.keys(JOB_KIND_LABEL) as JobKind[]).map((k) => ({ label: JOB_KIND_LABEL[k], value: k, count: counts?.byKind[k] ?? 0 })) },
            ]}
            prependFilters={
              <JobFilters
                everyTeam={mayEveryTeam ? everyTeam : undefined}
                onEveryTeamChange={(value) => {
                  setAllChosen(value);
                  list.reset();
                }}
                since={since}
                onSinceChange={(value) => {
                  setSince(value);
                  list.reset();
                }}
              />
            }
            filterResetKey={resetKey}
            onColumnFiltersChange={list.onColumnFiltersChange}
            serverPagination={serverPagination(list, query)}
            emptyState={<ListEmpty icon={Layers} noun="jobs" filtered={list.isFiltered || since !== '30d'} onClear={clear} description="Work that runs in the background shows here while it waits, runs or fails." />}
          />
        </div>
      )}
      <JobSheet
        open={!!openId && may === true}
        onOpenChange={(o) => !o && router.replace(pathname, { scroll: false })}
        job={shown}
        actions={one.isError ? undefined : one.data}
        error={one.error}
        onReload={() => void one.refetch()}
        navigation={
          listedAt < 0
            ? undefined
            : {
                currentIndex: listedAt,
                totalCount: rows.length,
                onPrev: listedAt > 0 ? () => open(rows[listedAt - 1].id) : undefined,
                onNext: listedAt < rows.length - 1 ? () => open(rows[listedAt + 1].id) : undefined,
              }
        }
        onRetry={(id) => retry.mutate(id, { onSuccess: () => toast.success('Trying the job again'), onError: (e) => toast.error(e.message) })}
        retrying={retry.isPending}
        onStop={async (id) => {
          await cancel.mutateAsync(id);
          toast.success('Job stopped');
        }}
        stopping={cancel.isPending}
      />
    </PageLayout>
  );
}
