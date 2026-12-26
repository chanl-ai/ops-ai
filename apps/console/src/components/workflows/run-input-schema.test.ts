import assert from 'node:assert/strict';
import { test } from 'node:test';

import { fieldGuide, isEmptyInput, sampleFromSchema } from './run-input-schema.ts';

const schema = {
  type: 'object',
  required: ['customerEmail'],
  properties: {
    customerEmail: { type: 'string', format: 'email', title: 'Customer email', examples: ['ada@example.test'] },
    channel: { type: 'string', title: 'Channel', examples: ['Card'] },
    amount: { type: 'number', title: 'Amount', default: 25 },
    cardType: { type: 'string', title: 'Card type', oneOf: [{ const: 'debit', title: 'Debit card' }, { const: 'credit', title: 'Credit card' }] },
  },
};

test('sample uses examples, then default, then a choice', () => {
  assert.deepEqual(sampleFromSchema(schema), {
    customerEmail: 'ada@example.test',
    channel: 'Card',
    amount: 25,
    cardType: 'debit',
  });
});

test('field guide names type and example for the JSON tab', () => {
  const guide = fieldGuide(schema);
  assert.deepEqual(guide[0], { key: 'customerEmail', label: 'Customer email', type: 'email', example: 'ada@example.test' });
  assert.equal(guide[1].type, 'string');
  assert.equal(guide[2].example, '25');
  assert.equal(guide[3].type, 'choice');
  assert.equal(guide[3].example, 'debit');
});

test('empty input is {} or blanks', () => {
  assert.equal(isEmptyInput({}), true);
  assert.equal(isEmptyInput({ customerEmail: '' }), true);
  assert.equal(isEmptyInput({ customerEmail: 'ada@example.test' }), false);
});

/** One field the form draws from a JSON schema property: its name, the label a person reads, whether it must be
 * filled, the settings form's widget for it and, when mapped, the kind a typed value starts as. */
type InputField = { name: string; label: string; required: boolean; widget: string; kind?: 'text' | 'number' | 'boolean'; hint?: string };
/** The schema-to-form step the run dialog, the hosted form and a tool step's Input share. Without `mapped` it gives
 * the plain fields the run dialog and the hosted form draw today, in the schema's order (a file field has its own
 * control and is not in the list). With `mapped` every property is a field with the `mapping` widget: a value typed
 * here or a field of an earlier step. */
type InputFields = (schema: Record<string, unknown>, options?: { mapped?: boolean }) => InputField[];

// Named by address, so this file type-checks and the tests above keep running before the function exists.
const loadFields = async (): Promise<InputFields> => (await import(new URL('./run-input-schema.ts', import.meta.url).href)).inputFields;

// The shape `GET /v1/tools/{tool_id}` answers as `inputSchema`, with one input of each kind a tool takes.
const action = {
  type: 'object',
  required: ['wireId', 'hours'],
  properties: {
    wireId: { type: 'string', description: 'Wire id, e.g. W-88213' },
    hours: { type: 'integer', minimum: 1, maximum: 72 },
    reason: { type: 'string', title: 'Why it is held' },
    notifyPayee: { type: 'boolean' },
    payee: { type: 'object', properties: { name: { type: 'string' } } },
    tags: { type: 'array', items: { type: 'string' } },
  },
};

test("a tool action's inputs are listed in its order, required ones marked and optional ones not", async () => {
  const fields = (await loadFields())(action, { mapped: true });
  assert.deepEqual(fields.map((f) => [f.name, f.label, f.required]).slice(0, 4), [
    ['wireId', 'Wire ID', true],
    ['hours', 'Hours', true],
    ['reason', 'Why it is held', false],
    ['notifyPayee', 'Notify payee', false],
  ]);
  assert.equal(fields[0].hint, 'Wire id, e.g. W-88213');
  assert.ok(fields.every((f) => f.widget === 'mapping'), 'every input takes a typed value or a field of an earlier step');
});

test('an object or list input of a tool action is listed, so it can be set from an earlier step', async () => {
  const fields = (await loadFields())(action, { mapped: true });
  assert.deepEqual(fields.filter((f) => ['payee', 'tags'].includes(f.name)).map((f) => [f.name, f.widget, f.required]), [
    ['payee', 'mapping', false],
    ['tags', 'mapping', false],
  ]);
});

test('the run dialog and the hosted form keep their fields: one control per plain input, by its type, and no mapping', async () => {
  const fields = (await loadFields())({
    type: 'object',
    required: ['customerEmail'],
    properties: {
      ...schema.properties,
      note: { type: 'string', 'x-widget': 'textarea' },
      due: { type: 'string', format: 'date' },
      urgent: { type: 'boolean' },
      // Only the JSON tab can say these two, and a file has its own control.
      payee: { type: 'object' },
      tags: { type: 'array', items: { type: 'string' } },
      statement: { type: 'string', format: 'file' },
    },
  });
  assert.deepEqual(fields.map((f) => [f.name, f.widget, f.required]), [
    ['customerEmail', 'text', true],
    ['channel', 'text', false],
    ['amount', 'number', false],
    ['cardType', 'select', false],
    ['note', 'textarea', false],
    ['due', 'date', false],
    ['urgent', 'switch', false],
  ]);
});
