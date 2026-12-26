/**
 * A form's unsaved edits carried onto a newer saved copy. When someone else saves first, the page reads their copy;
 * each field the person changed since their own last read keeps the person's value, and every other field takes the
 * newer copy's. Fields are compared whole, so two people who changed the same field leave the person's value in it.
 */
export function keptEdits<T extends object>(readBefore: T, edited: T, newer: T): T {
  const out = { ...newer };
  for (const k of Object.keys(edited) as (keyof T)[]) if (JSON.stringify(edited[k]) !== JSON.stringify(readBefore[k])) out[k] = edited[k];
  return out;
}

const group = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

/**
 * As `keptEdits`, for a form whose fields may each hold a group of settings (limits, guardrails): a field that is a
 * group in all three copies is carried setting by setting, so a person who changed one limit keeps it and takes the
 * other person's change to another limit. Carried whole, the group would put the other person's settings back as
 * they were before their save.
 */
export function keptEditsByGroup<T extends object>(readBefore: T, edited: T, newer: T): T {
  const out = keptEdits(readBefore, edited, newer);
  for (const k of Object.keys(edited) as (keyof T)[]) {
    const [before, mine, theirs] = [readBefore[k], edited[k], newer[k]];
    if (!group(before) || !group(mine) || !group(theirs)) continue;
    // A setting the person took out of the group (a model setting reset) stays out, whatever the newer copy holds.
    const carried: Record<string, unknown> = withoutRemoved(before, mine, keptEdits(before, mine, theirs));
    // A setting that is itself a group in all three copies (a range of lowest, default and highest) is carried key by
    // key too: the key the person changed keeps their value, one they took out stays out, and a key they left alone
    // takes the newer copy's, such as the default the service puts beside a saved range.
    for (const s of Object.keys(mine)) {
      const [b, m, t] = [before[s], mine[s], theirs[s]];
      if (group(b) && group(m) && group(t)) carried[s] = withoutRemoved(b, m, keptEdits(b, m, t));
    }
    out[k] = carried as T[keyof T];
  }
  return out;
}

/** `carried` without the keys the person took out of the copy they read. */
function withoutRemoved(before: Record<string, unknown>, mine: Record<string, unknown>, carried: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(carried).filter(([k]) => !(k in before) || k in mine));
}

/** A form's edits and the saved copy they were made on, held by a page while its form is drawn again. */
export interface Carried<T> {
  readBefore: T;
  edited: T;
}
