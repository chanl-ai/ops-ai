/**
 * Makes a knowledge base, then adds its files. A base that was made is always returned: when its files are refused
 * the answer carries why (`addError`) instead of failing, so the screen opens the base and the person adds the files
 * again there, never a second base under a name that is now taken.
 */
export async function createBaseWithFiles<Input, Base extends { id: string }, Added>(
  kbs: { create: (input: Input) => Promise<Base>; addDocuments: (id: string, fileIds: string[], names?: Record<string, string>) => Promise<Added> },
  input: Input,
  fileIds: string[],
  names?: Record<string, string>,
): Promise<{ kb: Base; added?: Added; addError?: string }> {
  const kb = await kbs.create(input);
  if (!fileIds.length) return { kb };
  try {
    // `names` holds the folder path of each file that came with its folder, by file id.
    return { kb, added: await kbs.addDocuments(kb.id, fileIds, names) };
  } catch (e) {
    return { kb, addError: (e as Error).message };
  }
}
