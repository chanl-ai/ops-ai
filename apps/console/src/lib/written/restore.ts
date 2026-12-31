/**
 * Going back to a version. What is typed and not yet stored is stored first, so it stays in a version of its own; null
 * when it could not be, and then nothing is asked of the service.
 */
export async function goBack<T>(save: () => Promise<boolean>, restore: () => Promise<T>): Promise<T | null> {
  return (await save()) ? restore() : null;
}
