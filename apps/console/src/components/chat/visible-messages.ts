import type { LiveTurn } from '../../hooks/chat-queries.ts';
import type { ChatMessage, ChatThread } from '../../lib/types/chat.ts';

/** Thread history with an in-flight turn spliced in: messages being replaced are hidden, the live ones appended. */
export function visibleMessages(thread: ChatThread | undefined, live: LiveTurn | undefined): ChatMessage[] {
  const base = thread?.messages ?? [];
  if (!live) return base;
  const cut = live.cutFrom ? base.findIndex((m) => m.id === live.cutFrom) : -1;
  const kept = (cut >= 0 ? base.slice(0, cut) : base).filter((m) => m.id !== live.userMessage?.id && m.id !== live.assistant.id);
  // A send that failed after the server stored the question: the stored copy is the one shown.
  const storedAlready = live.failed && live.userMessage && kept.at(-1)?.role === 'user' && kept.at(-1)?.content === live.userMessage.content;
  return [...kept, ...(live.userMessage && !storedAlready ? [live.userMessage] : []), ...(live.failed ? [] : [live.assistant])];
}
