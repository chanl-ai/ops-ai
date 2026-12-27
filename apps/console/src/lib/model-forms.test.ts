import assert from 'node:assert/strict';
import { test } from 'node:test';

import { without } from './schema-values.ts';
import {
  aliasSaveErrors,
  aliasSaveMode,
  keptPriceNote,
  pricesAfterPick,
  setupAccess,
  usedByLabel,
  connectionBody,
  knobProblems,
  settingsForAlias,
} from './model-forms.ts';
import type { KnobSchema, ProviderTypeInfo } from './types/models.ts';

const secret = { type: 'string', 'x-secret': true } as const;
const BEDROCK: ProviderTypeInfo = {
  id: 'bedrock',
  label: 'Amazon Bedrock',
  icon: 'aws',
  listsModels: true,
  catalogued: true,
  connection: { type: 'object', properties: { region: { type: 'string', 'x-column': 'region' }, accessKeyId: secret, secretAccessKey: secret }, required: ['region', 'accessKeyId', 'secretAccessKey'] },
};
const COMPATIBLE: ProviderTypeInfo = {
  id: 'openai-compatible',
  label: 'OpenAI-compatible URL',
  icon: 'plug',
  listsModels: true,
  catalogued: false,
  connection: { type: 'object', properties: { baseUrl: { type: 'string', 'x-column': 'base_url' }, apiKey: secret }, required: ['baseUrl'] },
};

// models-service seals only `secrets` and refuses a secret field it was sent as a column, so a key sent any other way
// would be stored as plain text or refused.
test('a connection sends its secret fields only in secrets and its column fields at the top', () => {
  const body = connectionBody(BEDROCK, 'bedrock-lending', { region: 'us-east-1', accessKeyId: 'AKIA1', secretAccessKey: 'shh' });
  assert.deepEqual(body, { name: 'bedrock-lending', type: 'bedrock', region: 'us-east-1', secrets: { accessKeyId: 'AKIA1', secretAccessKey: 'shh' }, keyRef: 'BEDROCK-LENDING' });
});

// An endpoint that takes no key must not send secrets: the service refuses secrets without a keyRef and a keyRef
// without a saved key leaves the connection signing in with nothing.
test('a connection given no key sends neither secrets nor a key name', () => {
  const body = connectionBody(COMPATIBLE, 'plant-vllm', { baseUrl: 'https://llm.example.com/v1' });
  assert.deepEqual(body, { name: 'plant-vllm', type: 'openai-compatible', baseUrl: 'https://llm.example.com/v1' });
});

const KNOBS: Record<string, KnobSchema> = {
  temperature: { type: 'number', minimum: 0, maximum: 2, default: 1 },
  max_tokens: { type: 'integer', minimum: 1, default: 16384 },
};

// The agent save is refused (422 model_setting_invalid) for a number outside the model's range, so the dialog says so
// before it sends.
test('a setting outside its model range is named, and a setting inside it is not', () => {
  assert.deepEqual(knobProblems(KNOBS, { temperature: 5, max_tokens: 100 }), { temperature: 'At most 2.' });
  assert.deepEqual(knobProblems(KNOBS, { temperature: 0.2, max_tokens: 1.5 }), { max_tokens: 'A whole number.' });
});

// Moving an agent to a model that takes no temperature must not keep the temperature it had: the service refuses the
// whole save for one knob its model does not take.
test('an agent moved to another alias keeps only the settings the new model takes', () => {
  assert.deepEqual(settingsForAlias({ max_tokens: KNOBS.max_tokens }, { temperature: 0.3, max_tokens: 2000 }), { max_tokens: 2000 });
});

// Reset puts a knob back to the catalog default by leaving its key out; sending the default as a value would pin it
// when the catalog default later moves.
test('resetting a setting removes its key instead of storing the default', () => {
  assert.deepEqual(without({ temperature: 0.3, max_tokens: 2000 }, 'temperature', undefined), { max_tokens: 2000 });
});

