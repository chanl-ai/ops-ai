'use client';

import * as React from 'react';
import { toast } from 'sonner';
import { keepPreviousData, useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query';

import { usePagedQuery } from '@/hooks/paged-query';
import { api } from '@/lib/api';
import { ApiError } from '@/lib/api/contract';
import { IdleTimeout, withIdleTimeout } from '@/lib/api/idle';
import { withPart } from '@/lib/chat-parts';
import { localTimeZone } from '@/lib/format';
import { applyTurnFrame } from '@/lib/turn-blocks';
import type { BudgetAnswer, ChatFilters, ChatMessage, ChatThreadListParams, ChatThreadInput, ChatThreadPatch, MessageFeedback, SendInput, WidgetAction } from '@/lib/types/chat';
import type { ListParams } from '@/lib/types/query';
import { teamKey, useTeamInfiniteQuery, useTeamQuery } from './team-query';

/** Every chat key starts with 'chat', so one invalidation refreshes the rail, the table and the open thread. */
export const ck = {
  agents: ['chat', 'agents'] as const,
  threads: (p: unknown) => ['chat', 'threads', p] as const,
  rail: (p: unknown) => ['chat', 'rail', p] as const,
  thread: (id: string) => ['chat', 'thread', id] as const,
};

export const useChatAgents = () => useTeamQuery({ queryKey: ck.agents, queryFn: async () => (await api.chat.agents()) ?? [], staleTime: 60_000 });
export const useChatThreads = (p: ListParams<ChatFilters>) => usePagedQuery({ queryKey: ck.threads(p), queryFn: () => api.chat.threads.list(p) });
/** The rail: the first page, then the next page of the shared list contract per `fetchNextPage`. */
export const useChatThreadPages = (p: Omit<ChatThreadListParams, 'page'>) =>
  useTeamInfiniteQuery({
    queryKey: ck.rail(p),
    queryFn: ({ pageParam }) => api.chat.threads.list({ ...p, page: pageParam }),
    initialPageParam: 1,
    getNextPageParam: (last) => (last.pagination.hasNext ? last.pagination.page + 1 : undefined),
    placeholderData: keepPreviousData,
  });
export const useChatThread = (id: string | undefined) => useTeamQuery({ queryKey: ck.thread(id ?? ''), queryFn: () => api.chat.threads.get(id!), enabled: !!id });

function useWrite<A, R>(fn: (a: A) => Promise<R>, alsoRoots: string[] = []) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: () => Promise.all(['chat', ...alsoRoots].map((r) => qc.invalidateQueries({ queryKey: [r] }))),
  });
}

export const useCreateThread = () => useWrite((i: ChatThreadInput) => api.chat.threads.create(i));
export const useUpdateThread = () => useWrite(({ id, patch }: { id: string; patch: ChatThreadPatch }) => api.chat.threads.update(id, patch));
/** The open page still shows the deleted chat until it moves on, so that chat's own reads are not asked again: they would
 * answer 404. They are marked stale, so going back to its address asks and says it is gone. */
export function useDeleteThread() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.chat.threads.remove(id),
    onSuccess: (_answer, id) =>
      Promise.all([
        qc.invalidateQueries({ queryKey: ['chat'], predicate: (q) => !q.queryKey.includes(id) }),
        qc.invalidateQueries({ queryKey: ['chat'], predicate: (q) => q.queryKey.includes(id), refetchType: 'none' }),
      ]),
  });
}
export const useBulkUpdateThreads = () => useWrite(({ ids, patch }: { ids: string[]; patch: Pick<ChatThreadPatch, 'pinned' | 'archived'> }) => api.chat.threads.bulkUpdate(ids, patch));
export const useBulkDeleteThreads = () => useWrite((ids: string[]) => api.chat.threads.bulkRemove(ids));
export const useMessageFeedback = () =>
  useWrite(({ threadId, messageId, feedback }: { threadId: string; messageId: string; feedback: MessageFeedback | null }) => api.chat.feedback(threadId, messageId, feedback));
