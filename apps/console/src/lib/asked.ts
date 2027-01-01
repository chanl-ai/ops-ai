import type { ChatMessage } from './types/chat.ts';

/** How an answer to an agent's question was once sent: who answered, the values, a full stop. */
const ANSWERED_BY = /^Answered by [^:\n]+: /;
const bare = (line: string) => line.replace(ANSWERED_BY, '').replace(/\.$/, '');

/**
 * A person's message as their bubble shows it. A stored answer to the question card above it drops who answered;
 * anything else, a typed message that begins the same way too, stays whole.
 */
export function answerOnly(content: string, before?: Pick<ChatMessage, 'widgets'>): string {
  if (!ANSWERED_BY.test(content)) return content;
  const answers = before?.widgets?.some((w) => w.kind === 'form' && w.tool === 'ask_person' && w.state === 'submitted' && !!w.result && bare(w.result) === bare(content));
  return answers ? bare(content) : content;
}
