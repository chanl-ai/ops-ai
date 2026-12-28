'use client';

import * as React from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { usePagedQuery } from '@/hooks/paged-query';
import { api } from '@/lib/api';
import { sdk } from '@/lib/api/ops-sdk';
import type { OpsAI } from '@chanl-ai/ops-ai';
import type { BulkResult } from '@/lib/types/domain';
import type { DefinitionView, DiffSide, EngineDefinition, EngineRunInput, EngineRunsParams, OptionSource, StartWorkflowInput, WorkingCopySaved } from '@/lib/types/engine';
import type { SaveBase } from '@/lib/save-base';
import { chatRunView, FOLLOW_MS, readAgainIn, type ChatRunView, type StartedRun } from '@/lib/chat-run';
import { PICK_LIST } from '@/lib/pick-lists';
import { useTeamQuery } from './team-query';

const ek = {
  nodeTypes: ['engine', 'node-types'] as const,
  definition: (id: string, version?: number) => ['engine', 'definition', id, version ?? 'latest'] as const,
  runs: (p: EngineRunsParams = {}) => ['engine', 'runs', p] as const,
  run: (id: string) => ['engine', 'run', id] as const,
  /** The run as its chat card shows it, which may be masked where the run's page is not; under the run's key, so what refreshes one refreshes both. */
  runInChat: (id: string) => ['engine', 'run', id, 'chat'] as const,
  options: (source: string) => ['engine', 'options', source] as const,
  sample: (id: string, step: string, digest: string) => ['engine', 'sample', id, step, digest] as const,
};

/** A run stops changing once it succeeds, fails or is cancelled (ops_engine.store.runs.TERMINAL). */
export const TERMINAL_RUN = ['succeeded', 'failed', 'cancelled'];

export const useNodeTypes = () => useTeamQuery({ queryKey: ek.nodeTypes, queryFn: () => api.engine.nodeTypes(), staleTime: 5 * 60_000 });

/** The latest version, or the one a run is pinned to. */
export const useDefinition = (workflowId: string, version?: number) =>
  useTeamQuery({ queryKey: ek.definition(workflowId, version), queryFn: () => api.engine.definition(workflowId, version), retry: false, enabled: !!workflowId });

/** The server's checks for the definition on screen; nothing is saved. */
export const useValidateDefinition = () => useMutation({ mutationFn: (d: EngineDefinition) => api.engine.validate(d) });

export function usePublishDefinition() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (d: EngineDefinition) => api.engine.publish(d),
    onSuccess: (p) => qc.invalidateQueries({ queryKey: ['engine', 'definition', p.workflowId] }),
  });
}

/** The checks of a stored definition, for a workflow with no working copy yet; nothing is saved. */
export const useDefinitionChecks = (definition: EngineDefinition | undefined, digest: string | undefined) =>
  useTeamQuery({ queryKey: ['engine', 'checks', digest ?? 'none'], queryFn: () => api.engine.validate(definition as EngineDefinition), enabled: !!definition && !!digest, staleTime: 60_000 });

/**
 * Saves the working copy. The reply carries the copy and the base the next save names, so the cached workflow takes
 * them without a second read; a refused save (409 `stale_base`) leaves the cache as it was.
 */
export function useSaveWorkingCopy(workflowId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ definition, base }: { definition: EngineDefinition; base: SaveBase & { replacesDigest?: string } }) => api.engine.saveWorkingCopy(workflowId, definition, base),
    onSuccess: (saved: WorkingCopySaved) =>
      qc.setQueriesData<DefinitionView>({ queryKey: ['engine', 'definition', workflowId, 'latest'] }, (view) => view && { ...view, workingCopy: saved.workingCopy, saveBase: saved.saveBase }),
  });
}

/**
 * Writes an older version's steps over the working copy, naming the copy the page read; nothing goes live until it is
 * published. A copy saved by someone since is refused (409 `stale_base`) and kept.
 */
export function useRestoreAsWorkingCopy(workflowId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ version, base }: { version: number; base: SaveBase }) => api.engine.saveWorkingCopy(workflowId, (await api.engine.definition(workflowId, version)).definition, base),
    onSuccess: (saved: WorkingCopySaved) =>
      qc.setQueriesData<DefinitionView>({ queryKey: ['engine', 'definition', workflowId, 'latest'] }, (view) => view && { ...view, workingCopy: saved.workingCopy, saveBase: saved.saveBase }),
    onSettled: () => qc.invalidateQueries({ queryKey: ['engine', 'definition', workflowId] }),
  });
}

