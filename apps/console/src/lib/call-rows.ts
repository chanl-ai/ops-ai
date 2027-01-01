import type { Review, ReviewOption } from '@/lib/types/domain';

/**
 * The rows the server sends for the call a review waits on. A screen that offers Approve shows every one of them; a
 * row is left out only when that screen already has one with exactly the same label and value.
 */
export interface CallRow {
  label: string;
  value: string;
}

const rowKey = (r: { label: string; value: unknown }) => JSON.stringify([r.label, String(r.value ?? '')]);

/** `rows` less those `shown` already has. One shown row stands for one of `rows`, so two inputs that read alike stay two. */
export function unshownRows(rows: CallRow[], shown: { label: string; value: unknown }[]): CallRow[] {
  const left = shown.map(rowKey);
  return rows.filter((r) => {
    const at = left.indexOf(rowKey(r));
    if (at >= 0) left.splice(at, 1);
    return at < 0;
  });
}

/** The fields a reply names for a call, as rows; one with no label is named. */
export const rowsOf = (fields: unknown): CallRow[] =>
  (Array.isArray(fields) ? (fields as CallRow[]) : []).map((f) => ({ label: String(f.label || '(no name)'), value: String(f.value ?? '') }));

/** Whether a choice sends a call; one without inputs has words and no rows. */
export const sends = (o: ReviewOption) => !!(o.fields?.length || o.consequence);

/**
 * Whether a choice other than Approve sends a call. What each choice sends then stands under its name, waiting and
 * decided, and no line of the task itself says one of them.
 */
export const named = (r: Review) => (r.options ?? []).some((o) => o.name !== 'approve' && sends(o));

/**
 * The choices a screen shows with what they send: each one while the task waits, and once one is taken that one
 * alone. A declining choice that sent nothing leaves what was proposed.
 */
export function shownChoices(r: Review): ReviewOption[] {
  const choices = r.options ?? [];
  const taken = choices.filter((o) => o.name === r.option && (sends(o) || r.status === 'approved'));
  return taken.length ? taken : choices;
}

/** What approving sends: the held call's rows. The write preview's stand in only for a task that holds no call. */
export function callRows(r: Review): CallRow[] {
  const held = rowsOf(r.actionFields);
  return held.length ? held : rowsOf(r.task?.regions.find((x) => x.region === 'write_preview')?.data.fields);
}
