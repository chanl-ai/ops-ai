// A tool step's Input, once its action is picked: the action's inputs with what the step has saved for each, or the
// free rows with a line saying why when the inputs cannot be read.
import assert from 'node:assert/strict';
import { test } from 'node:test';

type Saved = Record<string, unknown>;
/** One row of the step's Input: an input of the action, or a saved name the action does not have (`note` says so). */
type InputRow = { name: string; label: string; required: boolean; kind: 'text' | 'number' | 'boolean'; value: unknown; note?: string };
/** The read of `GET /v1/tools/{tool_id}` for the picked action, as the query hook holds it. */
type ToolRead = { loading?: boolean; data?: { id: string; inputSchema?: Record<string, unknown> | null }; error?: unknown };
/** What the Input field draws: the action's inputs, skeleton rows while they load, or the free rows with a reason. */
type ToolInputs = { mode: 'inputs'; rows: InputRow[] } | { mode: 'loading' } | { mode: 'free'; reason: string };
type Module = {
  /** `action` is the step's chosen operation (the setting `schemaOf` names), `saved` its `input` parameter. */
  toolInputs: (action: string | undefined, read: ToolRead, saved: Saved) => ToolInputs;
  /** `saved` with one input set, the value in its own type; an emptied input leaves the object. */
  withInput: (saved: Saved, name: string, value: unknown) => Saved;
  /** What the gateway would refuse in `saved`, by input name; an empty input and a field of an earlier step are not in it. */
  typeErrors: (schema: Record<string, unknown>, saved: Saved) => Record<string, string>;
};

// Named by address, so this file type-checks before the module it specifies exists.
const load = async (): Promise<Module> => (await import(new URL('./tool-inputs.ts', import.meta.url).href)) as Module;

const HOLD = {
  type: 'object',
  required: ['wireId', 'hours'],
  properties: { wireId: { type: 'string' }, hours: { type: 'integer' }, reason: { type: 'string' }, notifyPayee: { type: 'boolean' } },
};
const REFUND = { type: 'object', required: ['wireId', 'amount'], properties: { wireId: { type: 'string' }, amount: { type: 'number' }, memo: { type: 'string' } } };
const read = (id: string, inputSchema: Record<string, unknown> | null): ToolRead => ({ data: { id, inputSchema } });
const refused = (status: number): ToolRead => ({ error: Object.assign(new Error('refused'), { status }) });
const rowsOf = (view: ToolInputs): InputRow[] => {
  assert.equal(view.mode, 'inputs');
  return view.mode === 'inputs' ? view.rows : [];
};
/** The line on a saved name the action does not have: what is wrong, then that the step is refused until it is removed. */
const saysToRemoveIt = (note: string | undefined) => {
  assert.match(note ?? '', /^Not an input of this action/);
  assert.match(note ?? '', /remove/i, 'says to remove it');
  assert.match(note ?? '', /refuse/i, 'says the step is refused otherwise');
};

test('a number or yes/no input starts as its own type and is saved as that type, never as text', async () => {
  const { toolInputs, withInput } = await load();
  const rows = rowsOf(toolInputs('place_wire_hold', read('place_wire_hold', HOLD), { wireId: '$.nodes.fields.out.wire' }));
  assert.deepEqual(rows.map((r) => [r.name, r.kind]), [['wireId', 'text'], ['hours', 'number'], ['reason', 'text'], ['notifyPayee', 'boolean']]);
  // A field of an earlier step stays the path it is, whatever the input's type.
  assert.equal(rows[0].value, '$.nodes.fields.out.wire');
  const saved = withInput(withInput({}, 'hours', 24), 'notifyPayee', false);
  assert.deepEqual(saved, { hours: 24, notifyPayee: false });
  assert.deepEqual(withInput(saved, 'hours', undefined), { notifyPayee: false });
});

test('a saved input the action no longer has stays listed, says so, and is still saved after another input changes', async () => {
  const { toolInputs, withInput } = await load();
  const saved = { wireId: 'W-88213', branch_code: '$.input.branch' };
  const rows = rowsOf(toolInputs('place_wire_hold', read('place_wire_hold', HOLD), saved));
  assert.deepEqual(rows.map((r) => r.name), ['wireId', 'hours', 'reason', 'notifyPayee', 'branch_code']);
  const stale = rows[4];
  assert.deepEqual([stale.value, stale.required], ['$.input.branch', false]);
  saysToRemoveIt(stale.note);
  assert.ok(rows.slice(0, 4).every((r) => r.note === undefined), 'an input of the action carries no note');
  assert.deepEqual(withInput(saved, 'reason', 'Suspected fraud'), { wireId: 'W-88213', branch_code: '$.input.branch', reason: 'Suspected fraud' });
});