/** What changed between two sides of a workflow: version numbers, `live` or `working-copy`. */
export const useDefinitionDiff = (workflowId: string, from: DiffSide | undefined, to: DiffSide | undefined) =>
  useTeamQuery({ queryKey: ['engine', 'diff', workflowId, from, to], queryFn: () => api.engine.diff(workflowId, from as DiffSide, to as DiffSide), enabled: from !== undefined && to !== undefined, retry: false });

/** What publishing the working copy would change, what blocks it and whether it waits for a review; read when the dialog opens. */
export const useWorkflowPublishPreview = (workflowId: string, enabled: boolean) =>
  useTeamQuery({ queryKey: ['engine', 'publish-preview', workflowId], queryFn: () => api.engine.publishPreview(workflowId), enabled, retry: false, staleTime: 0 });

/**
 * Publishes the working copy in one call: the server refuses on any problem the preview lists before making a
 * version, then makes it and opens its publish request, which goes live at once where the team's policy needs no
 * review. Without a working copy it asks to publish the newest draft.
 */
export function usePublishWorkingCopy(workflowId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ view, note }: { view: DefinitionView; note: string }) =>
      api.engine.requestPublish(workflowId, view.workingCopy ? { note, baseVersion: view.saveBase.version, baseDigest: view.saveBase.digest } : { note }),
    onSettled: () =>
      Promise.all([
        qc.invalidateQueries({ queryKey: ['engine', 'definition', workflowId] }),
        qc.invalidateQueries({ queryKey: ['engine', 'publish-preview', workflowId] }),
        qc.invalidateQueries({ queryKey: ['workflows'] }),
        qc.invalidateQueries({ queryKey: ['reviews'] }),
      ]),
  });
}

/** Opens a publish request for a draft; the Workflows list and Reviews show it at once. */
export function useRequestDefinitionPublish(workflowId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (input: { version?: number; note: string }) => api.engine.requestPublish(workflowId, input),
    onSettled: () =>
      Promise.all([
        qc.invalidateQueries({ queryKey: ['engine', 'definition', workflowId] }),
        qc.invalidateQueries({ queryKey: ['workflows'] }),
        qc.invalidateQueries({ queryKey: ['reviews'] }),
      ]),
  });
}

export function useSetDefinitionPaused(workflowId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (paused: boolean) => api.engine.setPaused(workflowId, paused),
    onSettled: () => Promise.all([qc.invalidateQueries({ queryKey: ['engine', 'definition', workflowId] }), qc.invalidateQueries({ queryKey: ['workflows'] })]),
  });
}

/**
 * What a step receives, for the step sheet and its field picker. Keyed by the saved copy's digest, so a step the
 * server did not hold yet is asked again once the autosave lands. While that new read runs, the same step's last reply
 * stays on screen; another step's never does, so moving to a step shows its own loading state.
 */
export const useStepSample = (workflowId: string, step: string | undefined, savedDigest: string) =>
  useTeamQuery({
    queryKey: ek.sample(workflowId, step ?? '', savedDigest),
    queryFn: () => api.engine.sample(workflowId, step as string),
    enabled: !!workflowId && !!step,
    staleTime: 30_000,
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[2] === workflowId && prevQuery?.queryKey[3] === (step ?? '') ? prev : undefined),
  });

/** Choices for a node form field; `steps` is the definition on screen, so it is never fetched. */
export const useEngineOptions = (source: OptionSource | undefined) =>
  useTeamQuery({
    queryKey: ek.options(source ?? 'none'),
    queryFn: () => api.engine.options(source as Exclude<OptionSource, 'steps'>),
    // Knowledge bases are not a list the engine's option route answers (it refuses with 400); the field stays free.
    enabled: !!source && source !== 'steps' && source !== 'knowledge',
    meta: PICK_LIST,
    staleTime: 60_000,
  });

export function useCancelEngineRun() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (runId: string) => api.engine.cancelRun(runId),
    onSettled: (_r, _e, runId) => Promise.all([qc.invalidateQueries({ queryKey: ek.run(runId) }), qc.invalidateQueries({ queryKey: ['engine', 'runs'] }), qc.invalidateQueries({ queryKey: ['reviews'] })]),
  });
}

/** Retry on a Stuck run: it is queued again and the page polls it on. */
export function useRetryEngineRun() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (runId: string) => api.engine.retryRun(runId),
    onSettled: (_r, _e, runId) => Promise.all([qc.invalidateQueries({ queryKey: ek.run(runId) }), qc.invalidateQueries({ queryKey: ['engine', 'runs'] })]),
  });
}

/** Redrive on a Failed run: it is queued again from its failed step, on its own version or on the live one, and the
 * page polls it on. */
