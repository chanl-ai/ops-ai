import assert from 'node:assert/strict';
import { test } from 'node:test';

import { keptEdits, keptEditsByGroup } from './kept-edits.ts';

test('after someone else saves, the fields a person changed stay and the rest take the newer copy', () => {
  const read = { name: 'Refund', steps: [{ do: 'Look up' }], when: 'A refund is asked for' };
  const edited = { ...read, steps: [{ do: 'Look up the charge' }] };
  const newer = { ...read, name: 'Refund a charge', when: 'A card refund is asked for' };
  assert.deepEqual(keptEdits(read, edited, newer), { name: 'Refund a charge', steps: [{ do: 'Look up the charge' }], when: 'A card refund is asked for' });
  // With nothing edited, the newer copy is shown as it is.
  assert.deepEqual(keptEdits(read, read, newer), newer);
});

test('a group of settings is carried setting by setting, so each person keeps the limit they changed', () => {
  const read = { name: 'Card desk', limits: { callersMayAddInstructions: false, allowedModels: ['fast'], budget: { ceilingUsd: 2 } } };
  // He raised the budget; she has since let callers add instructions and allowed a second model.
  const edited = { ...read, limits: { ...read.limits, budget: { ceilingUsd: 5 } } };
  const newer = { ...read, limits: { ...read.limits, callersMayAddInstructions: true, allowedModels: ['fast', 'deep'] } };
  assert.deepEqual(keptEditsByGroup(read, edited, newer), { name: 'Card desk', limits: { callersMayAddInstructions: true, allowedModels: ['fast', 'deep'], budget: { ceilingUsd: 5 } } });
});

const UNTIL_A_NESTED_SETTING_IS_CARRIED_KEY_BY_KEY = 'until a setting that is an object in all three copies is carried key by key';
const limits = { callersMayAddInstructions: false, allowedModels: ['fast'] };

test('a key of a nested setting the person did not change takes the newer copy’s', { todo: UNTIL_A_NESTED_SETTING_IS_CARRIED_KEY_BY_KEY }, () => {
  const read = { limits: { ...limits, temperature: { min: 0, max: 1, default: 0 } } };
  // The lowest was raised; the default was never touched, and the saved copy now serves a new one.
  const edited = { limits: { ...limits, temperature: { min: 0.2, max: 1, default: 0 } } };
  const newer = { limits: { ...limits, temperature: { min: 0.2, max: 1, default: 0.2 } } };
  assert.deepEqual(keptEditsByGroup(read, edited, newer), newer);
});

test('a key of a nested setting the person removed stays removed', { todo: UNTIL_A_NESTED_SETTING_IS_CARRIED_KEY_BY_KEY }, () => {
  const read: { limits: typeof limits & { temperature: { min: number; max: number; default?: number } } } = { limits: { ...limits, temperature: { min: 0.2, max: 0.9, default: 0.7 } } };
  // The default was emptied; the newer copy still holds it, and a highest someone else raised.
  const edited = { limits: { ...limits, temperature: { min: 0.2, max: 0.9 } } };
  const newer = { limits: { ...limits, temperature: { min: 0.2, max: 1, default: 0.7 } } };
  assert.deepEqual(keptEditsByGroup(read, edited, newer), { limits: { ...limits, temperature: { min: 0.2, max: 1 } } });
});

test('someone else’s change to another key of the same nested setting is taken', { todo: UNTIL_A_NESTED_SETTING_IS_CARRIED_KEY_BY_KEY }, () => {
  const read = { limits: { ...limits, temperature: { min: 0, max: 1, default: 0.5 } } };
  const edited = { limits: { ...limits, temperature: { min: 0.2, max: 1, default: 0.5 } } };
  const newer = { limits: { ...limits, temperature: { min: 0, max: 0.8, default: 0.5 } } };
  assert.deepEqual(keptEditsByGroup(read, edited, newer), { limits: { ...limits, temperature: { min: 0.2, max: 0.8, default: 0.5 } } });
});

test('a setting that is not an object in all three copies is carried whole', () => {
  const read: { limits: typeof limits & { temperature?: { min: number; max: number; default?: number } } } = { limits };
  // Switched on while someone else allowed a second model: there is no range before to carry key by key.
  const edited = { limits: { ...limits, temperature: { min: 0, max: 1 } } };
  const newer = { limits: { ...limits, allowedModels: ['fast', 'deep'] } };
  assert.deepEqual(keptEditsByGroup(read, edited, newer), { limits: { ...newer.limits, temperature: { min: 0, max: 1 } } });
  // Switched off: the range is gone from the draft, so the newer copy's is not put back key by key.
  const on = { limits: { ...limits, temperature: { min: 0, max: 1, default: 0 } } };
  const lists = { limits: { ...limits, allowedModels: ['deep'] } };
  assert.deepEqual(keptEditsByGroup({ ...on }, lists, on).limits.allowedModels, ['deep']);
});
