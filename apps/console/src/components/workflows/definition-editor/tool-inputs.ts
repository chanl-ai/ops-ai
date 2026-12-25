// A tool step's Input once its action is picked: the action's inputs with what the step has saved for each, then any
// saved name the action does not have; or the free rows with a line saying why the inputs cannot be listed.
import { without } from '../../../lib/schema-values.ts';
import { inputFields, type ValueKind } from '../run-input-schema.ts';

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
}

export type ToolInputs =
  | { mode: 'inputs'; rows: InputRow[]; schema: Record<string, unknown> }
  | { mode: 'loading' }
  | { mode: 'free'; reason: string; retry?: boolean };

const NOT_AN_INPUT = 'Not an input of this action';

export function toolInputs(action: string | undefined, read: ToolRead, saved: Saved): ToolInputs {
  if (!action) return { mode: 'free', reason: 'Pick an operation to see its inputs.' };
  // The read may still hold the action picked before.
  if (read.data?.id !== action) {
    if (!read.error) return { mode: 'loading' };
    const status = (read.error as { status?: number }).status;
    if (status === 403) return { mode: 'free', reason: 'You do not have access to see the inputs of this action.' };
    if (status === 404) return { mode: 'free', reason: 'Your team no longer has this action.' };
    return { mode: 'free', reason: 'The inputs could not be loaded just now.', retry: true };
  }
  const schema = read.data.inputSchema ?? {};
  const fields = inputFields(schema, { mapped: true });
  if (!fields.length) return { mode: 'free', reason: 'This action lists no inputs.' };
  const known = new Set(fields.map((f) => f.name));
  const listed = fields.map((f): InputRow => ({ name: f.name, label: f.label, required: f.required, kind: f.kind ?? 'text', value: saved[f.name] }));
  const others = Object.keys(saved)
    .filter((name) => !known.has(name))
    .map((name): InputRow => ({ name, label: name, required: false, kind: 'text', value: saved[name], note: NOT_AN_INPUT }));
  return { mode: 'inputs', schema, rows: [...listed, ...others] };
}

/** `saved` with one input set, the value in its own type; an emptied input leaves the object. */
export const withInput = (saved: Saved, name: string, value: unknown): Saved => without(saved, name, value);

/** A typed value its input cannot take, by input name. A field of an earlier step is checked by the run. */
export function typeErrors(schema: Record<string, unknown>, saved: Saved): Record<string, string> {
  return Object.fromEntries(
    inputFields(schema, { mapped: true }).flatMap(({ name, mapping }): [string, string][] => {
      const v = saved[name];
      if (v === undefined || v === null || v === '' || (typeof v === 'string' && v.startsWith('$.'))) return [];
      if (mapping?.choices) return mapping.choices.some((c) => c.value === v) ? [] : [[name, 'Choose one from the list.']];
      return mapping?.kind === 'number' && typeof v !== 'number' ? [[name, 'Type a number.']] : [];
    }),
  );
}
