import assert from 'node:assert/strict';
import { test } from 'node:test';

import { listedOnPolicies } from './approval-rules.ts';

test('Governance › Policies lists only the policies the server draws there', () => {
  assert.equal(listedOnPolicies({ shownOn: 'approvals' }), false);
  assert.equal(listedOnPolicies({ shownOn: 'risk' }), false);
  assert.equal(listedOnPolicies({ shownOn: 'policies' }), true);
});
