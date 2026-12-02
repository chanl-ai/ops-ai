'use client';

/** One chat turn's run and its steps, on the generated SDK. */
import { sdk } from '@/lib/api/ops-sdk';
import type { OpsAI } from '@chanl-ai/ops-ai';

import { useTeamQuery } from './team-query';

type Agents = OpsAI['raw']['agents'];
export type RunTrace = Awaited<ReturnType<Agents['threads_run_trace']>>;
export type TraceStep = RunTrace['steps'][number];

/** How often a trace that has not ended is read again, so its steps appear as they happen. */
const WHILE_RUNNING_MS = 4_000;

/** The run's steps from the server, of one kind when `kind` is set. A run that has not stopped is read again until it does. */
export const useRunTrace = (threadId: string, runId: string, kind?: TraceStep['kind']) =>
  useTeamQuery({
    queryKey: ['trace', threadId, runId, kind ?? 'all'],
    queryFn: () => sdk((ops) => ops.raw.agents.threads_run_trace({ path: { thread_id: threadId, run_id: runId }, query: kind ? { kind } : {} })),
    placeholderData: (previous) => previous,
    refetchInterval: (q) => (q.state.data && !q.state.data.stopReason ? WHILE_RUNNING_MS : false),
  });
