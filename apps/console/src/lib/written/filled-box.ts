export const CHANGED_ELSEWHERE = 'Changed elsewhere while this box was open. Apply again to use yours, or Cancel to keep theirs.';

/**
 * What applying a box that was filled on opening does, from what it showed, what it holds now and what is stored by
 * then: a box left as it was writes nothing, and one changed here and elsewhere asks before it writes over.
 */
export function onApply(shown: unknown, typed: unknown, stored: unknown): 'nothing' | 'changedElsewhere' | 'write' {
  const [was, mine, now] = [shown, typed, stored].map((v) => JSON.stringify(v));
  if (mine === was) return 'nothing';
  return now === was || now === mine ? 'write' : 'changedElsewhere';
}

/** The link box: the same, on addresses, where applying it unchanged also links the rest of a selection. */
export function onApplyLink(shown: string, href: string, stored: string, selected: boolean): ReturnType<typeof onApply> {
  if (!shown && !stored) return 'write';
  // Removed elsewhere: said even of an untouched box, which would otherwise close on a link that is gone.
  if (!stored) return 'changedElsewhere';
  const does = onApply(shown, href, stored);
  return does === 'nothing' && selected && stored === shown ? 'write' : does;
}
