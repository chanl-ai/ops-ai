/** Said over chunks that were found but do not answer the question, when no answer was written from them. */
export const WEAK_MATCHES = 'None of these chunks clearly answers the question. An agent that finds them is told they are weak matches.';

/** Why a search answered with the base's no-answer message, and what to do: nothing reached the floors, or passages did
 * but none of them supported an answer. The Playground says which, so a declined question that has passages below it is
 * not described as having found nothing. */
export function noAnswerReason(pieceCount: number): string {
  return pieceCount > 0
    ? 'The chunks found did not support an answer, so it says its no-answer message. Add a document that covers the question, or ask it another way.'
    : 'Nothing in this base matched the question closely enough, so it says its no-answer message. Add documents that cover the question, or let weaker matches through in Settings.';
}
