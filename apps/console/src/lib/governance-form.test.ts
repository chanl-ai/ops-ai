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

test('nothing changed sends nothing, a person this viewer cannot read included', () => {
  const opened = governanceForm(governance());
  assert.equal(opened.sponsor, HELD);
  assert.deepEqual(governanceChange(opened, { ...opened }), {});
});

test('only the changed fields are sent, and a cleared one is sent as null', () => {
  const opened = governanceForm(governance());
  assert.deepEqual(governanceChange(opened, { ...opened, owner: null }), { owner: null });
  assert.deepEqual(governanceChange(opened, { ...opened, dataClass: 'restricted' }), { dataClass: 'restricted' });
});

test('an owner who left is not held, so saving another field does not clear them', () => {
  const opened = governanceForm(governance({ owner: person({ inTeam: false }) }));
  assert.equal(opened.owner, null);
  assert.deepEqual(governanceChange(opened, { ...opened, sponsor: 'b@example.com' }), { sponsor: 'b@example.com' });
});
