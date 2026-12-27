import assert from 'node:assert/strict';
import { test } from 'node:test';

import { policyDefaultLabel, teamSwitchOn } from './policy-default-label.ts';
import type { WorkspacePolicy } from './types/workspace-policies.ts';

const policy = (over: Partial<WorkspacePolicy>): WorkspacePolicy =>
  ({ key: 'x', shownOn: 'policies', value: null, default: null, changedBy: 'settings.manage', effect: '', ...over }) as WorkspacePolicy;

// The label the Policies page prints after "Default:". Each case is a shape the server serves.
test('a switch, an empty limit and a number read as words', () => {
  assert.equal(policyDefaultLabel(policy({ kind: 'bool', default: true })), 'On');
  assert.equal(policyDefaultLabel(policy({ kind: 'bool', default: false })), 'Off');
  assert.equal(policyDefaultLabel(policy({ kind: 'days', default: null })), 'No limit');
  assert.equal(policyDefaultLabel(policy({ kind: 'days', default: 30 })), '30 days');
  assert.equal(policyDefaultLabel(policy({ kind: 'floor', default: null })), 'None');
  assert.equal(policyDefaultLabel(policy({ kind: 'floor', default: 0.85 })), '85%');
});

test('a document choice that serves {} as its default is never printed as an object', () => {
  assert.equal(policyDefaultLabel(policy({ kind: 'choice', default: {}, choices: [{ value: 'a', title: 'A' }] })), 'Not set');
});

// aiStepsMaskPersonalData serves {} and masks until a team sets false, so its default is On, not Off.
test('a per-team switch that is on until a team turns it off reads On for every team', () => {
  assert.equal(policyDefaultLabel(policy({ key: 'aiStepsMaskPersonalData', kind: 'bool', default: {} })), 'On for every team');
  assert.equal(policyDefaultLabel(policy({ key: 'aiSteps', kind: 'bool', default: {} })), 'Off for every team');
});

test('a team with no entry sees the mask switch on and any other per-team switch off', () => {
  const mask = policy({ key: 'aiStepsMaskPersonalData', kind: 'bool', default: {}, value: {} });
  assert.equal(teamSwitchOn(mask, 'team_ops'), true);
  assert.equal(teamSwitchOn({ ...mask, value: { team_ops: false } }, 'team_ops'), false);
  assert.equal(teamSwitchOn({ ...mask, value: { team_ops: false } }, 'team_risk'), true);
  const other = policy({ key: 'aiSteps', kind: 'bool', default: {}, value: {} });
  assert.equal(teamSwitchOn(other, 'team_ops'), false);
  assert.equal(teamSwitchOn({ ...other, value: { team_ops: true } }, 'team_ops'), true);
});
