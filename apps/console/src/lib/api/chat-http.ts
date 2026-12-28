import type { ChatStreamEvent, ChatThread, WidgetAction } from '@/lib/types/chat';
import type { components } from '../../../../../sdk/typescript/src/generated/agents';
import type { ListParams } from '@/lib/types/query';

import type { ChatApi } from './chat-contract';
import { createChatSettingsHttp } from './chat-settings-http';
import { ApiError, SOMEONE_ELSES } from './contract';
import { optionsQs } from './options';
import { createMemoriesHttp } from './memories-http';
import { fetchWithIdentity } from './request-identity';
import { readSse } from './sse';

type Get = <T>(path: string) => Promise<T>;
type Send = <T>(method: string, path: string, body?: unknown) => Promise<T>;

/** The thread stream's envelope for a conversation's reply, as the API description declares it. */
type ChatFrame = components['schemas']['ChatFrame'];

/**
 * A conversation's reply from the thread stream: each `chat.<type>` envelope's frame, once. `seen` holds the log rows
 * already yielded, so a replay of the same run id after a dropped stream repeats none of them. A keep-alive is null.
 */
async function* chatFrames(res: Response, seen: { has(seq: number): boolean; add(seq: number): unknown }): AsyncIterable<ChatStreamEvent | null> {
  for await (const e of readSse(res) as AsyncIterable<unknown>) {
    if (e === null) {
      yield null;
      continue;
    }
    const env = e as Partial<ChatFrame>;
    if (typeof env.event !== 'string' || !env.event.startsWith('chat.') || !env.data || typeof env.seq !== 'number') continue;
    if (seen.has(env.seq)) continue;
    seen.add(env.seq);
    yield env.data as unknown as ChatStreamEvent;
  }
}

const t = (id: string) => `/v1/threads/${encodeURIComponent(id)}`;

/** A card's button as the decision of the task it holds (POST /reviews/{threadId}/decision). */
function decisionOf(action: Exclude<WidgetAction, { type: 'submit' }>): Record<string, unknown> {
  if (action.type === 'approve') {
    return { decision: 'approved', approvalId: action.approvalId, ...(action.forChat ? { forChat: true } : {}), ...(action.stepUpToken ? { stepUpToken: action.stepUpToken } : {}) };
  }
  return { decision: 'rejected', approvalId: action.approvalId, reason: action.reason };
}

/**
 * The documented thread routes for chat: a conversation is a thread started with `chat`, a reply is a `message` (or a
 * budget `resume`) on POST /v1/threads/{id}/runs/stream, read as `chat.<type>` envelopes, and a card is decided as the
 * task it holds.
 */
