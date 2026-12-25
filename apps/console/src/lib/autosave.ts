import { keptEdits } from './kept-edits.ts';

/** What decides whether a waiting change may be sent now. */
export interface AutosaveState {
  /** The change waiting to be saved, as a string that differs whenever the change does; null when nothing waits. */
  waiting: string | null;
  enabled: boolean;
  /** The page is reading a newer copy; the next save would name the old one. */
  paused: boolean;
  saving: boolean;
  /** Someone else saved first: nothing is sent until the page has reloaded. */
  stale: string | null;
  /** What a save last failed on: sent again only once the change differs, or on Retry. */
  failed: string | null;
}

export const canSend = (s: AutosaveState): boolean => !!s.waiting && s.enabled && !s.paused && !s.saving && !s.stale && s.failed !== s.waiting;

/** Key order aside: the API answers an object's keys in its own order, so a key-order difference is no edit. */
const canonical = (v: unknown): string =>
  JSON.stringify(v, (_k, x: unknown) => (x && typeof x === 'object' && !Array.isArray(x) ? Object.fromEntries(Object.entries(x as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b))) : x));

const RANGE_KEYS = ['min', 'max', 'default'];

/** A temperature range as a draft or a saved copy holds it: numeric min and max, and a default or none. */
const isRange = (v: unknown): v is { min: number; max: number; default?: unknown } =>
  !!v && typeof v === 'object' && !Array.isArray(v) && typeof (v as { min?: unknown }).min === 'number' && typeof (v as { max?: unknown }).max === 'number' && Object.keys(v).every((k) => RANGE_KEYS.includes(k));

/**
 * The value with every range's default taken out where `other` holds the same range with no default, or the other way
 * round. The service answers every saved range with a default beside it (the agent's own temperature, else the lowest),
 * and a draft whose Default is empty holds none: an absent default says "the one the service fills in", so the two are
 * one value. Two ranges that each hold a default still differ by it.
 */
function withoutFilledDefault(v: unknown, other: unknown): unknown {
  if (isRange(v) && isRange(other) && (v.default === undefined || other.default === undefined)) return { min: v.min, max: v.max };
  if (Array.isArray(v) && Array.isArray(other)) return v.map((x, i) => withoutFilledDefault(x, other[i]));
  if (v && typeof v === 'object' && !Array.isArray(v) && other && typeof other === 'object' && !Array.isArray(other))
    return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, withoutFilledDefault(x, (other as Record<string, unknown>)[k])]));
  return v;
}

/** Whether two values of a draft are the same value. */
export const sameValue = (a: unknown, b: unknown): boolean => canonical(withoutFilledDefault(a, b)) === canonical(withoutFilledDefault(b, a));

/**
 * The edits to carry onto the saved version when it arrives: the fields changed after the save was sent, or null when
 * none were. The saved version redraws the form, so without this a change typed during the save is lost.
 */
export function carriedAfterSave<T extends object>(sent: T, now: T, arrived: T): T | null {
  const carried = keptEdits(sent, now, arrived);
  return JSON.stringify(carried) === JSON.stringify(arrived) ? null : carried;
}
