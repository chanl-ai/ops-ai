import assert from 'node:assert/strict';
import { test } from 'node:test';

import { QueryClient } from '@tanstack/react-query';

import { KEEPS_LISTS, listsExpireAfterWrites, PICK_LIST } from './pick-lists.ts';

const KEY = ['workflows', 'list'];
type Rows = string[];

/** A client whose list is already read, with `write` sending one write through it. */
function opened() {
  const client = new QueryClient({ mutationCache: listsExpireAfterWrites() });
  const read = (queryFn: () => Promise<Rows>) => client.fetchQuery({ queryKey: KEY, queryFn, meta: PICK_LIST, staleTime: 0 });
  const write = (options: { meta?: Record<string, unknown>; onSuccess?: () => unknown }) =>
    client.getMutationCache().build(client, { mutationFn: async () => 'made', ...options }).execute(undefined);
  const outOfDate = () => client.getQueryState(KEY)?.isInvalidated;
  return { client, read, write, outOfDate };
}

test('a list read that was in flight while a write settled is still out of date once it answers', async () => {
  const { client, read, write, outOfDate } = opened();
  await read(async () => ['old']);
  let answer: (rows: Rows) => void = () => undefined;
  const late = read(() => new Promise((resolve) => (answer = resolve)));
  await write({});
  answer(['old']);
  await late;
  await Promise.resolve();
  assert.equal(outOfDate(), true);
  client.clear();
});

test('a write that refetches a list itself leaves that list good', async () => {
  const { client, read, write, outOfDate } = opened();
  await read(async () => ['old']);
  let own: Promise<Rows> | undefined;
  await write({ onSuccess: () => void (own = read(async () => ['old', 'new'])) });
  await own;
  await Promise.resolve();
  assert.deepEqual([client.getQueryData(KEY), outOfDate()], [['old', 'new'], false]);
  client.clear();
});

test('reading a notification keeps the lists; any other write does not', async () => {
  const { client, read, write, outOfDate } = opened();
  await read(async () => ['old']);
  await write({ meta: KEEPS_LISTS });
  assert.equal(outOfDate(), false);
  await write({});
  assert.equal(outOfDate(), true);
  client.clear();
});