test("changing the action lists the new action's inputs, keeps a value both share and marks the ones it lacks", async () => {
  const { toolInputs } = await load();
  const saved = { wireId: 'W-88213', hours: 24 };
  // The read still holds the action picked before: its inputs are never shown as the new action's.
  assert.equal(toolInputs('refund_wire', read('place_wire_hold', HOLD), saved).mode, 'loading');
  assert.equal(toolInputs('refund_wire', { loading: true }, saved).mode, 'loading');
  const rows = rowsOf(toolInputs('refund_wire', read('refund_wire', REFUND), saved));
  assert.deepEqual(rows.map((r) => [r.name, r.required, r.value, r.note !== undefined]), [
    ['wireId', true, 'W-88213', false],
    ['amount', true, undefined, false],
    ['memo', false, undefined, false],
    ['hours', false, 24, true],
  ]);
});

test('when the inputs cannot be read the step keeps its free rows and one plain line says why', async () => {
  const { toolInputs } = await load();
  const saved = { customer_id: '$.input.customer' };
  const cases: Record<string, ToolInputs> = {
    'no action picked': toolInputs(undefined, {}, saved),
    'not allowed to see the tool': toolInputs('get_customer', refused(403), saved),
    'the tool is gone': toolInputs('get_customer', refused(404), saved),
    'the read failed': toolInputs('get_customer', refused(503), saved),
    'the action declares no inputs': toolInputs('get_customer', read('get_customer', null), saved),
  };
  const reasons: Record<string, string> = {};
  for (const [name, view] of Object.entries(cases)) {
    assert.equal(view.mode, 'free', name);
    reasons[name] = view.mode === 'free' ? view.reason : '';
    assert.ok(reasons[name].trim().length > 0, `${name}: a reason is shown`);
    assert.doesNotMatch(reasons[name], /schema|\b\d{3}\b|undefined|null|\$\./i, `${name}: in plain words`);
  }
  // The same answer covers an action the team never had, so it does not say the team lost it.
  assert.match(reasons['the tool is gone'], /does not have/);
  // The gateway refuses every saved name of an action that takes none, so the line says what to do about them.
  assert.match(reasons['the action declares no inputs'], /remove/i, 'says to remove what is saved');
  assert.match(reasons['the action declares no inputs'], /refuse/i, 'says the step is refused otherwise');
  const nothingSaved = toolInputs('get_customer', read('get_customer', null), {});
  assert.equal(nothingSaved.mode === 'free' && nothingSaved.reason, 'This action lists no inputs.');
  // A builder who has not picked yet, one who may not see the tool and one whose read failed each do something different next.
  assert.equal(new Set([reasons['no action picked'], reasons['not allowed to see the tool'], reasons['the read failed']]).size, 3);
});

test('a saved value of a type the gateway refuses is reported at its input, and one it takes is not', async () => {
  const { typeErrors } = await load();
  const values: Saved = { text: 'vip', whole: 24, zero: 0, fraction: 1.5, yes: true, no: false, list: ['vip'], object: { name: 'Harbor' } };
  // The gateway's own table: PYTHON_TYPES and invalid_fields in services/tools-service/src/ops_tools/executor.py. A
  // whole number is also a number, and yes or no is never a number.
  const takes: Record<string, string[]> = {
    string: ['text'],
    number: ['whole', 'zero', 'fraction'],
    integer: ['whole', 'zero'],
    boolean: ['yes', 'no'],
    object: ['object'],
    array: ['list'],
  };
  const reported = (type: string, value: unknown) => typeErrors({ type: 'object', properties: { field: { type } } }, { field: value }).field;
  const quiet = Object.keys(takes).map((type) => [type, Object.keys(values).filter((v) => reported(type, values[v]) === undefined)]);
  assert.deepEqual(Object.fromEntries(quiet), takes);
  for (const type of Object.keys(takes)) {
    assert.equal(reported(type, '$.nodes.fields.out.amount'), undefined, `${type}: a field of an earlier step is left to the run`);
    assert.equal(reported(type, ''), undefined, `${type}: an empty input holds no wrong value`);
  }
});
