import type { ChatConnectors, ChatOverridesPatch, ThreadSettings } from '@/lib/types/chat';

/**
 * A chat thread's settings within its agent's limits. The server refuses an override outside the limits with 422
 * naming the field (`ApiError.details.field`). A message's files are uploaded through Files (`chat_attachment`).
 */
export interface ChatSettingsApi {
  /** How many files the console offers for one message: the number the server is set to, or 50. */
  messageLimits(): Promise<{ filesPerMessage: number }>;
  get(threadId: string): Promise<ThreadSettings>;
  /** Merges into the thread's overrides (null clears a field, a missing one is kept); every later message starts from them. */
  save(threadId: string, patch: ChatOverridesPatch): Promise<ThreadSettings>;
  /** A new chat's connectors before it exists (Chat's home): the agent's, every one on; the team's default when none is named. */
  newChatConnectors(agentId?: string): Promise<ChatConnectors>;
  /** The connectors this chat may use, for the composer's picker. */
  connectors(threadId: string): Promise<ChatConnectors>;
  /** Leaves these apps out of this chat (the whole set); it only narrows what the agent holds. */
  /** The apps this chat leaves out and, when given, the account each app uses in it (app id to account name). */
  setConnectors(threadId: string, off: string[], accounts?: Record<string, string>): Promise<ChatConnectors>;
}
