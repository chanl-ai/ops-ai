'use client';

import { type Query, useMutation, useQueryClient } from '@tanstack/react-query';

import { api } from '@/lib/api';
import { isUnreachable } from '@/lib/api/unreachable';
import { type Job, type JobKind, type JobSince, JOBS_POLL_SLOW_MS, jobsReadRefused, jobsSince, type JobState, poll } from '@/lib/jobs';

import { usePagedQuery } from './paged-query';
import { useTeamQuery } from './team-query';

const JOBS = 'jobs';
const OUTAGE_MS = 10_000;

/** After an outage, asks until the services answer; otherwise as `poll` says for the jobs on screen. */
const pollShown = <T,>(shown: (data: T) => Job[]) =>
  (query: Query<T, Error, T, readonly unknown[]>) => {
    if (query.state.status === 'error' && isUnreachable(query.state.error)) return OUTAGE_MS;
    return poll(query.state.data && shown(query.state.data), query.state.error);
  };

export interface JobsListParams {
  page: number;
  pageSize: number;
  search?: string;
  state?: string[];
  kind?: string[];
  everyTeam: boolean;
  since: JobSince;
}

/** One page of background jobs: the acting team's, or every team's. */
export const useJobs = (p: JobsListParams, enabled: boolean) =>
  usePagedQuery({
    queryKey: [JOBS, 'list', p],
    queryFn: () =>
      api.jobs.list({
        page: p.page,
        pageSize: p.pageSize,
        search: p.search,
        state: p.state?.length ? (p.state as JobState[]) : undefined,
        kind: p.kind?.length ? (p.kind as JobKind[]) : undefined,
        team: p.everyTeam ? 'all' : undefined,
        since: jobsSince(p.since, Date.now()),
      }),
    enabled,
    refetchInterval: pollShown((page) => page.data),
  });

/** One job, for the panel; a job the person may not see is a 404. */
export const useJob = (id: string | null) =>
  useTeamQuery({ queryKey: [JOBS, 'one', id], queryFn: () => api.jobs.get(id ?? ''), enabled: !!id, refetchInterval: pollShown((job) => [job]) });

/** The acting team's counts, for the sidebar. */
export const useJobCounts = (enabled: boolean) =>
  useTeamQuery({ queryKey: [JOBS, 'counts'], queryFn: () => api.jobs.counts(), enabled, refetchInterval: (q) => (jobsReadRefused(q.state.error) ? false : JOBS_POLL_SLOW_MS) });

/** Try again and Stop. Both read the jobs again however they end: an unanswered request may still have acted. */
export function useJobActions() {
  const qc = useQueryClient();
  const onSettled = () => qc.invalidateQueries({ queryKey: [JOBS] });
  const retry = useMutation({ mutationFn: (id: string) => api.jobs.retry(id), onSettled });
  const cancel = useMutation({ mutationFn: (id: string) => api.jobs.cancel(id), onSettled });
  return { retry, cancel };
}
