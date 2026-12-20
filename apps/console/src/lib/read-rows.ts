import type { DocumentRead, FieldRead, FieldReads, ReadField } from './types/domain';
import type { Extraction } from './types/extractions';

/** What a row of the read is: a single value, a group's heading, a list's heading, or one row of a list. */
export type ReadRowKind = 'field' | 'group' | 'list' | 'row';

/** One line of a record as the read check lists it. */
export interface ReadRow {
  /** Where it sits in the record: `name`, `bill_to.state`, `lines[2]`, `lines[2].amount`. */
  path: string;
  key: string;
  label: string;
  kind: ReadRowKind;
  /** How far in it sits: a group's fields and a list's rows are one deeper than the group or list. */
  depth: number;
  /** The type's field for it; a list row has none. */
  field?: ReadField;
  /** The scored field; a heading or a list row has none. */
  read?: FieldRead;
  /** A list row's page and the line it was read from. */
  page?: number | null;
  quote?: string | null;
  /** How documents-service marked it, and why a person must check it; null on a read stored before them. */
  status: string | null;
  reason: string | null;
  /** A value or cell that needs a person. A heading is never marked: its fields and cells carry the marks. */
  check: boolean;
}

const join = (parent: string, key: string) => (parent ? `${parent}.${key}` : key);

/**
 * Whether a value or cell still needs a person: the read flagged it and nobody has corrected it since. The one rule
 * behind every mark, count, question and box on a document read.
 */
export const needsCheck = (f: { needsReview?: boolean; corrected?: boolean } | null | undefined): boolean => !!f?.needsReview && !f.corrected;

/** What a field is, from the read when there is one: a read that stored a plain value for a group or list still shows that value. */
function kindOf(field: ReadField, scored: FieldRead | undefined): 'field' | 'group' | 'list' {
  if (scored) return Array.isArray(scored.rows) ? 'list' : scored.fields ? 'group' : 'field';
  return field.type === 'list' ? 'list' : field.type === 'group' ? 'group' : 'field';
}

/** The columns or fields under a group or list: the type's own, or the keys the read holds when the type names none. */
function childrenOf(field: ReadField, held: Record<string, FieldRead> | undefined): ReadField[] {
  if (field.fields?.length) return field.fields;
  return Object.keys(held ?? {}).map((key) => ({ key, label: key, type: 'text', required: false }));
}

function walk(schema: ReadField[], scored: Record<string, FieldRead>, parent: string, depth: number, out: ReadRow[]): void {
  for (const field of schema) {
    const s = scored[field.key];
    const path = s?.path ?? join(parent, field.key);
    const kind = kindOf(field, s);
    const base = { path, key: field.key, label: field.label, depth, field, read: s };
    if (kind === 'field') {
      out.push({ ...base, kind, status: s?.status ?? null, reason: s?.reason ?? null, check: needsCheck(base.read) });
      continue;
    }
    out.push({ ...base, kind, status: null, reason: null, check: false });
    if (kind === 'group') {
      walk(childrenOf(field, s?.fields ?? undefined), s?.fields ?? {}, path, depth + 1, out);
      continue;
    }
    (s?.rows ?? []).forEach((row, i) => {
      const rowPath = `${path}[${i}]`;
      out.push({ path: rowPath, key: String(i), label: `Row ${i + 1}`, kind: 'row', depth: depth + 1, page: row.page, quote: row.quote, status: null, reason: null, check: false });
      walk(childrenOf(field, s?.rows?.[0]?.cells), row.cells, rowPath, depth + 2, out);
    });
  }
}

/**
 * Every line of one record in the order the type declares its fields, with a group's fields and a list's rows and cells
 * where they sit. Nothing moves for its status or for being a key field: the marks say which need a person.
 */
export function readRows(read: DocumentRead, record: number): ReadRow[] {
  const rec = read.records[record];
  if (!rec) return [];
  const out: ReadRow[] = [];
  walk(read.schema, rec.fields, '', 0, out);
  return out;
}

/** How many values and cells in the record need a person: the count shown above its fields. */
export function fieldsToCheck(read: DocumentRead, record: number): number {
  return readRows(read, record).filter((r) => r.kind === 'field' && r.check).length;
}

/** A field's readers entry when they had something to settle: a doubt or the judge's choice. One they agreed on carries nothing a person needs (the service's `_sides`). */
function sidesOf(held: unknown): FieldReads | null {
  if (!held || typeof held !== 'object') return null;
  const { first, second, judge, doubts } = held as FieldReads;
  const listed = Array.isArray(doubts) ? doubts.map(String) : [];
  return listed.length || (judge !== undefined && judge !== null) ? { first, second, judge, doubts: listed } : null;
}

