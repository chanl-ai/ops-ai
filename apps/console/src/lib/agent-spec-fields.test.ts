import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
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

// The Caller limits card as the page holds it for an agent whose callers may not set a temperature.
const limitsOff = {
  allowedModels: ['chat-default'],
  defaultModel: 'chat-default',
  allowedKnowledgeBaseIds: [],
  switchableToolIds: [],
  callersMayAddInstructions: true,
  publicKeyMay: ['tools' as const],
};
type Fields = Parameters<typeof specWithFields>[1];
type Obj = Record<string, unknown>;
// "Callers may set temperature" switched on, as the switch fills it: a range, and no default until one is typed.
const limitsOn = { ...limitsOff, temperature: { min: 0, max: 1 } };
const limitsOnWithDefault = { ...limitsOff, temperature: { min: 0, max: 1, default: 0.4 } };
const savedLimits = {
  allowedModels: ['chat-default'],
  allowedKnowledgeBaseIds: [],
  switchableToolIds: [],
  publicKeyMay: ['tools'],
  callersMayAddInstructions: true,
  conversationBudget: { maxModelCalls: 30 },
};
// Two agents that set no temperature: one with another model setting, one with no model settings at all.
const { modelSettings: _fallbackOnly, ...noModelSettings } = read as unknown as Record<string, unknown>;
const withoutTemperature: Record<string, AgentSpec> = {
  'another model setting': { ...read, limits: savedLimits } as unknown as AgentSpec,
  'no model settings': { ...noModelSettings, limits: savedLimits } as unknown as AgentSpec,
};


for (const [name, start] of Object.entries(withoutTemperature)) {
  const began = start as unknown as Obj;

  test(`callers may set temperature switched on, saved, then off again leaves the agent as it was (${name})`, () => {
    // No default is typed, so the switch writes the range and nothing else.
    const on = specWithFields(start, { limits: limitsOn } as unknown as Fields) as unknown as Obj;
    assert.deepEqual((on.limits as Obj).temperature, { min: 0, max: 1 });
    assert.equal('modelSettings' in on, 'modelSettings' in began);
    assert.deepEqual(on.modelSettings, began.modelSettings);
    assert.deepEqual(on, { ...began, limits: { ...(began.limits as Obj), temperature: { min: 0, max: 1 } } });
    // The page sends only what differs from the saved agent: the limits, now without a temperature.
    const off = specWithFields(on as unknown as AgentSpec, { limits: limitsOff }) as unknown as Obj;
    assert.equal('modelSettings' in off, 'modelSettings' in began);
    assert.deepEqual(off, began);
  });

  test(`a default temperature typed with the limit on becomes the agent's temperature (${name})`, () => {
    const on = specWithFields(start, { limits: limitsOnWithDefault }) as unknown as Obj;
    assert.deepEqual((on.limits as Obj).temperature, { min: 0, max: 1 });
    assert.deepEqual(on.modelSettings, { ...(began.modelSettings as Obj | undefined), temperature: 0.4 });
  });

  test(`callers may set temperature switched on and off within one edit changes nothing (${name})`, () => {
    // Never saved in between: the limits the page sends are the ones it read.
    const out = specWithFields(start, { limits: limitsOff }) as unknown as Obj;
    assert.deepEqual(out, began);
  });
}

// An agent whose callers have long been allowed a temperature, with its own.
const longOn = { ...read, modelSettings: { fallback: 'chat-fallback', temperature: 0.7 }, limits: { ...savedLimits, temperature: { min: 0.2, max: 0.9 } } } as unknown as AgentSpec;

test('callers may set temperature switched off removes the limit and keeps the temperature the agent has', () => {
  const off = specWithFields(longOn, { limits: limitsOff }) as unknown as Obj;
  assert.deepEqual(off.limits, savedLimits);
  assert.deepEqual(off.modelSettings, { fallback: 'chat-fallback', temperature: 0.7 });
  assert.deepEqual(off, { ...(longOn as unknown as Obj), limits: savedLimits });
});

