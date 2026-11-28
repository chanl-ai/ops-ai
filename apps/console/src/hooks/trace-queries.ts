'use client';

/** A chat turn's run and its steps, on the generated SDK: the newest run of a thread, and one run's trace. */
import { sdk } from '@/lib/api/ops-sdk';
import type { OpsAI } from '@chanl-ai/ops-ai';

import { useTeamQuery } from './team-query';

type Agents = OpsAI['raw']['agents'];
export type RunTrace = Awaited<ReturnType<Agents['threads_run_trace']>>;
export type TraceStep = RunTrace['steps'][number];

/** How often a trace that has not ended is read again, so its steps appear as they happen. */
const WHILE_RUNNING_MS = 4_000;

/** The run's steps from the server. A run that has not stopped is read again until it does. */
export const useRunTrace = (threadId: string, runId: string) =>
  useTeamQuery({
    queryKey: ['trace', threadId, runId],
    queryFn: () => sdk((ops) => ops.raw.agents.threads_run_trace({ path: { thread_id: threadId, run_id: runId } })),
    refetchInterval: (q) => (q.state.data && !q.state.data.stopReason ? WHILE_RUNNING_MS : false),
  });

/** The thread's runs, newest last as the journal lists them; the test chat opens the newest one's trace. */
export const useThreadRuns = (threadId: string | undefined) =>
  useTeamQuery({
    // Under 'chat' so the refresh after a reply also refreshes the runs.
    queryKey: ['chat', 'runs', threadId],
    queryFn: () => sdk((ops) => ops.raw.agents.threads_thread_runs({ path: { thread_id: threadId! } })),
    enabled: !!threadId,
  });