/** `fields` with the readers' entries of each one's path, and of every group field and list cell under it, put on the field they belong to. */
function withReads(fields: Record<string, FieldRead>, parent: string, reads: Record<string, unknown>): Record<string, FieldRead> {
  return Object.fromEntries(
    Object.entries(fields).map(([key, field]) => {
      const path = join(parent, key);
      const sides = sidesOf(reads[path]);
      const out: FieldRead = sides ? { ...field, reads: sides } : { ...field };
      if (field.rows) out.rows = field.rows.map((r, i) => ({ ...r, cells: withReads(r.cells, `${path}[${i}]`, reads) }));
      else if (field.fields) out.fields = withReads(field.fields, path, reads);
      return [key, out];
    }),
  );
}

/**
 * An extraction as the read check draws it, so a file's fields look the same here and in Human Tasks. Read-only, a
 * corrected field shows the person's value with what was read beside it; while editing, the inputs start from the
 * current values. documents-service keeps what each reader read and what the judge chose beside the result, by path,
 * for a one-record read; they are put on their fields here, as the agents-service read view puts them for a task.
 */
export function asDocumentRead(row: Extraction, fileName: string, editing = false): DocumentRead {
  const held = row.records ? null : row.reads;
  const fields = row.fields && held ? withReads(row.fields, '', held) : row.fields;
  const rows = row.records ?? (fields ? [{ values: valuesOf(fields), fields }] : []);
  return assemble(
    {
      fileId: row.fileId,
      fileName,
      extractionId: row.id,
      floor: row.floor ?? null,
      schema: row.schema ?? [],
      // An unreadable file has a reason too (a broken PDF); only a read no model reply answered says why it is empty.
      reason: row.reason?.code === 'incomplete_reply' && row.reason.message ? { code: row.reason.code, message: row.reason.message, cause: row.reason.cause, tries: row.reason.tries } : null,
    },
    rows,
    editing,
  );
}

type Data = Record<string, unknown>;
const text = (v: unknown) => (typeof v === 'string' ? v : '');
const valuesOf = (fields: Record<string, FieldRead>) => Object.fromEntries(Object.entries(fields).map(([k, f]) => [k, f.value]));

/**
 * The read a typed read task's form region gives: the fields as the Extract step lists them, one record, when the
 * server sent no read of its own. Undefined when the step listed no field.
 */
export function asFormRead(fileId: string, fields: unknown, fileName: string | null = null): DocumentRead | undefined {
  const list = (Array.isArray(fields) ? fields : []).filter((x): x is Data => !!x && typeof x === 'object' && typeof x.key === 'string');
  if (!list.length) return undefined;
  const scored = Object.fromEntries(
    list.map((f) => [
      String(f.key),
      {
        value: f.value,
        extractedValue: f.extractedValue ?? f.value,
        confidence: typeof f.confidence === 'number' ? f.confidence : null,
        needsReview: !!f.needsReview,
        citation: (f.citation as FieldRead['citation']) ?? null,
        boxes: Array.isArray(f.boxes) ? (f.boxes as FieldRead['boxes']) : undefined,
      } satisfies FieldRead,
    ]),
  );
  const schema = list.map((f) => ({ key: String(f.key), label: text(f.label) || String(f.key), type: text(f.type) || 'text', required: !!f.required, keyField: f.keyField === true }));
  return assemble({ fileId, fileName, floor: null, schema, reason: null }, [{ values: valuesOf(scored), fields: scored }], false);
}

type Head = Pick<DocumentRead, 'fileId' | 'fileName' | 'floor' | 'schema' | 'reason'> & { extractionId?: string };

/**
 * The one place a DocumentRead is put together. Read-only, a corrected value shows the person's with what was read
 * beside it; while editing, the inputs start from the current values.
 */
function assemble(head: Head, rows: DocumentRead['records'], editing: boolean): DocumentRead {
  const anyCorrected = rows.some((r) => Object.values(r.fields).some((f) => f.corrected));
  const asRead = (r: DocumentRead['records'][number]) => ({ ...r, values: Object.fromEntries(Object.entries(r.values).map(([k, v]) => [k, r.fields[k]?.corrected ? r.fields[k].extractedValue : v])) });
  return {
    ...head,
    records: editing || !anyCorrected ? rows : rows.map(asRead),
    editable: editing,
    corrected: editing || !anyCorrected ? null : rows.map((r) => r.values),
  };
}
