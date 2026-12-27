import assert from 'node:assert/strict';
import { test } from 'node:test';

import { isRiskBaseName } from './risk-base-name.ts';

// The Knowledge search also matches descriptions and owners, so only the name itself may say a base is a risk base.
test('a project base and the Policy library are risk bases by name', () => {
  assert.equal(isRiskBaseName('Risk: Credit limit model'), true);
  assert.equal(isRiskBaseName('Policy library'), true);
});

test('a base that only mentions a risk name elsewhere in its name is not one', () => {
  assert.equal(isRiskBaseName('Notes on Risk: Credit limit model'), false);
  assert.equal(isRiskBaseName('Policy library drafts'), false);
  assert.equal(isRiskBaseName('Vendor contracts'), false);
});
