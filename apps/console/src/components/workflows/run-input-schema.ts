/** A JSON Schema read as form fields (a run's input, a tool action's inputs), a sample payload and a field guide. */
import { schemaChoices } from '../shared/schema-choices.ts';

export type SchemaField = {
  type?: string | string[];
  format?: string;
  title?: string;
  description?: string;
  examples?: unknown[];
  enum?: unknown[];
  oneOf?: { const?: unknown; title?: string }[];
  anyOf?: SchemaField[];
  'x-widget'?: string;
  default?: unknown;
  properties?: Record<string, SchemaField>;
  required?: string[];
  items?: SchemaField;
};

export type FieldGuide = { key: string; label: string; type: string; example: string };

// A field the schema gives no title is named from its key in words: "fileId" → "File ID", "customer_name" → "Customer name".
const words = (name: string, field: SchemaField) =>
  field.title ??
  name
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .replace(/[_-]+/g, ' ')
    .toLowerCase()
    .replace(/\bid\b/g, 'ID')
    .replace(/^\w/, (c) => c.toUpperCase());

export const fieldLabel = words;

const typeName = (field: SchemaField): string => {
  if (field.format === 'file') return 'file';
  if (field.format === 'email') return 'email';
  if (field.format === 'date') return 'date';
  if (field.enum?.length || field.oneOf?.some((o) => o.const !== undefined)) return 'choice';
  const t = field.type;
  if (Array.isArray(t)) return t.filter((x) => x !== 'null').join(' | ') || 'any';
  return t || 'any';
};

const exampleValue = (field: SchemaField): unknown => {
  if (field.examples?.length) return field.examples[0];
  if (field.default !== undefined) return field.default;
  if (field.enum?.length) return field.enum[0];
  const choice = field.oneOf?.find((o) => o.const !== undefined);
  if (choice) return choice.const;
  const t = typeName(field);
  if (t === 'file') return '';
  if (t === 'number' || t === 'integer') return 0;
  if (t === 'boolean') return false;
  if (t === 'array') return [];
  if (t === 'object') return {};
  return '';
};

const show = (value: unknown): string => {
  if (value === undefined || value === null || value === '') return '—';
  if (typeof value === 'string') return value;
  return JSON.stringify(value);
};

export const isEmptyInput = (value: Record<string, unknown>): boolean =>
  Object.values(value).every((v) => v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length));

/** One object the JSON tab can show: each property's example, else its default, else a typed blank. */
export function sampleFromSchema(raw: Record<string, unknown>): Record<string, unknown> {
  const schema = raw as SchemaField;
  return Object.fromEntries(Object.entries(schema.properties ?? {}).map(([key, field]) => [key, exampleValue(field)]));
}

/** Field name, type and example for the JSON tab, in schema order. */
export function fieldGuide(raw: Record<string, unknown>): FieldGuide[] {
  const schema = raw as SchemaField;
  return Object.entries(schema.properties ?? {}).map(([key, field]) => ({
    key,
    label: words(key, field),
    type: typeName(field),
    example: show(exampleValue(field)),
  }));
}

/**
 * A file input, as the schema declares it: a string with `format: "file"` holds one file's id, an object naming a
 * `fileId` (or with `format: "file"`) holds one file, and a list of those holds several.
 */
export function fileShape(s: SchemaField): 'id' | 'one' | 'many' | null {
  const isFile = (x?: SchemaField) => !!x && (x.format === 'file' || (x.type === 'object' && !!x.properties?.fileId));
  if (s.type === 'string' && s.format === 'file') return 'id';
  if (isFile(s)) return 'one';
  if (s.type === 'array' && isFile(s.items)) return 'many';
  return null;
}

export type ValueKind = 'text' | 'number' | 'boolean';
type PlainWidget = 'select' | 'date' | 'textarea' | 'text' | 'number' | 'switch';

/** The settings form's widget for a plain input, or null when only JSON can say it. */
function widgetFor(field: SchemaField): PlainWidget | null {
  if (schemaChoices(field).length) return 'select';
  if (field.type === 'string') return field.format === 'date' ? 'date' : field['x-widget'] === 'textarea' ? 'textarea' : 'text';
  if (field.type === 'number' || field.type === 'integer') return 'number';
  if (field.type === 'boolean') return 'switch';
  return null;
}

/** How a mapped input takes a typed value. */
export interface MappedValue {
  /** The type a typed value is saved as; absent when the schema names no one type, so the person chooses. */
  kind?: ValueKind;
  /** The only values it takes, in their own types. */
  choices?: { value: unknown; label: string }[];
  /** An object or a list: nothing is typed, it comes from an earlier step. */
  structured?: boolean;
}

export interface InputField {
  name: string;
  label: string;
  required: boolean;
  widget: PlainWidget | 'mapping';
  kind?: ValueKind;
  hint?: string;
  placeholder?: string;
  mapping?: MappedValue;
}

/** The one type a property takes, reading past the `null` of an optional one (`["string", "null"]` or `anyOf`). */
export function typeOf(field: SchemaField): string | undefined {
  const all = Array.isArray(field.type) ? field.type : field.type ? [field.type] : (field.anyOf ?? []).flatMap((s) => s.type ?? []);
  const named = all.filter((t) => t !== 'null');
  return named.length === 1 ? named[0] : undefined;
}

function mappedValue(field: SchemaField): MappedValue {
  const type = typeOf(field);
  const number = type === 'number' || type === 'integer';
  if (type === 'boolean') return { kind: 'boolean', choices: [{ value: true, label: 'Yes' }, { value: false, label: 'No' }] };
  const listed = schemaChoices(field);
  if (listed.length) {
    const titled = (field.oneOf ?? []).filter((o) => o.const !== undefined).map((o) => o.const);
    const raw = titled.length ? titled : (field.enum ?? field.anyOf?.find((s) => s.enum)?.enum ?? []);
    return { kind: number ? 'number' : 'text', choices: listed.map((o, i) => ({ value: raw[i], label: o.label })) };
  }
  if (type === 'object' || type === 'array') return { structured: true };
  if (number) return { kind: 'number' };
  return type === 'string' ? { kind: 'text' } : {};
}

/**
 * The fields a JSON Schema's properties describe, in the schema's order. Without `mapped`, the plain fields the run
 * dialog and the hosted form draw (a file has its own control). With `mapped`, every property, each taking a value
 * typed here or a field of an earlier step.
 */
export function inputFields(raw: Record<string, unknown>, { mapped = false }: { mapped?: boolean } = {}): InputField[] {
  const schema = raw as SchemaField;
  const required = new Set(schema.required ?? []);
  const properties = Object.entries(schema.properties ?? {});
  // Two of a step's inputs that read the same in words (`wireId`, `wire_id`) go by their real names.
  const labels = properties.map(([name, field]) => words(name, field));
  const shared = new Set(mapped ? labels.filter((l, i) => labels.indexOf(l) !== i) : []);
  return properties.flatMap(([name, field], at): InputField[] => {
    const widget = mapped ? 'mapping' : fileShape(field) ? null : widgetFor(field);
    if (!widget) return [];
    const mapping = mapped ? mappedValue(field) : undefined;
    const example = field.examples?.[0];
    return [
      {
        name,
        label: shared.has(labels[at]) ? name : labels[at],
        required: required.has(name),
        widget,
        kind: mapping && (mapping.kind ?? 'text'),
        mapping,
        hint: field.description,
        placeholder: typeof example === 'string' || (mapped && typeof example === 'number') ? `e.g. ${example}` : undefined,
      },
    ];
  });
}