/**
 * Approving or rejecting from a chat card is a decision on the review, made through Reviews' own route (the review id
 * is the thread id), so the chat, the Reviews queue and the overview counts all refresh.
 */
export const useDecideFromChat = () =>
  useWrite(
    ({ threadId, decision, reason, stepUpToken }: { threadId: string; decision: 'approved' | 'rejected'; reason?: string; stepUpToken?: string }) =>
      api.reviews.decide(threadId, { decision, reason, stepUpToken }),
    ['reviews', 'overview'],
  );
/** Form widgets submit through the chat route; approvals use `useDecideFromChat`. */
export const useWidgetAction = () =>
  useWrite(
    ({ threadId, messageId, widgetId, action }: { threadId: string; messageId: string; widgetId: string; action: WidgetAction }) => api.chat.widgetAction(threadId, messageId, widgetId, action),
    ['reviews', 'overview'],
  );

/** Continue or raise a spent conversation budget; the server checks who may do which. */
export const useAnswerBudget = () => useWrite(({ threadId, answer }: { threadId: string; answer: BudgetAnswer }) => api.chat.budget(threadId, answer));

// ── Streaming replies ──
// A reply in flight lives outside React, keyed by thread, so it keeps streaming when the person moves from
// /chat to /chat/[id] or opens another conversation, and the rail can show which threads are still answering.

export type LivePhase = 'sending' | 'thinking' | 'retrieving' | 'calling_tool' | 'writing' | 'checking';

export interface LiveTurn {
  threadId: string;
  /** Messages from this id on are being replaced (edit or regenerate) and are hidden while the turn runs. */
  cutFrom?: string;
  userMessage?: ChatMessage;
  assistant: ChatMessage;
  phase: LivePhase;
  streaming: boolean;
  /** The request failed before the server stored anything; the typed message is kept so it can be resent. */
  failed?: { message: string; input: SendInput };
  /** The reply's run, from its first frame: Stop cancels it on the server. */
  runId?: string;
  /** Stop was pressed and the cancel sent; the stream ends on its own with the reply marked stopped. */
  stopping?: boolean;
}

let turns: Record<string, LiveTurn> = {};
const controllers: Record<string, AbortController> = {};
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());
const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
};
function patch(threadId: string, fn: (t: LiveTurn) => LiveTurn) {
  const t = turns[threadId];
  if (!t) return;
  turns = { ...turns, [threadId]: fn(t) };
  emit();
}
function clear(threadId: string) {
  const { [threadId]: _, ...rest } = turns;
  turns = rest;
  emit();
}

