// The agent page is unsaved while its draft differs from the saved agent. After a save, the draft is carried onto the
// stored copy the service answers; a caller temperature limit must then leave nothing to save, or the page saves it
// again and again.
import assert from 'node:assert/strict';
import test from 'node:test';

import type { AgentSpec } from '@chanl-ai/ops-ai';
import { specWithFields } from './agent-spec-fields.ts';
import { sameValue } from './autosave.ts';
import { keptEditsByGroup } from './kept-edits.ts';

const UNTIL_A_SAVED_RANGE_EQUALS_ITS_DRAFT = 'until a range saved with the default the service serves beside it is the draft it came from';

type Obj = Record<string, unknown>;
type Fields = Parameters<typeof specWithFields>[1];
interface Range {
  min: number;
  max: number;
  default?: number;
}
/** The two parts of the page's draft a caller temperature limit touches. */
interface Draft {
  modelSettings: { temperature?: number } & Obj;
  limits: Obj & { temperature?: Range };
}

const obj = (v: unknown): Obj => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Obj) : {});

/** A stored spec as the service answers it: every range with a default beside it, the agent's own, else the lowest. */
function served(spec: AgentSpec): Draft {
  const stored = structuredClone(spec) as unknown as Obj;
  const modelSettings = obj(stored.modelSettings) as Draft['modelSettings'];
  const limits = obj(stored.limits) as Draft['limits'];
  const range = limits.temperature;
  if (range) {
    const own = modelSettings.temperature;
    limits.temperature = { min: range.min, max: range.max, default: typeof own === 'number' ? own : range.min };
  }
  return { modelSettings, limits };
}

/** The draft's fields that differ from the saved agent: what the page sends, and why it shows as unsaved. */
function unsaved(saved: Draft, draft: Draft): (keyof Draft)[] {
  return (Object.keys(draft) as (keyof Draft)[]).filter((k) => !sameValue(saved[k], draft[k]));
}

/** One save as the page makes it: the changed fields are written, and the draft is carried onto the stored copy. */
function save(spec: AgentSpec, edit: (draft: Draft) => void): { saved: Draft; draft: Draft; next: Draft; moved: Draft } {
  const saved = served(spec);
  const draft = structuredClone(saved);
  edit(draft);
  const patch = Object.fromEntries(unsaved(saved, draft).map((k) => [k, draft[k]])) as unknown as Fields;
  const next = served(specWithFields(spec, patch));
  return { saved, draft, next, moved: keptEditsByGroup(saved, draft, next) };
}

const limits = {
  allowedModels: ['chat-default'],
  allowedKnowledgeBaseIds: [],
  switchableToolIds: [],
  callersMayAddInstructions: true,
  publicKeyMay: ['tools'],
};
const agent = (modelSettings: Obj | undefined, temperature?: Range): AgentSpec =>
  ({
    apiVersion: 'ops.ai/v2',
    id: 'ag_wires',
    name: 'Wire transfers',
    instructions: 'Ask for the wire id.',
    ...(modelSettings ? { modelSettings } : {}),
    limits: { ...limits, ...(temperature ? { temperature } : {}) },
  }) as unknown as AgentSpec;

test('switched on with Default left empty, an agent with no temperature of its own has nothing left to save', { todo: UNTIL_A_SAVED_RANGE_EQUALS_ITS_DRAFT }, () => {
  const { next, moved } = save(agent(undefined), (d) => {
    d.limits.temperature = { min: 0, max: 1 };
  });
  // The service answers the range with its lowest as the default; nobody typed it.
  assert.deepEqual(next.limits.temperature, { min: 0, max: 1, default: 0 });
  assert.deepEqual(unsaved(next, moved), []);
});

test('switched on with Default left empty, an agent with its own 0.7 has nothing left to save', { todo: UNTIL_A_SAVED_RANGE_EQUALS_ITS_DRAFT }, () => {
  const { next, moved } = save(agent({ temperature: 0.7 }), (d) => {
    d.limits.temperature = { min: 0, max: 1 };
  });
  assert.deepEqual(next.limits.temperature, { min: 0, max: 1, default: 0.7 });
  assert.equal(next.modelSettings.temperature, 0.7);
  assert.deepEqual(unsaved(next, moved), []);
});

test('Default emptied on an agent with its own 0.7 and a saved range has nothing left to save', { todo: UNTIL_A_SAVED_RANGE_EQUALS_ITS_DRAFT }, () => {
  const { next, moved } = save(agent({ temperature: 0.7 }, { min: 0.2, max: 0.9 }), (d) => {
    d.limits.temperature = { min: 0.2, max: 0.9 };
  });
  // Empty keeps the agent's own temperature, which the service goes on serving as the default.
  assert.deepEqual(next.limits.temperature, { min: 0.2, max: 0.9, default: 0.7 });
  assert.equal(next.modelSettings.temperature, 0.7);
  assert.deepEqual(unsaved(next, moved), []);
});

test('Lowest raised on an agent with no temperature of its own has nothing left to save', { todo: UNTIL_A_SAVED_RANGE_EQUALS_ITS_DRAFT }, () => {
  const { draft, next, moved } = save(agent(undefined, { min: 0, max: 1 }), (d) => {
    d.limits.temperature = { ...(d.limits.temperature as Range), min: 0.2 };
  });
  // The draft still holds the default it read, 0; the stored range now serves its new lowest.
  assert.deepEqual(draft.limits.temperature, { min: 0.2, max: 1, default: 0 });
  assert.deepEqual(next.limits.temperature, { min: 0.2, max: 1, default: 0.2 });
  assert.equal('temperature' in next.modelSettings, false);
  assert.deepEqual(unsaved(next, moved), []);
});

test('a typed Default is stored as the agent’s temperature and has nothing left to save', () => {
  const { next, moved } = save(agent(undefined, { min: 0, max: 1 }), (d) => {
    d.limits.temperature = { ...(d.limits.temperature as Range), default: 0.4 };
  });
  assert.equal(next.modelSettings.temperature, 0.4);
  assert.deepEqual(next.limits.temperature, { min: 0, max: 1, default: 0.4 });
  assert.deepEqual(unsaved(next, moved), []);
});

test('a typed Default is a change until it is saved', () => {
  const { saved, draft } = save(agent(undefined, { min: 0, max: 1 }), (d) => {
    d.limits.temperature = { ...(d.limits.temperature as Range), default: 0.4 };
  });
  assert.equal(sameValue(saved.limits, draft.limits), false);
  assert.deepEqual(unsaved(saved, draft), ['limits']);
});
