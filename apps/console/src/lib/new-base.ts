/**
 * Makes a knowledge base, then adds its files. A base that was made is always returned: when its files are refused
 * the answer carries why (`addError`) instead of failing, so the screen opens the base and the person adds the files
 * again there, never a second base under a name that is now taken.
 */
export async function createBaseWithFiles<Input, Base extends { id: string }, Added>(
  kbs: { create: (input: Input) => Promise<Base>; addDocuments: (id: string, fileIds: string[]) => Promise<Added> },
  input: Input,
  fileIds: string[],
): Promise<{ kb: Base; added?: Added; addError?: string }> {
  const kb = await kbs.create(input);
  if (!fileIds.length) return { kb };
  try {
    return { kb, added: await kbs.addDocuments(kb.id, fileIds) };
  } catch (e) {
    return { kb, addError: (e as Error).message };
  }
}

/**
 * A record a form makes before a second write that may fail: made once and kept in `kept`, so pressing the button
 * again retries only the write that failed instead of making the record twice.
 */
export async function madeOnce<T>(kept: { current: T | null }, make: () => Promise<T>): Promise<T> {
  return (kept.current ??= await make());
}
