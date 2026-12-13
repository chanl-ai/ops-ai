import assert from 'node:assert/strict';
import { test } from 'node:test';

import { workflowsRunning } from './agent-use.ts';

const use = (workflowId: string, own = false) => ({ workflowId, workflowName: workflowId, pinnedVersion: 1, status: 'live' as const, ...(own ? { own: true } : {}) });

// The service lists an agent's own one-step workflow once the agent is first published. A person built none of the
// workflows around it, so the header's "used in N workflows" counts only the ones that really name the agent.
test('an agent only its own one-step workflow runs reads as used in no workflow', () => {
  assert.equal(workflowsRunning({ usedIn: [] }).length, 0);
  assert.equal(workflowsRunning({ usedIn: [use('agent:ag_new', true)] }).length, 0);
  assert.deepEqual(
    workflowsRunning({ usedIn: [use('fraud_summary'), use('agent:ag_fraud', true), use('wire_hold_review')] }).map((u) => u.workflowId),
    ['fraud_summary', 'wire_hold_review'],
  );
});
