import type { DocumentField, DocumentTypeTryEstimate, DocumentTypeVersion, DocumentTypeVersionInput, ReadingTier } from '@/lib/types/document-types';

/** How a date that can be read both ways is read, in the words of the edit page, the create dialog and the type's page. */
export const DATE_ORDER_LABEL = { DMY: 'Day first: 03/04/2026 is 3 April', MDY: 'Month first: 03/04/2026 is March 4' } as const;
export type DateOrder = keyof typeof DATE_ORDER_LABEL;
export const TIER_NAME: Record<ReadingTier, string> = { fast: 'Fast', accurate: 'Accurate' };
export const TIER_LABEL: Record<ReadingTier, string> = { fast: 'Fast: reads the text', accurate: 'Accurate: also shows the model the pages' };
export const INSTRUCTIONS_MAX = 4000;
/** The model calls an estimate counts. Accurate reads each page with a call of its own, and how many pages is not known before. */
export const callsText = (e: Pick<DocumentTypeTryEstimate, 'calls' | 'maxCalls' | 'readingTier'>) =>
  `${e.calls} to ${e.maxCalls} model calls${e.readingTier === 'accurate' ? ' and 1 a page' : ''}`;

/** A version being changed on the edit page. Percents stay text, so a half-typed one is kept. */
export interface TypeDraft {
  instructions: string;
  dateOrder: DateOrder;
  /** `team` reads at the team's default. */
  readingTier: ReadingTier | 'team';
  many: boolean;
  reviewBelow: string;
  note: string;
  fields: DocumentField[];
}

/** A confidence of 0 to 1, as the service keeps it, in percent: every digit kept, without the ones multiplying adds. */
export const percentText = (n: number | null | undefined) => (n == null ? '' : String(Number((n * 100).toPrecision(12))));
/** A typed percent as a confidence: null when empty, undefined when it is not between 0 and 100. */
export function confidenceOf(text: string): number | null | undefined {
  const t = text.trim().replace(/\s*%$/, '');
  if (!t) return null;
  const n = Number(t);
  return n >= 0 && n <= 100 ? Number((n / 100).toPrecision(12)) : undefined;
}

export const draftOf = (v: DocumentTypeVersion): TypeDraft => ({
  instructions: v.instructions ?? '',
  dateOrder: v.dateOrder,
  readingTier: v.readingTier ?? 'team',
  many: v.many,
  reviewBelow: percentText(v.reviewBelow),
  note: '',
  fields: v.fields,
});

/** A field without what says nothing (an empty note, an unticked box, the default type), its keys in one order, so equal fields read equal. */
const plain = (f: DocumentField): string =>
  JSON.stringify(
    Object.entries(f)
      .filter(([k, v]) => k !== 'fields' && !(k === 'type' && v === 'text') && v != null && v !== false && v !== '' && !(Array.isArray(v) && !v.length))
      .sort(([a], [b]) => a.localeCompare(b)),
  ) + (f.fields ?? []).map(plain).join();

/** What the draft changes: names of settings, `field:<key>` for a field changed or added, `removed:<key>`. */
export function changesOf(d: TypeDraft, from: DocumentTypeVersion): Set<string> {
  const was = draftOf(from);
  const out = new Set<string>();
  for (const k of ['instructions', 'dateOrder', 'readingTier', 'many', 'reviewBelow'] as const) if (d[k] !== was[k]) out.add(k);
  const before = new Map(was.fields.map((f) => [f.key, plain(f)]));
  for (const f of d.fields) if (before.get(f.key) !== plain(f)) out.add(`field:${f.key}`);
  const kept = new Set(d.fields.map((f) => f.key));
  for (const key of before.keys()) if (!kept.has(key)) out.add(`removed:${key}`);
  return out;
}

export const draftError = (d: TypeDraft) => ({
  reviewBelow: confidenceOf(d.reviewBelow) === undefined ? 'Enter a percent from 0 to 100.' : undefined,
  instructions: d.instructions.length > INSTRUCTIONS_MAX ? `Up to ${INSTRUCTIONS_MAX.toLocaleString('en-US')} characters.` : undefined,
});

/**
 * The version as the service takes it, for saving. Every setting on the page is sent, since one left out is carried from
 * the newest version, which may not be the one on screen. Checks and
 * layouts are not on the page and carry from the newest, except a check on a field that is gone (dropped) and a layout
 * reading one (no longer used).
 */
export function inputOf(d: TypeDraft): DocumentTypeVersionInput {
  return {
    fields: d.fields,
    instructions: d.instructions.trim(),
    dateOrder: d.dateOrder,
    readingTier: d.readingTier === 'team' ? null : d.readingTier,
    many: d.many,
    reviewBelow: confidenceOf(d.reviewBelow) ?? null,
    ...(d.note.trim() ? { note: d.note.trim() } : {}),
  };
}
