'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';

import { usePagedQuery } from '@/hooks/paged-query';
import { api } from '@/lib/api';
import type { ListParams } from '@/lib/types/query';
import { useTeamQuery } from './team-query';

/** Eval keys sit under the agent's key, so a write that changes the agent's evals refreshes them all at once. */
export const ek = {
  root: (agentId: string) => ['agent', agentId, 'evals'] as const,
  runs: (agentId: string, p: unknown) => ['agent', agentId, 'evals', 'runs', p] as const,
  latest: (agentId: string) => ['agent', agentId, 'evals', 'latest'] as const,
  run: (runId: string) => ['eval-run', runId] as const,
};

export const useEvalRuns = (agentId: string, p: ListParams) => usePagedQuery({ queryKey: ek.runs(agentId, p), queryFn: () => api.evals.runs(agentId, p) });
export const useEvalRun = (runId: string | null) => useTeamQuery({ queryKey: ek.run(runId ?? ''), queryFn: () => api.evals.getRun(runId!), enabled: !!runId });

/** The newest kept run with its results: the id from page 1 of the runs list at a page size of 1, then the single read; null when none has run. */
export const useLatestEvalRun = (agentId: string) =>
  useTeamQuery({ queryKey: ek.latest(agentId), queryFn: async () => {
      const newest = (await api.evals.runs(agentId, { page: 1, pageSize: 1 })).data[0];
      return newest ? api.evals.getRun(newest.id) : null;
    },
  });

/** Runs the agent's cases; the answer carries the publish gate's steps for the newest version. */
export function useRunEvals(agentId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.evals.run(agentId),
    // A finished run changes the agent's version history and model risk's eval lines too.
    onSuccess: () => Promise.all([qc.invalidateQueries({ queryKey: ek.root(agentId) }), qc.invalidateQueries({ queryKey: ['agent', agentId] }), qc.invalidateQueries({ queryKey: ['model-risk'] })]),
  });
}


