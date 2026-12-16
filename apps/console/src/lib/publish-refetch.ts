import type { QueryClient, QueryKey } from '@tanstack/react-query';

/**
 * The agent's publish check and preview sit under the 'agent' root with the version and team in the key. Once a
 * version is published the service refuses both with 422 `already_published`, so reading them again while the dialog
 * is still open draws a failure under a publish that worked. A save leaves them to the usual invalidation, which
 * is why only a publish takes them out.
 */
const isPublishRead = (key: QueryKey) => key[0] === 'agent' && (key[2] === 'publish-check' || key[2] === 'publish-preview');

/** Reads again everything a publish changes, except the checks the publish itself has just answered. */
export function invalidateAfterPublish(qc: QueryClient, roots: string[]): Promise<unknown> {
  return Promise.all(roots.map((r) => qc.invalidateQueries({ queryKey: [r], predicate: (q) => !isPublishRead(q.queryKey) })));
}
