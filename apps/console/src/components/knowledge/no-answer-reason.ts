/** Why a search answered with the base's no-answer message: nothing reached the floors, or pieces did but none of them
 * supported an answer. The Playground says which, so a declined question that has pieces below it is not described as
 * having found nothing. */
export function noAnswerReason(pieceCount: number): string {
  return pieceCount > 0
    ? 'The pieces found did not support an answer, so it says its no-answer message'
    : 'Nothing passed the base’s floors, so it says its no-answer message';
}
