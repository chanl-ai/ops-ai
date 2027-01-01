'use client';

import * as React from 'react';
import { toast } from 'sonner';
import { keepPreviousData, useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query';

import { usePagedQuery } from '@/hooks/paged-query';
import { api } from '@/lib/api';
import { ApiError } from '@/lib/api/contract';
import { IdleTimeout, withIdleTimeout } from '@/lib/api/idle';
import { withPart } from '@/lib/chat-parts';
import { pacedDraws } from '@/lib/draw-pace';
import { localTimeZone } from '@/lib/format';
import { ownMessage, type SentMessage } from '@/lib/own-message';
import { PICK_LIST } from '@/lib/pick-lists';
import { applyTurnFrame } from '@/lib/turn-blocks';
import type { BudgetAnswer, ChatFilters, ChatMessage, ChatStreamEvent, ChatThread, ChatThreadListParams, ChatThreadInput, ChatThreadPatch, MessageFeedback, SendInput, WidgetAction } from '@/lib/types/chat';
import type { ListParams } from '@/lib/types/query';
import { teamKey, useTeamInfiniteQuery, useTeamQuery } from './team-query';

/** Every chat key starts with 'chat', so one invalidation refreshes the rail, the table and the open thread. */
export const ck = {
  agents: ['chat', 'agents'] as const,
  threads: (p: unknown) => ['chat', 'threads', p] as const,
  rail: (p: unknown) => ['chat', 'rail', p] as const,
  thread: (id: string) => ['chat', 'thread', id] as const,
};

export const useChatAgents = () => useTeamQuery({ queryKey: ck.agents, queryFn: async () => (await api.chat.agents()) ?? [], meta: PICK_LIST, staleTime: 60_000 });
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
/** The person's latest chat about a document, null when there is none. Read again on each visit: a chat may be new. */
export const useDocumentChat = (documentId: string) =>
  useTeamQuery({
    queryKey: ['chat', 'about', documentId],
    queryFn: async () => (await api.chat.threads.list({ page: 1, pageSize: 1, sortBy: 'lastMessageAt', sortOrder: 'desc', filters: { documentId: [documentId], state: ['active', 'pinned'] } })).data[0] ?? null,
    gcTime: 0,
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
    ({ threadId, decision, reason, stepUpToken, approvalId }: { threadId: string; decision: 'approved' | 'rejected'; reason?: string; stepUpToken?: string; approvalId?: string }) =>
      api.reviews.decide(threadId, { decision, reason, stepUpToken, approvalId }),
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

export interface LiveTurn extends SentMessage {
  threadId: string;
  /** Messages from this id on are being replaced (edit or regenerate) and are hidden while the turn runs. */
  cutFrom?: string;
  assistant: ChatMessage;
  phase: LivePhase;
  streaming: boolean;
  /** The request failed before the server stored anything; the typed message is kept so it can be resent. */
  failed?: { message: string; input: SendInput; final?: boolean };
  /** The reply's run, from its first frame: Stop cancels it on the server. */
  runId?: string;
  /** Stop was pressed and the cancel sent; the stream ends on its own with the reply marked stopped. */
  stopping?: boolean;
  /** The send or the join that shows this turn: once another took the thread, that one's turn is not its to end. */
  by?: AbortController;
  /** The page joined this reply while it ran (opened or reloaded mid-reply) instead of sending its message. */
  rejoined?: boolean;
  /** The connection dropped: nobody knows what became of the message until the conversation can be read again. */
  lost?: boolean;
  /** The stored message offered to send again because its reply died unwritten; a run may still recover that reply. */
  unanswered?: string;
  /** Retry was pressed: the conversation is being read for what became of the first send, before anything is sent. */
  checking?: boolean;
}

let turns: Record<string, LiveTurn> = {};
/** The newest reply this tab saw to its end, by thread: a short one can finish before its thread is on screen. */
let finished: Record<string, string> = {};
const controllers: Record<string, AbortController> = {};
const listeners = new Set<() => void>();
// `turns` is always current; only the screens are told less often while text streams.
const draws = pacedDraws(() => listeners.forEach((l) => l()));
const emit = draws.now;
/** Tells the screens of a change: one that only adds to an answer already being written can wait for the next draw. */
function changed(before: LiveTurn | undefined, after: LiveTurn, ev?: ChatStreamEvent) {
  if (ev?.type === 'text' && before?.phase === 'writing' && before.assistant.content) draws.soon(after.assistant.content.length);
  else emit();
}
const subscribe = (l: () => void) => {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
};
/** `ev` is the frame behind the change, where one is. */
function patch(threadId: string, fn: (t: LiveTurn) => LiveTurn, ev?: ChatStreamEvent) {
  const t = turns[threadId];
  if (!t) return;
  const next = fn(t);
  turns = { ...turns, [threadId]: next };
  changed(t, next, ev);
}
function clear(threadId: string) {
  const { [threadId]: _, ...rest } = turns;
  turns = rest;
  emit();
}

/** The live turn after one frame of its reply, the same for a reply this page sent and one it joined part-way. */
function applyFrame(t: LiveTurn, ev: ChatStreamEvent): LiveTurn {
  if (ev.type === 'start') return { ...t, userMessage: ev.userMessage ?? t.userMessage, assistant: { ...t.assistant, id: ev.messageId }, phase: 'thinking', runId: ev.runId ?? t.runId, reply: { ...t.reply, id: ev.messageId } };
  if (ev.type === 'status') return { ...t, phase: ev.phase };
  if (ev.type === 'tool_start') return { ...t, assistant: { ...t.assistant, toolCalls: withPart(t.assistant.toolCalls, ev.call) } };
  if (ev.type === 'tool_end') return { ...t, assistant: { ...t.assistant, toolCalls: (t.assistant.toolCalls ?? []).map((c) => (c.id === ev.call.id ? ev.call : c)) } };
  if (ev.type === 'widget') return { ...t, assistant: { ...t.assistant, widgets: [...(t.assistant.widgets ?? []), ev.widget] } };
  if (ev.type === 'part') return { ...t, assistant: { ...t.assistant, parts: withPart(t.assistant.parts, ev.part) } };
  if (ev.type === 'question') return { ...t, assistant: { ...t.assistant, question: { id: ev.id, text: ev.text, choices: ev.choices, answer: ev.answer } } };
  if (ev.type === 'text') return { ...t, phase: 'writing', assistant: { ...t.assistant, content: t.assistant.content + ev.delta } };
  if (ev.type === 'replace') return { ...t, assistant: { ...t.assistant, content: ev.text } };
  if (ev.type === 'citations') return { ...t, assistant: { ...t.assistant, citations: ev.citations } };
  if (ev.type === 'mode' || ev.type === 'plan' || ev.type === 'agent_asked' || ev.type === 'handoff')
    return { ...t, assistant: { ...t.assistant, turn: applyTurnFrame(t.assistant.turn, ev, t.assistant.content.length) } };
  // The stored message carries the turn's blocks, rebuilt from the run as a reload rebuilds them.
  if (ev.type === 'done') return { ...t, assistant: { ...ev.message, turn: ev.message.turn ?? t.assistant.turn } };
  // The reply keeps the service's message and the refusal's code; the message view words the code for its reader.
  if (ev.type === 'error') return { ...t, assistant: { ...ev.partial, error: ev.message, errorCode: ev.code ?? ev.partial?.errorCode, errorKind: ev.kind, errorRetryable: ev.retryable } };
  return t;
}

// The longest a reply's stream may bring nothing, neither an event nor the server's keep-alive, before the page gives
// the connection up.
const REPLY_IDLE_MS = 120_000;
const NOT_ARRIVED = 'The connection dropped before the message arrived. Send it again.';
const NOT_WRITTEN = 'The reply stopped before anything of it was written. Send it again.';
/** Whether the thread still shows the turn of this send or join, and not one that came after it. */
const shownBy = (threadId: string, ctrl: AbortController) => turns[threadId]?.by === ctrl;

const STILL_ENDING = 'The last reply is still ending.';
const NOT_TAKEN = 'Another reply was being written when you sent it. Send it again.';
// `crypto.randomUUID` exists only on https pages; the website chat also runs on a plain http intranet.
const newRunId = () => `run_${Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('')}`;
async function run(qc: QueryClient, threadId: string, input: SendInput, cutFrom?: string) {
  controllers[threadId]?.abort();
  const ctrl = new AbortController();
  const at = new Date().toISOString();
  // A message sent again keeps what the conversation held at its first send: that send may have been stored since.
  const last = turns[threadId];
  const again = !!last?.failed && last.failed.input.content === input.content && last.failed.input.edit === input.edit && last.failed.input.regenerate === input.regenerate;
  // The page names the run, so it knows its reply even when the connection drops before the first frame.
  const reply = { runId: newRunId() };
  const sent: SentMessage = again ? { before: last.before, reply: last.reply } : { before: new Set((qc.getQueryData<ChatThread>(teamKey(ck.thread(threadId)))?.messages ?? []).map((m) => m.id)), reply };
  turns = {
    ...turns,
    [threadId]: {
      threadId,
      by: ctrl,
      cutFrom,
      ...sent,
      userMessage: input.regenerate || input.retry ? undefined : { id: input.edit ?? 'pending-user', role: 'user', content: input.content, at, attachments: input.attachments, openDocument: input.openDocument },
      assistant: { id: 'pending-assistant', role: 'assistant', content: '', at },
      phase: 'sending',
      streaming: true,
      checking: again,
    },
  };
  emit();
  if (again) {
    // The first send may have arrived after all, and its reply may be running or over: only what is missing is sent.
    const missing = await settle(qc, threadId, input, { again });
    if (!missing) return;
    input = missing;
    patch(threadId, (t) => ({ ...t, reply }));
  }
  controllers[threadId] = ctrl;
  let started = false;
  // A reply ends with `done` or `error`. A stream that stops without either dropped mid-reply (proxy, network, server).
  let ended = false;
  // The service refused the message because a reply is being written, which may be this message's own.
  let refused: string | undefined;
  try {
    for await (const ev of withIdleTimeout(api.chat.send(threadId, { ...input, timeZone: localTimeZone() }, ctrl.signal, reply.runId), REPLY_IDLE_MS)) {
      if (ev.type === 'done' || ev.type === 'error') ended = true;
      if (ev.type === 'start') started = true;
      patch(threadId, (t) => applyFrame(t, ev), ev);
      // Stop pressed before the run was named: cancel it now; a server that names no run gets the stream closed.
      if (ev.type === 'start' && turns[threadId]?.stopping) {
        if (ev.runId) cancelRun(threadId, ev.runId);
        else ctrl.abort();
      }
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
    if (e instanceof ApiError && e.code === 'run_active') refused = e.message;
    else if (e instanceof ApiError && !ctrl.signal.aborted && !started) {
      // A pressed choice that is gone or already answered is refused again however often it is sent.
      const final = !!input.answer?.choiceId && (e.code === 'choice_gone' || e.code === 'already_answered');
      patch(threadId, (t) => ({ ...t, streaming: false, failed: { message: (e as Error).message, input, final } }));
      // The server may have stored the question before failing; read it back so the thread shows it once.
      await qc.invalidateQueries({ queryKey: ['chat'] });
      return;
    }
  } finally {
    if (controllers[threadId] === ctrl) delete controllers[threadId];
  }
  if (!ended && !ctrl.signal.aborted) return void (await settle(qc, threadId, input, { refused }));
  // Another message was sent, or the stop was given up on: what the page says about that stays.
  if (!shownBy(threadId, ctrl) || !turns[threadId].streaming) return;
  await endReply(qc, threadId, ctrl, turns[threadId].reply?.id);
}

/** Records that this tab saw the reply to its end, which lets what it made open by itself. Call before the turn changes. */
function sawEnd(threadId: string, replyId: string | undefined) {
  if (replyId) finished = { ...finished, [threadId]: replyId };
}

/** The server stored the reply (finished, stopped or failed part-way): its copy is shown, then the live one dropped. */
async function endReply(qc: QueryClient, threadId: string, ctrl: AbortController, replyId: string | undefined) {
  sawEnd(threadId, replyId);
  patch(threadId, (t) => ({ ...t, streaming: false }));
  await qc.invalidateQueries({ queryKey: ['chat'] });
  if (shownBy(threadId, ctrl)) clear(threadId);
}

/** Resolves true when the browser says it is online again, false after `ms` or when the person leaves. */
const backOnline = (ms: number, signal: AbortSignal) =>
  new Promise<boolean>((resolve) => {
    const done = (back: boolean) => {
      clearTimeout(timer);
      window.removeEventListener('online', online);
      signal.removeEventListener('abort', left);
      resolve(back);
    };
    const online = () => done(true);
    const left = () => done(false);
    const timer = setTimeout(done, ms, false);
    window.addEventListener('online', online);
    signal.addEventListener('abort', left);
  });

/** The conversation as the service holds it now. */
const readThread = (qc: QueryClient, threadId: string) =>
  qc.fetchQuery({ queryKey: teamKey(ck.thread(threadId)), queryFn: () => api.chat.threads.get(threadId), staleTime: 0, retry: false, networkMode: 'always' });

/**
 * What became of a message whose connection dropped, or that was refused because a reply is being written: only the
 * stored conversation knows, so it is read, waiting for the connection as long as that takes. Stored and its reply
 * running, the reply is joined as after a reload; stored and ended, the stored copy is shown, and with no reply after
 * it (the service stopped mid-reply) it is offered again in the place of the stored one; not stored, the message
 * is offered to send again, once the reply it was refused for has ended. Asked `again` by Retry, a message with no
 * reply is not offered a second time but returned, to be sent now, unless Stop was pressed meanwhile.
 */
async function settle(qc: QueryClient, threadId: string, input: SendInput, { refused, again }: { refused?: string; again?: boolean }): Promise<SendInput | undefined> {
  const ctrl = new AbortController();
  controllers[threadId] = ctrl;
  const fail = (message: string) => patch(threadId, (t) => ({ ...t, streaming: false, lost: undefined, checking: undefined, stopping: undefined, failed: { message, input } }));
  let thread: ChatThread | undefined;
  try {
    if (!refused && !again) patch(threadId, (t) => ({ ...t, lost: true }));
    for (let tries = 0; !thread; ) {
      try {
        thread = await readThread(qc, threadId);
      } catch (e) {
        // An answer (the conversation is gone, or no longer this person's) ends the wait; anything else says nothing.
        if (e instanceof ApiError && e.status >= 400 && e.status < 500) {
          if (controllers[threadId] === ctrl) fail(e.message);
          return;
        }
        if (controllers[threadId] === ctrl) patch(threadId, (t) => ({ ...t, lost: true }));
        tries = (await backOnline(Math.min(1_000 * 2 ** tries, 15_000), ctrl.signal)) ? 0 : tries + 1;
      }
      // The person left chat, or sent another message, whose turn this one must not wipe.
      if (ctrl.signal.aborted) return void (controllers[threadId] === ctrl && clear(threadId));
    }
  } finally {
    if (controllers[threadId] === ctrl) delete controllers[threadId];
  }
  const live = turns[threadId];
  if (!live) return;
  const running = runningReply(thread);
  const last = thread.messages.at(-1);
  // The older question this message had answered again is the one left without a reply when that reply died unwritten.
  const reasked = last?.role === 'user' && live.reply?.id && live.before?.has(last.id) ? last : undefined;
  const stored = ownMessage(thread.messages, live) ?? reasked;
  const unanswered = stored?.role === 'user' && !running && last === stored;
  // This client can neither follow a run nor replace a question: the service finishes the reply, which is read then.
  if (stored && !api.chat.follow && !live.stopping && (running || unanswered)) return void (await readUntilOver(qc, threadId));
  // An answer goes with a new message only, so one sent in the place of a stored message goes as plain words.
  const resend: SendInput = stored ? { ...input, content: stored.content, regenerate: undefined, answer: undefined, edit: stored.id } : input;
  if (again && !live.stopping && (!stored || unanswered)) {
    patch(threadId, (t) => ({ ...t, lost: undefined, checking: undefined, cutFrom: stored?.id ?? t.cutFrom }));
    return resend;
  }
  if (!stored && !(refused && running)) return void fail(refused ?? NOT_ARRIVED);
  if (stored && unanswered)
    return void patch(threadId, (t) => ({ ...t, streaming: false, lost: undefined, stopping: undefined, checking: undefined, cutFrom: stored.id, unanswered: stored.id, userMessage: stored, failed: { message: NOT_WRITTEN, input: resend } }));
  // The reply was written to its end while the connection was down.
  if (!running && last?.role === 'assistant') sawEnd(threadId, last.id);
  clear(threadId);
  if (!running) return void (await qc.invalidateQueries({ queryKey: ['chat'], predicate: (q) => !q.queryKey.includes(threadId) }));
  const joined = rejoin(qc, threadId, running);
  if (stored) {
    // Stop was pressed before the page knew which run to stop.
    if (live.stopping) stopReply(threadId);
    return void (await joined);
  }
  // Another message's reply, sent from another tab: it is shown, and this message is kept until it can be sent.
  toast.error(running.stopping ? STILL_ENDING : refused!, { description: 'You can send your message again when it ends.', position: 'top-center' });
  await joined;
  // The join may have ended in words of its own (the connection dropped, the stop is not confirmed): they are kept too.
  const left = turns[threadId];
  if (left && (left.streaming || !left.rejoined)) return;
  const why = left?.assistant.pageError ? `${left.assistant.pageError.title}. ` : '';
  turns = { ...turns, [threadId]: { ...live, streaming: false, stopping: undefined, lost: undefined, checking: undefined, failed: { message: why + NOT_TAKEN, input } } };
  emit();
}

/** Reads the conversation until the reply to a message sent here is over, for a client that cannot follow its run. */
async function readUntilOver(qc: QueryClient, threadId: string) {
  const ctrl = new AbortController();
  controllers[threadId] = ctrl;
  // The question is stored: only the reply is waited for.
  patch(threadId, (t) => ({ ...t, by: ctrl, userMessage: undefined, lost: undefined, checking: undefined, runId: undefined, phase: 'thinking' }));
  let over = false;
  let replyId: string | undefined;
  for (const until = Date.now() + STOP_LIMIT_MS; !over && Date.now() < until; ) {
    const last = (await readThread(qc, threadId).catch(() => undefined))?.messages.at(-1);
    if (last?.role === 'assistant') {
      over = !last.running;
      replyId = last.id;
      if (!over && shownBy(threadId, ctrl)) patch(threadId, (t) => ({ ...t, assistant: last }));
    }
    if (!over) await pause(RECOVERY_READ_MS, ctrl.signal);
    if (ctrl.signal.aborted) break;
  }
  if (controllers[threadId] === ctrl) delete controllers[threadId];
  if (!shownBy(threadId, ctrl)) return;
  if (over) sawEnd(threadId, replyId);
  if (over || ctrl.signal.aborted) clear(threadId);
  else patch(threadId, (t) => ({ ...t, streaming: false, assistant: { ...t.assistant, running: undefined, error: DROPPED.text, pageError: DROPPED, errorRetryable: false, canRetry: false } }));
}

/** The reply streaming into a thread, if any. */
export function useLiveTurn(threadId: string | undefined) {
  return React.useSyncExternalStore(
    subscribe,
    () => (threadId ? turns[threadId] : undefined),
    () => undefined,
  );
}

/** The id of the newest reply this tab saw to its end in a thread. */
export function useFinishedReply(threadId: string) {
  return React.useSyncExternalStore(
    subscribe,
    () => finished[threadId],
    () => undefined,
  );
}

// ── A reply already running when the page opens ──
// The thread read marks the reply still being written (`running`). The page follows that run's frames from the first
// one, so the text builds as it did for the page that sent it, and shows the stored copy until the replay has caught up.

/** New connections a dropped stream gets before the page says so; a frame read starts the count again. */
const REJOIN_TRIES = 3;
const DROPPED = { title: 'The answer stopped part-way', text: 'The connection dropped before the reply finished. Reload the page to see how it ended.' };
const runningReply = (thread: ChatThread | undefined) => thread?.messages?.findLast((m) => m.role === 'assistant' && !!m.running && !!m.runId);
/** Per followed reply: closes its connection and has the thread read again, keeping the turn as it is. */
const rereads = new WeakMap<AbortController, () => void>();
const pause = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener('abort', () => (clearTimeout(timer), resolve()), { once: true });
  });

async function rejoin(qc: QueryClient, threadId: string, running: ChatMessage) {
  const follow = api.chat.follow;
  if (!follow || turns[threadId]) return;
  const ctrl = new AbortController();
  controllers[threadId] = ctrl;
  let stored = running;
  let from = { after: 0 };
  const joined = (m: ChatMessage): LiveTurn => ({ threadId, by: ctrl, assistant: { id: m.id, role: 'assistant', content: '', at: m.at }, phase: 'thinking', streaming: true, rejoined: true, runId: m.runId, stopping: m.stopping || undefined });
  let draft = joined(stored);
  // The replay starts empty: the stored text stays until the replayed text is as long, so nothing shrinks or doubles.
  // Once the stream replaces the text or ends the reply, its copy is the reply, however short.
  let rewritten = false;
  const shown = () => (rewritten || draft.assistant.content.length >= stored.content.length ? draft.assistant : stored);
  const show = (more: Partial<LiveTurn> = {}, ev?: ChatStreamEvent) => {
    draft = { ...draft, ...more };
    const before = turns[threadId];
    const next = { ...draft, assistant: shown(), stopping: before?.stopping ?? draft.stopping };
    turns = { ...turns, [threadId]: next };
    changed(before, next, ev);
  };
  show();
  if (draft.stopping) limitStop(threadId);
  // A message sent meanwhile takes the thread's turn and its controller: this reply's ending must not wipe that turn.
  const mine = () => controllers[threadId] === ctrl;
  let ended = false;
  let tries = 0;
  // A stop the run refused as ended (another run may have taken the reply over): the thread says which run to stop.
  let refused = false;
  try {
    while (!ended) {
      // One connection: closed by itself when it goes quiet, and with the reply when the person leaves chat.
      const conn = new AbortController();
      const leave = () => conn.abort();
      ctrl.signal.addEventListener('abort', leave, { once: true });
      rereads.set(ctrl, () => ((refused = true), conn.abort()));
      let read = false;
      let dropped = false;
      try {
        if (!refused)
          for await (const ev of withIdleTimeout(follow(threadId, draft.runId!, from, conn.signal), REPLY_IDLE_MS)) {
            read = true;
            tries = 0;
            // The question is in the thread already; only the reply is live.
            draft = { ...applyFrame(draft, ev), userMessage: undefined };
            if (ev.type === 'done' || ev.type === 'error') ended = true;
            rewritten ||= ended || ev.type === 'replace';
            show({}, ev);
          }
      } catch (e) {
        if (e instanceof IdleTimeout) conn.abort();
        else if (!refused) dropped = true;
      } finally {
        ctrl.signal.removeEventListener('abort', leave);
      }
      if (ctrl.signal.aborted) return mine() ? clear(threadId) : undefined;
      if (ended) break;
      if (dropped && !navigator.onLine) {
        // Offline is not a failed try: the page waits for the connection as long as that takes.
        show({ lost: true });
        await backOnline(15_000, ctrl.signal);
        if (ctrl.signal.aborted) return mine() ? clear(threadId) : undefined;
        show({ lost: !navigator.onLine || undefined });
        continue;
      }
      if (dropped) {
        if (tries >= REJOIN_TRIES) {
          // Nobody typed anything here, so there is nothing to send or run again: the text so far stays, with why.
          draft = { ...draft, assistant: { ...shown(), running: undefined, error: DROPPED.text, pageError: DROPPED, errorRetryable: false, canRetry: false } };
          stored = draft.assistant;
          return show({ streaming: false });
        }
        tries += 1;
        await pause(1_000 * 2 ** (tries - 1), ctrl.signal);
        if (ctrl.signal.aborted) return mine() ? clear(threadId) : undefined;
        continue;
      }
      // Closed with no last frame, or quiet: that says nothing about the reply, so the thread is read again.
      const again = refused;
      refused = false;
      await qc.invalidateQueries({ queryKey: ['chat'] });
      // The person left during the read: no further connection opens for them.
      if (ctrl.signal.aborted) return mine() ? clear(threadId) : undefined;
      const thread = qc.getQueryData<ChatThread>(teamKey(ck.thread(threadId)));
      const now = runningReply(thread);
      if (!now) {
        // The followed reply was stored as ended although its last frame never came.
        const last = thread?.messages?.at(-1);
        if (last?.role === 'assistant' && last.id === draft.assistant.id && !last.running) sawEnd(threadId, last.id);
        return mine() ? clear(threadId) : undefined;
      }
      const stopping = turns[threadId]?.stopping;
      const moved = now.runId !== draft.runId;
      if (moved) {
        // Another run took the reply over: it is followed from its own first frame.
        stored = now;
        rewritten = false;
        from = { after: 0 };
        draft = { ...joined(now), stopping: stopping || now.stopping || undefined };
        show();
        if (draft.stopping && !stopping) limitStop(threadId);
      } else if (!read || again) {
        await pause(1_000, ctrl.signal);
        if (ctrl.signal.aborted) return mine() ? clear(threadId) : undefined;
      }
      // Stop was pressed on a run that died or refused it: the run the thread names is stopped, unless it already is.
      if (stopping && !now.stopping && now.runId && (moved || again)) cancelRun(threadId, now.runId);
    }
  } finally {
    if (controllers[threadId] === ctrl) delete controllers[threadId];
  }
  show();
  await endReply(qc, threadId, ctrl, draft.assistant.id);
}

/**
 * A reply whose process died reads as ended until a run takes it over, which the service does within about half a
 * minute, so a conversation that ends in a question without a reply or in a cut-off one is read again for that long.
 */
const RECOVERY_READ_MS = 5_000;
const RECOVERY_READS = 8;

/** Follows the reply still being written in a thread this page did not send it from: opened or reloaded mid-reply. */
export function useRejoinReply(threadId: string | undefined) {
  const qc = useQueryClient();
  const thread = useChatThread(threadId).data;
  const running = runningReply(thread);
  const live = useLiveTurn(threadId);
  const last = thread?.messages?.at(-1);
  const cutOff = !!last && !running && !live?.streaming && (last.role === 'user' || !!last.stopped);
  React.useEffect(() => {
    if (!threadId || !cutOff) return;
    let reads = 0;
    const timer = setInterval(() => {
      reads += 1;
      if (reads >= RECOVERY_READS) clearInterval(timer);
      void qc.invalidateQueries({ queryKey: teamKey(ck.thread(threadId)) });
    }, RECOVERY_READ_MS);
    return () => clearInterval(timer);
  }, [qc, threadId, cutOff, last?.id]);
  // The reply was recovered: it is shown, and its question is no longer offered to send again.
  const recovered = !!live?.unanswered && !!last && last.id !== live.unanswered;
  React.useEffect(() => {
    if (threadId && recovered) clear(threadId);
  }, [threadId, recovered]);
  React.useEffect(() => {
    if (threadId && running && !live) void rejoin(qc, threadId, running);
  }, [qc, threadId, running, live]);
}

const streamingIds = () => Object.values(turns).filter((t) => t.streaming).map((t) => t.threadId).join(',');
/** Threads with a reply in flight, for the rail's activity dots. */
export function useStreamingThreadIds() {
  const ids = React.useSyncExternalStore(subscribe, streamingIds, () => '');
  return React.useMemo(() => new Set(ids ? ids.split(',') : []), [ids]);
}

/**
 * Asks the server to cancel the reply's run. When the run already ended (409) the stream is closed; a reply this page
 * joined keeps its stop and reads the thread again, since another run may have taken it over. Any other failure is told
 * to the person. The page says Stopping until the run ends: until then the service takes no new message in the chat.
 */
function cancelRun(threadId: string, runId: string) {
  api.chat.stop(threadId, runId).catch((e: unknown) => {
    // Answered late: the thread shows another reply by now, which this stop did not ask to end.
    if (turns[threadId]?.runId !== runId) return;
    if (e instanceof ApiError && (e.status === 409 || e.status === 501)) {
      const ctrl = controllers[threadId];
      const reread = ctrl && rereads.get(ctrl);
      // The run already ended (409), or this client can cancel none (501, the website chat): the stream is closed here.
      return reread ? reread() : ctrl?.abort();
    }
    // The stop did not reach the run, which goes on: say so and let the person press Stop again.
    // At the top: in its usual corner the message covers the Stop button it asks for.
    toast.error('The reply could not be stopped. Try again.', { position: 'top-center' });
    patch(threadId, (t) => ({ ...t, stopping: false }));
  });
}

/** The longest the page waits for a stopped reply to end: half a minute more than the service lets a reply take. */
const STOP_LIMIT_MS = 150_000;
const NOT_CONFIRMED = { title: 'Stop is not confirmed', text: 'The reply has not confirmed that it stopped. Reload the page to see how it ended.' };
const stopLimits: Record<string, ReturnType<typeof setTimeout>> = {};
/**
 * Ends the wait for a stop nobody confirms, whatever the page is waiting on: a stream that brings only keep-alives, a
 * dropped connection, or a conversation that cannot be read.
 */
function limitStop(threadId: string) {
  clearTimeout(stopLimits[threadId]);
  stopLimits[threadId] = setTimeout(() => {
    if (!turns[threadId]?.streaming || !turns[threadId].stopping) return;
    const ctrl = controllers[threadId];
    // Given up first, so the wait that is closed here does not clear what the page says.
    delete controllers[threadId];
    patch(threadId, (t) => ({ ...t, streaming: false, stopping: undefined, lost: undefined, assistant: { ...t.assistant, running: undefined, error: NOT_CONFIRMED.text, pageError: NOT_CONFIRMED, errorRetryable: false, canRetry: false } }));
    ctrl?.abort();
  }, STOP_LIMIT_MS);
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
  limitStop(threadId);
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
