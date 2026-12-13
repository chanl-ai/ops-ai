import assert from 'node:assert/strict';
import { test } from 'node:test';

import { QueryClient, QueryObserver } from '@tanstack/react-query';

import { invalidateAfterPublish } from './publish-refetch.ts';

const tick = () => new Promise<void>((r) => setTimeout(r, 0));

// The publish dialog and the agent page both read the publish check and preview under one key each. After a publish
// the service answers 422 `already_published` to both, so refetching them drew "Couldn't check the brief just now"
// in the dialog before it closed. The agent itself still has to be read again.
test('after a publish the agent is read again and the open dialog is not asked to check or preview it', async () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const asked: Record<string, number> = { agent: 0, check: 0, preview: 0, list: 0 };
  const reads = (name: string, key: unknown[]) =>
    new QueryObserver(qc, {
      queryKey: key,
      staleTime: 0,
      queryFn: () => {
        asked[name] += 1;
        return Promise.resolve(name);
      },
    }).subscribe(() => {});
  const team = { team: 'tm_a' };
  const stops = [
    reads('agent', ['agent', 'ag_1', team]),
    reads('check', ['agent', 'ag_1', 'publish-check', 3, team]),
    reads('preview', ['agent', 'ag_1', 'publish-preview', 3, team]),
    reads('list', ['agents', team]),
  ];
  await tick();
  assert.deepEqual(asked, { agent: 1, check: 1, preview: 1, list: 1 }, 'each is read once when it opens');

  await invalidateAfterPublish(qc, ['agents', 'agent', 'reviews']);

  assert.deepEqual(asked, { agent: 2, check: 1, preview: 1, list: 2 }, 'the agent and its list are read again; the check and preview are not');
  stops.forEach((stop) => stop());
});