export function useRedriveEngineRun() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ runId, version }: { runId: string; version?: 'pinned' | 'live' }) => api.engine.redriveRun(runId, version),
    onSettled: (_r, _e, { runId }) => Promise.all([qc.invalidateQueries({ queryKey: ek.run(runId) }), qc.invalidateQueries({ queryKey: ['engine', 'runs'] })]),
  });
}

/** Run again on an email the mailbox listener set aside; Activity lists the run it starts. */
export function useRunSetAsideEmail() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (eventId: string) => api.engine.runSetAsideEmail(eventId),
    onSettled: () => Promise.all([qc.invalidateQueries({ queryKey: ['activity'] }), qc.invalidateQueries({ queryKey: ['engine', 'runs'] })]),
  });
}

export function useStartEngineRun() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (i: EngineRunInput) => api.engine.startRun(i),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['engine', 'runs'] }),
  });
}

/** Starts a run from its trigger's start form: a test email, a form, whatever kind the trigger declares. */
export function useStartWorkflow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (i: StartWorkflowInput) => api.engine.startWorkflow(i),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['engine', 'runs'] }),
  });
}

/** A row of the runs list, as `GET /v1/runs` answers it. */
export type EngineRunRow = Awaited<ReturnType<OpsAI['raw']['agents']['runs_list_engine']>>['data'][number];

/** One page of the team's runs; polled, since workers move runs on without the page asking. */
export const useEngineRuns = (p: EngineRunsParams) =>
  usePagedQuery({ queryKey: ek.runs(p), queryFn: () =>
      sdk((ops) =>
        ops.raw.agents.runs_list_engine({ query: { workflowId: p.workflowId ? [p.workflowId] : undefined, status: p.status?.length ? p.status : undefined, page: p.page ?? 1, pageSize: p.pageSize ?? 20, sortBy: p.sortBy, sortOrder: p.sortOrder } }),
      ),
    refetchInterval: 5_000,
  });

/** A run's detail, polled while a worker may still be moving it; a run waiting on a person is polled more slowly. */
export const useEngineRun = (runId: string) =>
  useTeamQuery({
    queryKey: ek.run(runId),
    queryFn: () => api.engine.run(runId),
    refetchInterval: (q) => {
      const status = q.state.data?.status;
      if (!status || TERMINAL_RUN.includes(status)) return status ? false : 1_500;
      return status === 'waiting' ? 5_000 : 1_500;
    },
    // A run page left open in another tab still moves to the run's end, so it never shows Running after it finished.
    refetchIntervalInBackground: true,
  });

/**
 * A run a chat call started, as its card draws it. A conversation can stay open for days with many such cards, so unlike
 * the run page this reads only while the tab is in view, less often over time, and stops after `FOLLOW_MS`; coming back
 * to the tab still reads it once. `stopped` says the state on screen is no longer followed.
 *
 * The run's card follows it. A plan step that names the run (`follow: false`) is drawn from the same read: it asks only
 * when nothing has read the run yet, and then shows each state the card's reads bring.
 */
export function useChatRun({ runId, recorded }: StartedRun, { follow = true }: { follow?: boolean } = {}): ChatRunView & { stopped: boolean } {
  const [openedAt] = React.useState(() => Date.now());
  const q = useTeamQuery({
    queryKey: ek.runInChat(runId),
    queryFn: () => api.engine.run(runId, { inChat: true }),
    refetchInterval: ({ state }) => follow && readAgainIn(chatRunView(recorded, state).pollMs, Date.now() - openedAt),
    ...(follow ? {} : { staleTime: Infinity, refetchOnWindowFocus: false, refetchOnReconnect: false }),
  });
  const view = chatRunView(recorded, q);
  // Each read, failed or not, draws the card again, so the last one finds the time is up.
  const readAt = Math.max(q.dataUpdatedAt, q.errorUpdatedAt);
  return { ...view, stopped: !!view.pollMs && readAt - openedAt >= FOLLOW_MS };
}

/** Deletes v2 drafts one by one; a workflow that has run comes back as skipped with the server's reason. */
export function useDeleteDefinitions() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (ids: string[]): Promise<BulkResult> => {
      const result: BulkResult = { updated: [], skipped: [] };
      for (const id of ids) {
        try {
          await api.engine.deleteDefinition(id);
          result.updated.push(id);
        } catch (e) {
          result.skipped.push({ id, reason: e instanceof Error ? e.message : 'Not deleted' });
        }
      }
      return result;
    },
    onSettled: () => Promise.all([qc.invalidateQueries({ queryKey: ['workflows'] }), qc.invalidateQueries({ queryKey: ['engine', 'definition'] })]),
  });
}
