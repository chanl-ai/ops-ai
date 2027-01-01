import type { ChatMessage } from './types/chat.ts';

/** The question, approval or budget card the newest message holds for a person to answer, by its id. */
export function waitingOn(messages: ChatMessage[]): string | undefined {
  const m = messages.at(-1);
  if (!m || m.role !== 'assistant') return undefined;
  if (m.question && !m.question.answer) return m.question.id;
  if (m.budget?.state === 'waiting') return `budget-${m.id}`;
  return m.widgets?.findLast((w) => (w.kind === 'form' && w.state === 'open') || (w.kind === 'approval' && (w.state === 'pending' || w.state === 'awaiting_second')))?.id;
}
