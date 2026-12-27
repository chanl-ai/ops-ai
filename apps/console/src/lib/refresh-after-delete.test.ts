import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { QueryClient, QueryObserver } from '@tanstack/react-query';

// Read through a variable so the type check does not need the module before it exists.
const MODULE = './refresh-after-delete.ts';
type Refresh = (client: QueryClient, roots: string[], gone: readonly unknown[]) => Promise<void>;

test('after a delete the deleted record is not asked again, the lists are, and its entries go with their screen', async () => {
  const { refreshAfterDelete } = (await import(MODULE)) as { refreshAfterDelete: Refresh };
  const client = new QueryClient();
  const asked: string[] = [];
  const screen = async (name: string, queryKey: unknown[]) => {
    const observer = new QueryObserver(client, { queryKey, queryFn: async () => (asked.push(name), name) });
    const leave = observer.subscribe(() => {});
    await client.ensureQueryData({ queryKey });
    // What useQuery does on every render of a mounted screen.
    const rerender = () => observer.setOptions({ queryKey, queryFn: async () => (asked.push(name), name) });
    return Object.assign(leave, { rerender });
  };
  const leaveRecord = await screen('source', ['knowledge', 'source', 's1', { team: 't' }]);
  const leaveEstimate = await screen('estimate', ['knowledge', 'source', 's1', 'ai-estimate', { team: 't' }]);
  const leaveList = await screen('list', ['knowledge', 'sources', {}, { team: 't' }]);
  asked.length = 0;

  await refreshAfterDelete(client, ['knowledge'], ['knowledge', 'source', 's1']);
  leaveRecord.rerender();
  leaveEstimate.rerender();
  await new Promise((done) => setTimeout(done, 10));
  assert.deepEqual(asked, ['list']);

  leaveRecord();
  leaveEstimate();
  await new Promise((done) => setTimeout(done, 10));
  assert.equal(client.getQueryCache().findAll({ queryKey: ['knowledge', 'source', 's1'] }).length, 0);
  leaveList();
  client.clear();

  // Each delete of a knowledge record names what it removed.
  const hooks = readFileSync(new URL('../hooks/knowledge-queries.ts', import.meta.url), 'utf8');
  for (const [hook, key] of [['useDeleteKb', 'kk.kb'], ['useDeleteSource', 'kk.source'], ['useDeleteItem', 'kk.item']]) {
    assert.match(hooks, new RegExp(`${hook} = \\(\\) => useDelete\\([^\\n]*${key.replace('.', '\\.')}`), hook);
  }
});
