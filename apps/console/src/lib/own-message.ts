import type { ChatMessage } from './types/chat.ts';

/**
 * The stored copy of what a page sent (its question, or the reply to a regenerate): the message that says the same and
 * that the conversation did not hold `before` the send. An older message with the same words is not it.
 */
export function ownMessage(stored: ChatMessage[] | undefined, sent: { userMessage?: ChatMessage; before?: ReadonlySet<string> }): ChatMessage | undefined {
  const asked = sent.userMessage;
  return stored?.find((m) => !sent.before?.has(m.id) && (asked ? m.role === 'user' && m.content === asked.content : m.role === 'assistant'));
}
