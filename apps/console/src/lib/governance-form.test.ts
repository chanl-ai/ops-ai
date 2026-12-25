import assert from 'node:assert/strict';
import { test } from 'node:test';

import { HELD, governanceChange, governanceForm } from './governance-form.ts';
import type { AgentGovernance } from './types/domain.ts';

const person = (over: Partial<NonNullable<AgentGovernance['owner']>>) => ({ email: 'a@example.com', name: 'A', role: 'builder', admin: false, inTeam: true, ...over });
const governance = (over: Partial<AgentGovernance> = {}): AgentGovernance => ({
  owner: person({}),
  sponsor: person({ email: null, name: null }),
  dataClass: { value: 'internal', status: 'from_tools', declared: null, fromTools: 'internal', toolsUnread: false, notCounted: [] },
  ...over,
});

test('a save sends only the fields that changed: none when nothing did, null for a cleared one, and never an owner who left', () => {
  const opened = governanceForm(governance());
  assert.equal(opened.sponsor, HELD);
  assert.deepEqual(governanceChange(opened, { ...opened }), {});
  assert.deepEqual(governanceChange(opened, { ...opened, owner: null }), { owner: null });
  assert.deepEqual(governanceChange(opened, { ...opened, dataClass: 'restricted' }), { dataClass: 'restricted' });

  const unread = governanceForm(governance({ dataClass: { value: null, status: 'unknown', declared: 'restricted', fromTools: null, toolsUnread: true, notCounted: [] } }));
  assert.deepEqual(governanceChange(unread, { ...unread, dataClass: null }), { dataClass: null });

  const left = governanceForm(governance({ owner: person({ inTeam: false }) }));
  assert.equal(left.owner, null);
  assert.deepEqual(governanceChange(left, { ...left, sponsor: 'b@example.com' }), { sponsor: 'b@example.com' });
});
