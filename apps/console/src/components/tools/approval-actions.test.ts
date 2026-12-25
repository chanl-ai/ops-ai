import assert from 'node:assert/strict';
import { test } from 'node:test';

import { offersRevoke } from './approval-actions.ts';

// Revoking takes Approvals decide on tools in the team that owns the module; an approver decides without editing.
test('an open request offers Revoke to the people who may revoke, and to no one else', () => {
  const open = { status: 'requested' as const, deciderTeam: 'team_ops' };
  const approver = { decides: true, teamId: 'team_ops', canEdit: false };
  assert.equal(offersRevoke(open, approver), true, 'an approver of the deciding team');
  assert.equal(offersRevoke(open, { ...approver, decides: false, canEdit: true }), false, 'no decide right');
  assert.equal(offersRevoke(open, { ...approver, teamId: 'team_lending' }), false, 'another team');
});
