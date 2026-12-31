import type { QueryClient, QueryKey } from '@tanstack/react-query';

/**
 * Puts what a save's answer said into the item held for its screen. A read already on its way left before the save, so
 * it is dropped: landing later it would bring the replaced title or header back.
 */
export function keepSaid(qc: QueryClient, queryKey: QueryKey, said: object): void {
  const put = () => void qc.setQueryData<object>(queryKey, (held) => held && { ...held, ...said });
  put();
  // Cancelling puts back what was held before that read, so what was said goes in once more after it.
  void qc.cancelQueries({ queryKey, exact: true }).then(put);
}
