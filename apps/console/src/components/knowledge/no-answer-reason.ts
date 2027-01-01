/** Said over chunks that were found but do not answer the question, when no answer was written from them. */
export const WEAK_MATCHES = 'None of these chunks clearly answers the question. An agent that finds them is told they are weak matches.';

/** Why a search answered with the base's no-answer message, and what to do: nothing reached the floors, passages did but
 * none of them supported an answer, or one was written that named none of them (`skipped` is `not_cited`). The Playground says which, so a declined question that has passages below it is
 * not described as having found nothing. */
export function noAnswerReason(pieceCount: number, skipped?: string | null): string {
  if (skipped === 'not_cited') return 'An answer was written, but it named none of the chunks it came from. Ask again, or read them below.';
  return pieceCount > 0
    ? 'The chunks found did not support an answer. Add a document that covers the question, or ask it another way.'
    : 'Nothing in this base matched the question closely enough. Add a document that covers it, or let weaker matches through in Settings.';
}