test('a temperature set in the save that switches the limit off is stored', () => {
  const off = specWithFields(longOn, { limits: limitsOff, modelSettings: { temperature: 0.9 } }) as unknown as Obj;
  assert.deepEqual(off.limits, savedLimits);
  assert.deepEqual(off.modelSettings, { fallback: 'chat-fallback', temperature: 0.9 });
});

// The default the page reads beside every range is the agent's own temperature, else the lowest of the range; one
// the person never touched comes back as read and is not theirs to store.
for (const [name, start] of Object.entries(withoutTemperature)) {
  test(`a default nobody typed is not stored when another caller limit changes (${name})`, () => {
    const began = start as unknown as Obj;
    const saved = { ...began, limits: { ...savedLimits, temperature: { min: 0, max: 1 } } } as unknown as AgentSpec;
    const out = specWithFields(saved, { limits: { ...limitsOff, callersMayAddInstructions: false, temperature: { min: 0, max: 1, default: 0 } } }) as unknown as Obj;
    assert.equal('modelSettings' in out, 'modelSettings' in began);
    assert.deepEqual(out.modelSettings, began.modelSettings);
    assert.deepEqual(out.limits, { ...savedLimits, callersMayAddInstructions: false, temperature: { min: 0, max: 1 } });
  });
}

test("a default nobody typed does not overwrite the temperature set in the same save", () => {
  const out = specWithFields(longOn, { limits: { ...limitsOff, temperature: { min: 0.2, max: 0.9, default: 0.7 } }, modelSettings: { temperature: 0.5 } }) as unknown as Obj;
  assert.deepEqual(out.modelSettings, { fallback: 'chat-fallback', temperature: 0.5 });
  assert.deepEqual((out.limits as Obj).temperature, { min: 0.2, max: 0.9 });
});

test("a default typed over the agent's own temperature is stored", () => {
  const out = specWithFields(longOn, { limits: { ...limitsOff, temperature: { min: 0.2, max: 0.9, default: 0.4 } } }) as unknown as Obj;
  assert.deepEqual(out.modelSettings, { fallback: 'chat-fallback', temperature: 0.4 });
  assert.deepEqual((out.limits as Obj).temperature, { min: 0.2, max: 0.9 });
});

const UNTIL_THE_SWITCH_STARTS_AT_A_RANGE_HOLDING_THE_AGENT = "until the switch starts with a range that holds the agent's own temperature";
type StartingRange = (own: unknown) => { min: number; max: number };
const startingRange = async (): Promise<StartingRange> => {
  const mod = (await import('./agent-spec-fields.ts')) as unknown as { startingTemperatureRange?: StartingRange };
  assert.equal(typeof mod.startingTemperatureRange, 'function', 'agent-spec-fields.ts exports startingTemperatureRange');
  return mod.startingTemperatureRange as StartingRange;
};

test('the switch starts from 0 to 1 for an agent with no temperature of its own, or one inside that', { todo: UNTIL_THE_SWITCH_STARTS_AT_A_RANGE_HOLDING_THE_AGENT }, async () => {
  const startingTemperatureRange = await startingRange();
  for (const own of [undefined, null, Number.NaN, '0.7', 0, 0.7, 1]) assert.deepEqual(startingTemperatureRange(own), { min: 0, max: 1 }, `own temperature ${String(own)}`);
});

test("the switch starts with a range reaching the agent's own temperature when it is above 1", { todo: UNTIL_THE_SWITCH_STARTS_AT_A_RANGE_HOLDING_THE_AGENT }, async () => {
  const startingTemperatureRange = await startingRange();
  assert.deepEqual(startingTemperatureRange(1.3), { min: 0, max: 1.3 });
  assert.deepEqual(startingTemperatureRange(2), { min: 0, max: 2 });
});

test('the Caller limits card switches the temperature limit on with the starting range', { todo: UNTIL_THE_SWITCH_STARTS_AT_A_RANGE_HOLDING_THE_AGENT }, () => {
  const card = readFileSync(new URL('../components/agents/agent-settings.tsx', import.meta.url), 'utf8');
  assert.ok(card.includes('startingTemperatureRange('), 'the switch calls startingTemperatureRange');
  assert.ok(!card.includes('{ min: 0, max: 1 }'), 'the card holds no range of its own');
});
