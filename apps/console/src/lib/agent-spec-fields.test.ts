import assert from 'node:assert/strict';
import test from 'node:test';

import type { AgentSpec } from '@chanl-ai/ops-ai';
import { specWithFields } from './agent-spec-fields.ts';

const read = {
  apiVersion: 'ops.ai/v2',
  id: 'ag_wires',
  name: 'Wire transfers',
  role: 'Places holds on wires.',
  instructions: 'Ask for the wire id.',
  toolIds: ['lookup_account'],
  modelSettings: { fallback: 'chat-fallback' },
  guardrails: [{ id: 'gr_no_advice', version: 2 }],
  loop: { kind: 'supervisor', maxSteps: 12 },
  limits: { conversationBudget: { maxModelCalls: 30 } },
  widgets: { pins: [{ id: 'hold-review', version: 1 }], compose: true },
  evals: { cases: [{ name: 'A hold', say: 'Hold wire W-1' }] },
} as unknown as AgentSpec;

test('each draft field lands at its home in the spec, and the rest of the spec goes back as read', () => {
  const out = specWithFields(read, {
    guardrails: {
      redactPii: false,
      maxToolCallsPerTurn: 6,
      maxModelCallsPerTurn: 9,
      maxModelCallsPerConversation: null,
      maxCostPerConversation: 2.5,
      whenUnsure: 'ask',
      blockedTopics: ['crypto'],
    },
    limits: {
      allowedModels: ['chat-default'],
      defaultModel: 'chat-default',
      temperature: { min: 0.1, max: 0.9, default: 0.3 },
      allowedKnowledgeBaseIds: [],
      switchableToolIds: [],
      callersMayAddInstructions: true,
      publicKeyMay: ['tools'],
    },
    patterns: { thinking: 'high', parallelReads: false },
    widgetPins: [{ widgetId: 'case-summary' }],
  }) as unknown as Record<string, unknown>;
  assert.deepEqual(out.privacy, { maskPersonalData: false });
  assert.equal(out.whenUnsure, 'ask');
  assert.deepEqual(out.guardrails, { rules: [{ id: 'gr_no_advice', version: 2 }], blockedTopics: ['crypto'] });
  assert.deepEqual(out.loop, { kind: 'supervisor', maxSteps: 9, maxToolCalls: 6, parallelReads: false });
  assert.deepEqual(out.modelSettings, { fallback: 'chat-fallback', thinking: 'high', temperature: 0.3 });
  assert.deepEqual(out.limits, {
    allowedModels: ['chat-default'],
    allowedKnowledgeBaseIds: [],
    switchableToolIds: [],
    publicKeyMay: ['tools'],
    callersMayAddInstructions: true,
    conversationBudget: { maxCostUsd: 2.5 },
    temperature: { min: 0.1, max: 0.9 },
  });
  assert.deepEqual(out.widgets, { pins: [{ id: 'case-summary' }], compose: true });
  assert.deepEqual(out.evals, (read as unknown as Record<string, unknown>).evals);
  assert.equal(out.instructions, 'Ask for the wire id.');
});

test('a brief replaces plain instructions, and plain instructions replace a brief', () => {
  const brief = specWithFields(read, {
    brief: { purpose: '', goal: 'Hold the wire.', howToAnswer: '', handOff: [], examples: '', never: ['Never release a hold', 'Never guess'], success: [], sections: [{ kind: 'custom', name: 'Tone', text: 'Short.' }] },
  }) as unknown as Record<string, unknown>;
  assert.equal(brief.instructions, undefined);
  assert.equal(brief.promptMode, 'brief');
  assert.deepEqual(brief.brief, {
    sections: [
      { kind: 'goal', heading: 'Goal', text: 'Hold the wire.' },
      { kind: 'never', heading: 'Never', text: 'Never release a hold\nNever guess' },
      { kind: 'custom', heading: 'Tone', text: 'Short.' },
    ],
  });
  const plain = specWithFields(brief as unknown as AgentSpec, { instructions: 'Be brief.' }) as unknown as Record<string, unknown>;
  assert.equal(plain.brief, undefined);
  assert.equal(plain.promptMode, undefined);
  assert.equal(plain.instructions, 'Be brief.');
});

test('switching thinking back to default and reads back on leaves no loop and no setting behind', () => {
  const plain = { ...read, loop: undefined, modelSettings: { thinking: 'low' } } as unknown as AgentSpec;
  const out = specWithFields(plain, { patterns: { thinking: 'default', parallelReads: true } }) as unknown as Record<string, unknown>;
  assert.equal('loop' in out, false);
  assert.equal('modelSettings' in out, false);
});
