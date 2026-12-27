import type { ChatMessage } from './types/chat.ts';

/** What a page knows of the message it sent, to tell its stored copy from others with the same words. */
export interface SentMessage {
  userMessage?: ChatMessage;
  /** The ids the conversation held when it was sent. */
  before?: ReadonlySet<string>;
  /** Its reply: the run the page named when it sent, and the message the service named in its first frame. */
  reply?: { runId?: string; id?: string };
}

/**
 * The stored copy of what a page sent: its question, or the reply when the service stored none, having answered an
 * older question again (a regenerate, Think harder). An older message with the same words is not it.
 */
export function ownMessage(stored: ChatMessage[] | undefined, { userMessage: asked, before, reply }: SentMessage): ChatMessage | undefined {
  const added = (stored ?? []).filter((m) => !before?.has(m.id));
  const question = asked && added.find((m) => m.role === 'user' && m.content === asked.content);
  const named = stored?.find((m) => m.role === 'assistant' && ((!!reply?.id && m.id === reply.id) || (!!reply?.runId && m.runId === reply.runId)));
  return question ?? named ?? (asked ? undefined : added.find((m) => m.role === 'assistant'));
}
