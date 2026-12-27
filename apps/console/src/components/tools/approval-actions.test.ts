import assert from 'node:assert/strict';
import { test } from 'node:test';

import { offersRevoke } from './approval-actions.ts';

// The module's detail says whether the person may revoke (canRevoke), by the check the route runs.
test('open and granted requests offer Revoke to the people who may revoke, and to no one else', () => {
  assert.deepEqual(
    (['requested', 'approved'] as const).map((status) => [offersRevoke({ status }, true), offersRevoke({ status }, false), offersRevoke({ status }, undefined)]),
    [[true, false, false], [true, false, false]],
  );
  assert.equal(offersRevoke({ status: 'rejected' }, true), false, 'a closed request has nothing to revoke');
});
