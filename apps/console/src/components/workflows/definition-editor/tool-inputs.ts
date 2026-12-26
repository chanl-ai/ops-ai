// A tool step's Input once its action is picked: the action's inputs with what the step has saved for each, then any
// saved name the action does not have; or the free rows with a line saying why the inputs cannot be listed.
import { without } from '../../../lib/schema-values.ts';
import { inputFields, type SchemaField, typeOf, type ValueKind } from '../run-input-schema.ts';

type Saved = Record<string, unknown>;

export interface InputRow {
  name: string;
  label: string;
  required: boolean;
  kind: ValueKind;
  value: unknown;
  note?: string;
}

/** The read of the picked action's row, as the query hook holds it. */
export interface ToolRead {
  loading?: boolean;
  data?: { id: string; inputSchema?: Record<string, unknown> | null };
  error?: unknown;
  /** How many reads have failed. Asking again clears `error`, not this. */
  errorUpdateCount?: number;
}

export type ToolInputs =
  | { mode: 'inputs'; rows: InputRow[]; schema: Record<string, unknown> }
  | { mode: 'loading' }
  | { mode: 'free'; reason: string; retry?: boolean; noAdd?: boolean };

const NOT_AN_INPUT = 'Not an input of this action. Remove it, or the step is refused.';

export function toolInputs(action: string | undefined, read: ToolRead, saved: Saved): ToolInputs {
  if (!action) return { mode: 'free', reason: 'Pick an operation to see its inputs.' };
  // The read may still hold the action picked before.
  if (read.data?.id !== action) {
    // Loading bars only until the first failure: a later read would replace the rows a builder is typing in.
    if (!read.error && !read.errorUpdateCount) return { mode: 'loading' };
    const status = (read.error as { status?: number } | undefined)?.status;
    if (status === 403) return { mode: 'free', reason: 'You do not have access to see the inputs of this action.' };
    if (status === 404) return { mode: 'free', reason: 'Your team does not have this action.' };
    return { mode: 'free', reason: 'The inputs could not be loaded just now.', retry: true };
  }
  const schema = read.data.inputSchema ?? {};
  const fields = inputFields(schema, { mapped: true });
  if (!fields.length) {
    const remove = Object.keys(saved).length ? ' Remove what is saved here, or the step is refused.' : '';
    return { mode: 'free', reason: `This action lists no inputs.${remove}`, noAdd: true };
  }
  const known = new Set(fields.map((f) => f.name));
  const listed = fields.map((f): InputRow => ({ name: f.name, label: f.label, required: f.required, kind: f.kind ?? 'text', value: saved[f.name] }));
  const others = Object.keys(saved)
    .filter((name) => !known.has(name))
    .map((name): InputRow => ({ name, label: name, required: false, kind: 'text', value: saved[name], note: NOT_AN_INPUT }));
  return { mode: 'inputs', schema, rows: [...listed, ...others] };
}

/** `saved` with one input set, the value in its own type; an emptied input leaves the object. */
export const withInput = (saved: Saved, name: string, value: unknown): Saved => without(saved, name, value);

/** The types the gateway checks (`PYTHON_TYPES` in tools-service's executor), with what to say at the input. */
const TAKES: Record<string, [(v: unknown) => boolean, string]> = {
  string: [(v) => typeof v === 'string', 'Type text.'],
  number: [(v) => typeof v === 'number', 'Type a number.'],
  integer: [Number.isInteger, 'Type a whole number.'],
  boolean: [(v) => typeof v === 'boolean', 'Choose yes or no.'],
  object: [(v) => typeof v === 'object' && !Array.isArray(v), 'This takes named values, not one value or a list.'],
  array: [Array.isArray, 'This takes a list.'],
};

/** A typed value its input cannot take, by input name. A field of an earlier step is checked by the run. */
export function typeErrors(schema: Record<string, unknown>, saved: Saved): Record<string, string> {
  const properties = (schema as SchemaField).properties ?? {};
  return Object.fromEntries(
    inputFields(schema, { mapped: true }).flatMap(({ name, mapping }): [string, string][] => {
      const v = saved[name];
      if (v === undefined || v === null || v === '' || (typeof v === 'string' && v.startsWith('$.'))) return [];
      // The type first, then the listed values, as the gateway does.
      const taken = TAKES[typeOf(properties[name]) ?? ''];
      if (taken && !taken[0](v)) return [[name, taken[1]]];
      return !mapping?.choices || mapping.choices.some((c) => c.value === v) ? [] : [[name, 'Choose one from the list.']];
    }),
  );
}

/** Each problem followed by the input's own description, which the error line would otherwise replace. */
export function withHints(schema: Record<string, unknown>, problems: Record<string, string>): Record<string, string> {
  const hints = new Map(inputFields(schema, { mapped: true }).map((f) => [f.name, f.hint]));
  return Object.fromEntries(Object.entries(problems).map(([name, problem]) => [name, [problem, hints.get(name)].filter(Boolean).join(' ')]));
}
