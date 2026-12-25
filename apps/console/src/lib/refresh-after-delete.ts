import { partialMatchKey, type QueryClient, type QueryKey } from '@tanstack/react-query';

/**
 * After a delete, reads everything under `roots` again except the deleted record's own queries (`gone` and the keys
 * under it), which would answer 404. A screen still showing the record keeps what it has until it leaves, and each
 * entry is removed once nothing watches it: removed while watched, the screen's next render would ask for it again.
 */
export async function refreshAfterDelete(client: QueryClient, roots: string[], gone: QueryKey): Promise<void> {
  const cache = client.getQueryCache();
  await client.cancelQueries({ queryKey: gone });
  const drop = () => {
    for (const query of cache.findAll({ queryKey: gone })) if (!query.getObserversCount()) cache.remove(query);
    return cache.findAll({ queryKey: gone }).length === 0;
  };
  if (!drop()) {
    const stop = cache.subscribe((event) => {
      if (event.type === 'observerRemoved' && drop()) stop();
    });
  }
  await Promise.all(roots.map((root) => client.invalidateQueries({ queryKey: [root], predicate: (query) => !partialMatchKey(query.queryKey, gone) })));
}
