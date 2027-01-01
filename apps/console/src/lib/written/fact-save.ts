/** Why a fact's value was not saved, in the words the box shows, and the note for one its kind cannot read. */
export type FactNotSaved = { why: string } | { /** What was written meanwhile. */ theirs: string; /** The revision that keeping mine is sent over. */ seen: number };

export function factNotSaved(error: unknown, name: string): FactNotSaved {
  const { status, code, details } = error as { status?: number; code?: string; details?: { revision?: number; field?: string; pieces?: { id?: string; value?: unknown }[] } };
  if (code === 'stale_piece' && details?.revision !== undefined) {
    const theirs = details.pieces?.find((piece) => piece.id === `field.${name}`)?.value;
    return { theirs: typeof theirs === 'string' ? theirs : '', seen: details.revision };
  }
  if (status === 422) return { why: details?.field === 'value' ? 'That can’t be saved as a value. Use one line of up to 500 characters.' : 'This fact can’t be saved. A document holds up to 50 facts.' };
  if (status === 403 || status === 404) return { why: 'You can no longer edit this document.' };
  return { why: 'Couldn’t save. Check the connection and try again.' };
}

/**
 * Puts a fact's earlier value `to` back over the newest revision. Where it no longer holds `from`, someone has written it
 * since: nothing is sent, and what it holds is returned.
 */
export async function undoFact(
  calls: { read: () => Promise<{ revision: number; fields?: Record<string, string> }>; write: (value: string, seen: number) => Promise<unknown> },
  { name, from, to }: { name: string; from: string; to: string },
): Promise<{ theirs: string; seen: number } | null> {
  const now = await calls.read();
  const held = now.fields?.[name] ?? '';
  if (held !== from) return { theirs: held, seen: now.revision };
  await calls.write(to, now.revision);
  return null;
}

const READS_AS: Record<string, string> = { number: 'a number', money: 'a number', rate: 'a number', date: 'a date', boolean: 'yes or no', enum: 'one of the choices' };

const EXAMPLE: Record<string, string> = { number: 'e.g. 12', money: 'e.g. $250,000', rate: 'e.g. 6.5%', date: 'e.g. March 1, 2027', text: 'Type here' };

/** What an empty box shows: how a value of this kind is written. */
export const exampleOf = (kind: string) => EXAMPLE[kind] ?? EXAMPLE.text;

export const unreadNote = (kind: string) => `This doesn’t read as ${READS_AS[kind] ?? 'expected'}. It is kept as typed.`;
