import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { Review } from '@/lib/types/domain';

import { splitPicked } from './bulk-picks.ts';

test('a bulk approval sends every picked review but the ones that send a call, which stay with their reason', () => {
  const picked = (id: string, over: Partial<Review> = {}) =>
    ({ id, risk: 'low', actionTool: '', policy: { fourEyes: false }, ...over }) as unknown as Review;
  const { rows, eligible } = splitPicked(
    [
      picked('no call', { actionFields: [] }),
      picked('values', { actionTool: 'place_hold', actionFields: [{ label: 'Amount', value: '500' }] }),
      picked('no inputs', { actionTool: 'close_day', actionFields: [] }),
      picked('publish', { actionTool: 'publish_skill' }),
    ],
    'approved',
  );
  assert.deepEqual(eligible, ['no call', 'publish']);
  const why = 'Sends a call: approve it on its own';
  assert.deepEqual(rows.map((x) => x.excluded), [null, why, why, null]);
});
