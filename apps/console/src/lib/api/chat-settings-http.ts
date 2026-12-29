import type { ChatSettingsApi } from './chat-settings-contract';

type Get = <T>(path: string) => Promise<T>;
type Send = <T>(method: string, path: string, body?: unknown) => Promise<T>;

/** A conversation's settings and connectors on the thread routes, and New chat's on the chat targets. */
export function createChatSettingsHttp(get: Get, send: Send): ChatSettingsApi {
  return {
    messageLimits: () => get('/v1/chat-targets/limits'),
    get: (threadId) => get(`/v1/threads/${encodeURIComponent(threadId)}/settings`),
    save: (threadId, patch) => send('PATCH', `/v1/threads/${encodeURIComponent(threadId)}/settings`, patch),
    newChatConnectors: (agentId) => get(agentId ? `/v1/chat-targets/connectors?agentId=${encodeURIComponent(agentId)}` : '/v1/chat-targets/connectors'),
    connectors: (threadId) => get(`/v1/threads/${encodeURIComponent(threadId)}/connectors`),
    setConnectors: (threadId, off, accounts) => send('PUT', `/v1/threads/${encodeURIComponent(threadId)}/connectors`, { off, ...(accounts ? { accounts } : {}) }),
  };
}