export function createChatHttp(get: Get, send: Send, qs: (p: ListParams) => string, baseUrl: string): ChatApi {
  const stream = async (threadId: string, body: unknown, signal?: AbortSignal, path = '/runs/stream') => {
    const res = await fetchWithIdentity(`${baseUrl}${t(threadId)}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify(body),
      signal,
    });
    if (!res.ok) {
      const err = await res.json().catch(() => null);
      throw new ApiError(err?.error?.message ?? res.statusText, res.status, undefined, err?.error?.code);
    }
    return res;
  };
  const read = async (id: string): Promise<ChatThread> => {
    const th = await get<ChatThread | { id: string; readable: false; teamId?: string; teamName?: string }>(t(id));
    if ('readable' in th && th.readable === false) {
      // The reader's own conversation in another of their teams: refused as another team's record, so the page
      // offers to switch to it. A teammate's conversation is refused with its own code, so the page says whose it is.
      if (th.teamId) throw new ApiError('This conversation is in another of your teams.', 403, { id: th.teamId, name: th.teamName ?? th.teamId }, 'team_forbidden');
      throw new ApiError('This conversation is someone else’s.', 403, undefined, SOMEONE_ELSES);
    }
    return th as ChatThread;
  };
  return {
    agents: () => get('/v1/chat-targets'),
    agentOptions: (p) => get(`/v1/chat-targets/options?${optionsQs(p)}`),
    defaultAgent: {
      get: () => get('/v1/default-agent'),
      set: (agentId) => send('PUT', '/v1/default-agent', { agentId }),
    },
    settings: createChatSettingsHttp(get, send),
    memories: createMemoriesHttp(get, send),
    threads: {
      list: ({ recent, ...p }) => get(`/v1/threads?conversation=true&${qs(p)}${recent === undefined ? '' : `&recent=${recent}`}`),
      get: read,
      create: (i) => send('POST', '/v1/threads', { chat: i }),
      update: (id, patch) => send('PATCH', t(id), patch),
      remove: (id) => send('DELETE', t(id)),
      bulkUpdate: (ids, patch) => send('POST', '/v1/threads/bulk-update', { ids, patch }),
      bulkRemove: (ids) => send('POST', '/v1/threads/bulk-delete', { ids }),
    },
    async *send(threadId, input, signal, runId) {
      // The caller names the run, so a stream that drops reattaches (threads_reattach) after the last frame it read.
      const seen = new Set<number>();
      try {
        yield* chatFrames(
          input.retry
            ? await stream(threadId, { runId }, signal, `/messages/${encodeURIComponent(input.retry)}/retry`)
            : await stream(threadId, { runId, message: input }, signal),
          seen,
        );
      } catch (err) {
        if (signal?.aborted || !(err instanceof TypeError) || !seen.size) throw err;
        const after = Math.max(...seen);
        const res = await fetchWithIdentity(`${baseUrl}${t(threadId)}/runs/${runId}/events?after=${after}&follow=true`, { headers: { Accept: 'text/event-stream' }, signal });
        if (!res.ok) throw err;
        yield* chatFrames(res, seen);
      }
    },
    async *follow(threadId, runId, from, signal) {
      const res = await fetchWithIdentity(`${baseUrl}${t(threadId)}/runs/${encodeURIComponent(runId)}/events?after=${from.after}&follow=true`, { headers: { Accept: 'text/event-stream' }, signal });
      if (!res.ok) throw new ApiError('The reply can no longer be followed.', res.status);
      // Frames are numbered upwards, so one at or before the last one read is a repeat.
      yield* chatFrames(res, { has: (seq) => seq <= from.after, add: (seq) => (from.after = seq) });
    },
    stop: (threadId, runId) => send('POST', `${t(threadId)}/runs/${encodeURIComponent(runId)}/cancel`),
    feedback: (threadId, messageId, feedback) => send('PATCH', `${t(threadId)}/messages/${encodeURIComponent(messageId)}`, { feedback }),
    async widgetAction(threadId, messageId, widgetId, action) {
      // A question card is answered on its own route: nothing waits on a run, so it is no decision.
      if (action.type === 'submit') return send('POST', `/v1/chat/threads/${encodeURIComponent(threadId)}/messages/${encodeURIComponent(messageId)}/widgets/${encodeURIComponent(widgetId)}/actions`, action);
      await send('POST', `/reviews/${encodeURIComponent(threadId)}/decision`, decisionOf(action));
      // The card as this reader now sees it, from the conversation as stored.
      for (const m of (await read(threadId)).messages ?? []) for (const w of m.widgets ?? []) if (w.id === widgetId) return w;
      throw new ApiError('The card is no longer in this conversation.', 404);
    },
    async budget(threadId, answer) {
      const caps = answer.action === 'raise' ? { maxCalls: answer.maxCalls, maxCost: answer.maxCost } : undefined;
      const seen = new Set<number>();
      // The paused turn runs on the turn route; the conversation comes back once its reply is stored.
      const resume = { decision: 'approved', ...(caps ? { budget: caps } : {}), ...(answer.pauseId ? { pauseId: answer.pauseId } : {}) };
      for await (const _frame of chatFrames(await stream(threadId, { resume }), seen)) void _frame;
      return read(threadId);
    },
  };
}