// An alias whose use the service cannot count must not read "0 agents": that invites removing one that is in use.
test('an unknown used-by count shows a dash, a known one its agents', () => {
  assert.equal(usedByLabel(null), '–');
  assert.equal(usedByLabel(undefined), '–');
  assert.equal(usedByLabel(0), '0 agents');
  assert.equal(usedByLabel(1), '1 agent');
});

test('an alias save refusal lands on the field its code names, never on a word in the message', () => {
  const missing = { message: 'No alias price-bot.', code: 'alias_not_found' };
  assert.deepEqual(aliasSaveErrors(missing, true), { submit: missing.message });
  const taken = { message: 'Alias price-bot exists; add a version instead.', code: 'alias_exists' };
  assert.deepEqual(aliasSaveErrors(taken, false), { name: taken.message });
  for (const code of ['price_required', 'price_incomplete']) {
    assert.deepEqual(aliasSaveErrors({ message: 'needs a price', code }, true), { inputPerMillion: 'needs a price' });
  }
});

// Saving an alias the install shares writes the account's own copy: a version of it would be refused (409 alias_shared).
test('editing an alias only the install shares makes the account its own copy', () => {
  assert.equal(aliasSaveMode(null), 'new');
  assert.equal(aliasSaveMode({ shared: false }), 'version');
  assert.equal(aliasSaveMode({ shared: true }), 'team-copy');
});

// useCan answers undefined while permissions load. That is not a refusal: the admin saw "only an account admin sees
// model aliases" until the load ended.
test('a model setup page waits for permissions before it refuses anyone', () => {
  assert.equal(setupAccess(undefined), 'loading');
  assert.equal(setupAccess(true), 'allowed');
  assert.equal(setupAccess(false), 'refused');
});

// Picking another model used to overwrite both prices every time, so a negotiated rate was lost without a word.
test('another model takes the catalog price only where the price is empty or still the old catalog price', () => {
  const was = { inputPerMillion: 0.75, outputPerMillion: 4.5 };
  const next = { inputPerMillion: 10, outputPerMillion: 50 };
  assert.deepEqual(pricesAfterPick({ input: '', output: '' }, null, next), { prices: { input: '10', output: '50' }, kept: null });
  assert.deepEqual(pricesAfterPick({ input: '0.75', output: '4.5' }, was, next), { prices: { input: '10', output: '50' }, kept: null });
});

test('a negotiated price stays when another model is picked, and the catalog price that was not applied is named', () => {
  const was = { inputPerMillion: 0.75, outputPerMillion: 4.5 };
  const next = { inputPerMillion: 10, outputPerMillion: 50 };
  const picked = pricesAfterPick({ input: '0.6', output: '4.5' }, was, next);
  assert.deepEqual(picked.prices, { input: '0.6', output: '50' });
  assert.deepEqual(picked.kept, { inputPerMillion: 10, outputPerMillion: null });
  // A saved alias has no earlier catalog price in the dialog, so a stored price cannot be told from a typed one: it stays.
  assert.deepEqual(pricesAfterPick({ input: '0.75', output: '4.5' }, null, next).prices, { input: '0.75', output: '4.5' });
  // A model with no catalog price changes nothing.
  assert.deepEqual(pricesAfterPick({ input: '1', output: '2' }, was, { inputPerMillion: null, outputPerMillion: null }), {
    prices: { input: '1', output: '2' },
    kept: null,
  });
});

test('the kept-price note says what the catalog charges', () => {
  assert.equal(keptPriceNote({ inputPerMillion: 10, outputPerMillion: null }), 'Your price is kept. This model’s catalog input price is 10.');
  assert.equal(
    keptPriceNote({ inputPerMillion: 10, outputPerMillion: 50 }),
    'Your prices are kept. This model’s catalog prices are 10 in and 50 out.',
  );
});
