import { amountOf } from './amounts.ts';
import type { DocumentRead, FieldRead, ReadField } from './types/domain';
import type { Extraction } from './types/extractions';
import type { FileData } from './types/files';

const pct = (n: number) => `${Math.floor(n * 100)}%`;

/** Whether a value holds something: not null or blank text, and for a list or group at least one value inside it (the server's rule for a filled field). */
function hasValue(v: unknown): boolean {
  if (v === null || v === undefined) return false;
  if (typeof v === 'string') return v.trim() !== '';
  if (Array.isArray(v)) return v.some(hasValue);
  if (typeof v === 'object') return Object.values(v as Record<string, unknown>).some(hasValue);
  return true;
}

/**
 * What Approve waits for on a read no model reply answered: "Fill 2 required fields first: Debtor, Case number.", each
 * required field counted empty in any record until the reviewer types into it (`edits`, by record then field key).
 * Undefined for any other read, whose refusal under a team's `every` choice comes from the server, and once every
 * required field has a value.
 */
export function requiredFieldsBlock(read: DocumentRead | null | undefined, edits: Record<number, Record<string, string>>): string | undefined {
  if (!read?.reason) return undefined;
  const labels = read.schema.filter((f) => f.required && read.records.some((r, i) => !hasValue(edits[i]?.[f.key] ?? r.values[f.key]))).map((f) => f.label);
  return labels.length ? `Fill ${labels.length === 1 ? '1 required field' : `${labels.length} required fields`} first: ${labels.join(', ')}.` : undefined;
}

/** Whether a text typed into a money field is an amount the server reads the same way; an emptied field is fine. */
export const amountTyped = (field: ReadField | undefined, text: string) => field?.type !== 'money' || !text.trim() || amountOf(text) !== null;

/** What a save waits for while a money field holds a text that is no amount: "Type Total as an amount first, such as 1250.50." */
export function amountsBlock(read: DocumentRead | null | undefined, edits: Record<number, Record<string, string>>): string | undefined {
  const labels = (read?.schema ?? []).filter((f) => Object.values(edits).some((e) => !amountTyped(f, e[f.key] ?? ''))).map((f) => f.label);
  return labels.length ? `Type ${labels.join(' and ')} as ${labels.length === 1 ? 'an amount' : 'amounts'} first, such as 1250.50.` : undefined;
}

/** The `kind` of a citation whose value was typed into a fillable form, not read from a page (documents-service's `forms_map`). */
export const FORM_FIELD = 'form_field';

/**
 * What a field's citation says it came from, in words: "Form field: Full name" for a value typed into a fillable form,
 * the quote for a value read from the page. Null when the citation names neither, so no source line is drawn.
 */
export function citationSource(citation: FieldRead['citation'] | undefined): string | null {
  if (!citation) return null;
  if (citation.kind === FORM_FIELD) return citation.name?.trim() ? `Form field: ${citation.name.trim()}` : 'Form field';
  return citation.quote?.trim() ? citation.quote : null;
}

/** The words a true-or-false field reads as true and as false: the server's `BOOLEAN_WORDS` (ops_contracts.field_values). */
const TRUE_WORDS = ['true', 'yes', 'checked'];
const FALSE_WORDS = ['false', 'no'];

/** What a typed correction sends: numbers, money and rates as numbers (a rate keeps the percentage typed, never 0.214 for 21.4%), a true-or-false field as a real true or false, an emptied field as null, everything else as text. */
export function typed(field: ReadField | undefined, text: string): unknown {
  if (!text.trim()) return null;
  if (field?.type === 'money') return amountOf(text) ?? text;
  if (field && (field.type === 'number' || field.type === 'rate')) {
    const n = Number(text.replace(/[^\d.-]/g, ''));
    return Number.isFinite(n) ? n : text;
  }
  if (field?.type === 'boolean') {
    // Any other word goes as typed, so the server refuses it by name instead of the console guessing.
    const word = text.trim().toLowerCase();
    if (TRUE_WORDS.includes(word)) return true;
    if (FALSE_WORDS.includes(word)) return false;
  }
  return text;
}

/** The whole records list Approve sends as `inputs.edited`: each record's values with the reviewer's changes; untouched values go back as read. */
export function correctedRecords(read: DocumentRead, edits: Record<number, Record<string, string>>): { values: Record<string, unknown> }[] {
  const byKey = new Map(read.schema.map((f) => [f.key, f]));
  return read.records.map((r, i) => {
    const changed = Object.fromEntries(Object.entries(edits[i] ?? {}).map(([k, text]) => [k, typed(byKey.get(k), text)]));
    return { values: { ...r.values, ...changed } };
  });
}

/**
 * Why a read waits for a person, in one line: each field it marked for a check and what marked it (read under the
 * floor, a type rule it broke, not found), or that Detect matched no type. Null when the read marked nothing, so the
 * page never says a person is needed without saying why.
 */
export function waitReason(read: Extraction | null | undefined): string | null {
  const keys = read?.needsReview ?? [];
  if (!read || keys.length === 0) return null;
  if (read.reason?.code === 'incomplete_reply') return `the model did not finish reading it, so ${keys.join(', ')} must be typed`;
  if (keys.includes('documentType')) return 'the file matched none of the team’s document types';
  const floor = read.floor ?? null;
  const parts = keys.map((key) => {
    const f = read.fields?.[String(key)];
    if (!f) return `${key} needs a check`;
    if (f.rejected) return `${key} broke a rule (${f.rejected})`;
    if (f.value === null || f.value === undefined || f.confidence === null) return `${key} was not found`;
    return floor !== null && f.confidence < floor
      ? `${key} was read with ${pct(f.confidence)} confidence, under the ${pct(floor)} floor`
      : `${key} was read with ${pct(f.confidence)} confidence, under its type's threshold`;
  });
  return parts.join('; ');
}

/**
 * The header's line for a read that saved nothing on the file: a proposed read (no type yet, so nothing is recorded)
 * or a full-text read. Null when the file has its own Read as, or was never read.
 */
export function readBadge(data: FileData | null | undefined, latest: Extraction | null | undefined, textRead = false): string | null {
  if (data) return null;
  if (latest?.status === 'done' && latest.proposal) return 'Fields proposed · not saved as a type';
  if ((latest?.status === 'done' && typeof latest.text === 'string') || textRead) return 'Read as full text';
  return null;
}
