import type { BulkResult } from '@/lib/types/domain';
import type { OptionsPage, OptionsParams } from '@/lib/types/query';
import type {
  BudgetAnswer,
  ChatAgent,
  ChatStreamEvent,
  ChatThread,
  ChatThreadInput,
  ChatThreadList,
  ChatThreadListParams,
  ChatThreadPatch,
  ChatWidget,
  MessageFeedback,
  SendInput,
  TeamDefaultAgent,
  WidgetAction,
} from '@/lib/types/chat';

import type { ChatSettingsApi } from './chat-settings-contract';
import type { MemoriesApi } from './memories-contract';

/**
 * Chat with agents inside the platform. Replies run through the same agent version, tool gateway and review
 * gates as a workflow run; widgets are MCP App results the reply carries.
 */
export interface ChatApi {
  /** Live agents the current user may chat with. */
  agents(): Promise<ChatAgent[]>;
  /** The same agents as an `/options` source, searched on name and role and paged on the server: the composer's `@` list. */
  agentOptions(p: OptionsParams): Promise<OptionsPage>;
  /** The agent the team's new chats start on; `set` is a team admin's (403 otherwise). */
  defaultAgent: {
    get(): Promise<TeamDefaultAgent>;
    set(agentId: string): Promise<TeamDefaultAgent>;
  };
  /** A thread's settings within its agent's limits, and message attachments. */
  settings: ChatSettingsApi;
  /** What agents remember about the caller, which they correct, forget and export. */
  memories: MemoriesApi;
  threads: {
    list(params: ChatThreadListParams): Promise<ChatThreadList>;
    get(id: string): Promise<ChatThread>;
    create(input: ChatThreadInput): Promise<ChatThread>;
    update(id: string, patch: ChatThreadPatch): Promise<ChatThread>;
    remove(id: string): Promise<void>;
    bulkUpdate(ids: string[], patch: Pick<ChatThreadPatch, 'pinned' | 'archived'>): Promise<BulkResult>;
    bulkRemove(ids: string[]): Promise<BulkResult>;
  };
  /**
   * Sends a message and streams the reply. The server stores both messages; aborting the signal keeps the
   * text so far as a stopped reply. A null is the server's keep-alive: no event, but the connection is alive. `runId` names
   * the reply's run; a client that cannot name runs (the website chat) ignores it.
   */
  send(threadId: string, input: SendInput, signal: AbortSignal, runId: string): AsyncIterable<ChatStreamEvent | null>;
  /**
   * The frames of a reply that is already running, after the frame numbered `from.after`, until the stream ends;
   * `from.after` moves on with each frame read, so the next call goes on from there. A stream that ends with neither
   * `done` nor `error` says nothing about the reply: read the thread again. Absent where no reply outlives its page.
   */
  follow?(threadId: string, runId: string, from: { after: number }, signal?: AbortSignal): AsyncIterable<ChatStreamEvent | null>;
  feedback(threadId: string, messageId: string, feedback: MessageFeedback | null): Promise<void>;
  /** Stops a reply's run on the server: no further model or tool call starts, and the reply ends as stopped with the
   * text so far. 409 `run_finished` once the run has ended. */
  stop(threadId: string, runId: string): Promise<void>;
  /** Approve, reject or submit a widget. Approvals decide the linked review through the review flow. */
  widgetAction(threadId: string, messageId: string, widgetId: string, action: WidgetAction): Promise<ChatWidget>;
  /** Answers a spent conversation budget; the paused turn runs and the conversation comes back with its reply.
   * 403 for anyone but the owner (continue) or a team admin (raise). */
  budget(threadId: string, answer: BudgetAnswer): Promise<ChatThread>;
}