// The longest a reply's stream may bring nothing, neither an event nor the server's keep-alive, before the page gives
// the connection up.
const REPLY_IDLE_MS = 120_000;
async function run(qc: QueryClient, threadId: string, input: SendInput, cutFrom?: string) {
  controllers[threadId]?.abort();
  const ctrl = new AbortController();
  controllers[threadId] = ctrl;
  const at = new Date().toISOString();
  turns = {
    ...turns,
    [threadId]: {
      threadId,
      cutFrom,
      userMessage: input.regenerate || input.retry ? undefined : { id: input.edit ?? 'pending-user', role: 'user', content: input.content, at, attachments: input.attachments },
      assistant: { id: 'pending-assistant', role: 'assistant', content: '', at },
      phase: 'sending',
      streaming: true,
    },
  };
  emit();
  let started = false;
  // A reply ends with `done` or `error`. A stream that stops without either dropped mid-reply (proxy, network, server).
  let ended = false;
  let messageId: string | undefined;
  try {
    for await (const ev of withIdleTimeout(api.chat.send(threadId, { ...input, timeZone: localTimeZone() }, ctrl.signal), REPLY_IDLE_MS)) {
      if (ev.type === 'done' || ev.type === 'error') ended = true;
      if (ev.type === 'start') {
        messageId = ev.messageId;
        started = true;
        patch(threadId, (t) => ({ ...t, userMessage: ev.userMessage ?? t.userMessage, assistant: { ...t.assistant, id: ev.messageId }, phase: 'thinking', runId: ev.runId ?? undefined }));
        // Stop pressed before the run was named: cancel it now; a server that names no run gets the stream closed.
        if (turns[threadId]?.stopping) {
          if (ev.runId) cancelRun(threadId, ev.runId);
          else ctrl.abort();
        }
      } else if (ev.type === 'status') patch(threadId, (t) => ({ ...t, phase: ev.phase }));
      else if (ev.type === 'tool_start') patch(threadId, (t) => ({ ...t, assistant: { ...t.assistant, toolCalls: [...(t.assistant.toolCalls ?? []), ev.call] } }));
      else if (ev.type === 'tool_end') patch(threadId, (t) => ({ ...t, assistant: { ...t.assistant, toolCalls: (t.assistant.toolCalls ?? []).map((c) => (c.id === ev.call.id ? ev.call : c)) } }));
      else if (ev.type === 'widget') patch(threadId, (t) => ({ ...t, assistant: { ...t.assistant, widgets: [...(t.assistant.widgets ?? []), ev.widget] } }));
      else if (ev.type === 'part') patch(threadId, (t) => ({ ...t, assistant: { ...t.assistant, parts: withPart(t.assistant.parts, ev.part) } }));
      else if (ev.type === 'text') patch(threadId, (t) => ({ ...t, phase: 'writing', assistant: { ...t.assistant, content: t.assistant.content + ev.delta } }));
      else if (ev.type === 'replace') patch(threadId, (t) => ({ ...t, assistant: { ...t.assistant, content: ev.text } }));
      else if (ev.type === 'citations') patch(threadId, (t) => ({ ...t, assistant: { ...t.assistant, citations: ev.citations } }));
      else if (ev.type === 'mode' || ev.type === 'plan' || ev.type === 'agent_asked' || ev.type === 'handoff')
        patch(threadId, (t) => ({ ...t, assistant: { ...t.assistant, turn: applyTurnFrame(t.assistant.turn, ev, t.assistant.content.length) } }));
      else if (ev.type === 'done')
        // The stored message carries the turn's blocks, rebuilt from the run as a reload rebuilds them.
        patch(threadId, (t) => ({ ...t, assistant: { ...ev.message, turn: ev.message.turn ?? t.assistant.turn } }));
      // The reply keeps the service's message and the refusal's code; the message view words the code for its reader.
      else if (ev.type === 'error') patch(threadId, (t) => ({ ...t, assistant: { ...ev.partial, error: ev.message, errorCode: ev.code ?? ev.partial?.errorCode, errorKind: ev.kind, errorRetryable: ev.retryable } }));
    }
  } catch (e) {
    if (e instanceof IdleTimeout) {
      // The connection went silent without ending the reply: say so and offer to send again, rather than "Thinking" forever.
      ctrl.abort();
      patch(threadId, (t) => ({ ...t, streaming: false, failed: { message: `No reply after ${Math.round(REPLY_IDLE_MS / 60_000)} minutes. The agent may be busy; send it again.`, input } }));
      await qc.invalidateQueries({ queryKey: ['chat'] });
      return;
    }
    // A refused retry (409) leaves the failed reply as it was: the sentence goes in a toast, no live turn stays.
    if (input.retry && e instanceof ApiError && e.status === 409) {
      toast.error(e.message);
      clear(threadId);
      return;
    }
    if (!ctrl.signal.aborted && !started) {
      patch(threadId, (t) => ({ ...t, streaming: false, failed: { message: (e as Error).message, input } }));
      // The server may have stored the question before failing; read it back so the thread shows it once.
      await qc.invalidateQueries({ queryKey: ['chat'] });
      return;
    }
  } finally {
    if (controllers[threadId] === ctrl) delete controllers[threadId];
  }
  if (started && !ended && !ctrl.signal.aborted) {
    // Dropped mid-reply: keep the server's copy if it stored one, otherwise offer to send again.
    patch(threadId, (t) => ({ ...t, streaming: false }));
    await qc.invalidateQueries({ queryKey: ['chat'] });
    const stored = qc.getQueryData<{ messages?: { id: string }[] }>(teamKey(ck.thread(threadId)))?.messages?.some((m) => m.id === messageId);
    if (!stored) {
      patch(threadId, (t) => ({ ...t, failed: { message: 'The connection dropped before the reply finished. Nothing was lost on your side; send it again.', input } }));
      return;
    }
    if (!controllers[threadId]) clear(threadId);
    return;
  }
  // The server stored the turn (finished, stopped or failed part-way); show its copy, then drop the live one.
  patch(threadId, (t) => ({ ...t, streaming: false }));
  await qc.invalidateQueries({ queryKey: ['chat'] });
  if (!controllers[threadId]) clear(threadId);
}

