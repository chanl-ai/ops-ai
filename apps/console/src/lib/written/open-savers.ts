/**
 * The documents open on this screen and how each stores what was typed in it. An action on the stored document, such as
 * Undo under a reply, stores that first, so it acts on what the person sees.
 */

/** Resolves true once everything typed is stored. */
type Save = () => Promise<boolean>;

const open = new Map<string, Set<Save>>();

export function holdOpen(id: string, save: Save): () => void {
  const saves = open.get(id) ?? new Set<Save>();
  open.set(id, saves.add(save));
  return () => {
    saves.delete(save);
    if (!saves.size && open.get(id) === saves) open.delete(id);
  };
}

export const NOT_SAVED = 'What you typed in this document is not saved yet. Save or settle it in the document, then try again.';

/** Runs `act` once every open copy of the document is stored, and not at all when one cannot be. */
export async function afterSaving<T>(id: string, act: () => Promise<T>): Promise<T> {
  const stored = await Promise.all([...(open.get(id) ?? [])].map((save) => save()));
  if (!stored.every(Boolean)) throw new Error(NOT_SAVED);
  return act();
}
