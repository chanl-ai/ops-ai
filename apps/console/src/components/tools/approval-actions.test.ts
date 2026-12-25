import assert from 'node:assert/strict';
import { test } from 'node:test';

import { offersRevoke } from './approval-actions.ts';

// Revoking takes Approvals decide on tools in the team that owns the module; an approver decides without editing.
test('an open request offers Revoke to the people who may revoke, and to no one else', () => {
  const open = { status: 'requested' as const };
  const module = { ownerTeam: 'Operations', canEdit: false };
  assert.equal(offersRevoke(open, { decides: true, team: 'Operations', ...module }), true, 'an approver of the owning team');
  assert.equal(offersRevoke(open, { decides: false, team: 'Operations', ...module, canEdit: true }), false, 'no decide right');
  assert.equal(offersRevoke(open, { decides: true, team: 'Lending', ...module }), false, "another team's module");
});