/** The reply streaming into a thread, if any. */
export function useLiveTurn(threadId: string | undefined) {
  return React.useSyncExternalStore(
    subscribe,
    () => (threadId ? turns[threadId] : undefined),
    () => undefined,
  );
}

const streamingIds = () => Object.values(turns).filter((t) => t.streaming).map((t) => t.threadId).join(',');
/** Threads with a reply in flight, for the rail's activity dots. */
export function useStreamingThreadIds() {
  const ids = React.useSyncExternalStore(subscribe, streamingIds, () => '');
  return React.useMemo(() => new Set(ids ? ids.split(',') : []), [ids]);
}

/** How long a stopped reply may take to end its stream: keep-alives go on arriving while the server finishes a call. */
const STOP_END_MS = 15_000;
/**
 * Asks the server to cancel the reply's run. The stream is closed when the run already ended (409), when the call fails,
 * and when the server has not ended it in time.
 */
function cancelRun(threadId: string, runId: string) {
  // This reply's own stream: a message sent meanwhile has another.
  const ctrl = controllers[threadId];
  const close = () => ctrl?.abort();
  api.chat.stop(threadId, runId).catch(close);
  setTimeout(close, STOP_END_MS);
}

/**
 * Stops the reply in a thread: the server is asked to cancel its run, so no further model or tool call starts, and the
 * stream ends with the reply stored as stopped. Closing the stream alone would not stop the run, which goes on for a
 * reader who left. A press before the first frame names the run is kept and sent when it does; a second press does
 * nothing.
 */
function stopReply(threadId: string) {
  const t = turns[threadId];
  if (!t?.streaming || t.stopping) return;
  patch(threadId, (x) => ({ ...x, stopping: true }));
  if (t.runId) cancelRun(threadId, t.runId);
  // Started without a run named (the mock): closing the stream is all there is.
  else if (t.phase !== 'sending') controllers[threadId]?.abort();
}

/** Stops every reply in flight; the chat pages call it when the person leaves chat altogether. */
export const abortAllReplies = () => Object.values(controllers).forEach((c) => c.abort());

export function useSendMessage() {
  const qc = useQueryClient();
  return React.useMemo(
    () => ({
      send: (threadId: string, input: SendInput, cutFrom?: string) => void run(qc, threadId, input, cutFrom),
      stop: stopReply,
      dismiss: (threadId: string) => clear(threadId),
    }),
    [qc],
  );
}

/** The agent the team's new chats start on. An empty reply (the transport reads a body without `data` as undefined) is no default, not an undefined query result. */
export const useDefaultAgent = () => useTeamQuery({ queryKey: ['chat', 'default-agent'], queryFn: async () => (await api.chat.defaultAgent.get()) ?? {}, staleTime: 60_000 });
/** Whether agents-service lets the person change the default: the console offers the control only then. */
export const useCanSetDefaultAgent = () => useDefaultAgent().data?.canChange === true;
/** A team admin's: new chats start on `agentId` from now on. */
export const useSetDefaultAgent = () => useWrite((agentId: string) => api.chat.defaultAgent.set(agentId));
