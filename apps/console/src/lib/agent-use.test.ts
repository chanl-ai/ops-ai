import assert from 'node:assert/strict';
import { test } from 'node:test';

import { deleteBlockers, workflowsRunning } from './agent-use.ts';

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

// The service refuses the delete while an embed that is not retired answers from the agent; the Danger zone said
// "Nothing live uses it" over a live embed. A paused embed can be resumed, so it blocks too.
test('a chat embed that is not retired blocks the delete and is named', () => {
  const embed = (name: string, retiredAt: string | null = null) => ({ name, retiredAt });
  assert.deepEqual(deleteBlockers([], [embed('Old site', '2026-12-01')]), { blocked: false, description: 'Nothing live uses it.' });
  assert.deepEqual(deleteBlockers([], [embed('Help site'), embed('Old site', '2026-12-01')]), {
    blocked: true,
    description: 'The chat embed Help site answers from it. Retire it on Channels first.',
  });
  assert.equal(
    deleteBlockers([use('wire_hold_review')], [embed('Help site'), embed('Intranet')]).description,
    'Used by wire_hold_review, which is live. Remove it from the workflow first. The chat embeds Help site, Intranet answer from it. Retire them on Channels first.',
  );
});
