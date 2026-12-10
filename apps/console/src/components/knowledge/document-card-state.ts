/** Which of its four faces the document card draws, from the card query: a failed load is its own state, not an absent card. */
export function cardState(q: { isPending: boolean; isError: boolean; data?: { status: string } }): 'loading' | 'error' | 'none' | 'done' | 'empty' {
  if (q.isPending) return 'loading';
  if (q.isError) return 'error';
  if (!q.data) return 'empty';
  return q.data.status === 'none' ? 'none' : 'done';
}
