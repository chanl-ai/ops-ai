/** What Add files says and sends for files that came from a folder. */

import { plural } from './format.ts';

interface Upload {
  fileId?: string;
  path?: string;
}

/** The name to keep each file under, by file id: its path inside the added folder. Files keeps base names only. */
export function folderNames(uploads: Upload[]): Record<string, string> {
  return Object.fromEntries(uploads.flatMap((u) => (u.fileId && u.path ? [[u.fileId, u.path]] : [])));
}

/** A file whose content was here already: the name it was picked by, the document that holds it, and whether that one is retired. */
export interface Copy {
  name: string;
  of: string;
  retired?: boolean;
}

/** The documents a refused add would have replaced, or null when it was refused for another reason. */
export function wouldReplace(e: unknown): string[] | null {
  const { code, details } = (e ?? {}) as { code?: string; details?: { names?: unknown } };
  return code === 'would_replace' && Array.isArray(details?.names) ? details.names.map(String) : null;
}

/** The added files whose content was here already. */
export function copiesOf(files: { fileId: string; name: string; alreadyHeld?: boolean | null; retired?: boolean | null }[], picked: Record<string, string>): Copy[] {
  return files.filter((f) => f.alreadyHeld).map((f) => ({ name: picked[f.fileId] ?? f.name, of: f.name, ...(f.retired ? { retired: true } : {}) }));
}

/** The toast after Add files: a file that took the place of a document of the same name is not counted as added. */
export function addedSummary(
  files: { name: string; replaced?: boolean; beside?: string | null }[],
  kbName: string,
): { title: string; replaced?: string; beside?: string } {
  const replaced = files.filter((f) => f.replaced).map((f) => f.name);
  const added = files.length - replaced.length;
  const title = added ? `Added ${plural(added, 'file')} to ${kbName}` : `Replaced ${plural(replaced.length, 'document')} in ${kbName}`;
  const beside = files.flatMap((f) => (f.beside ? [`${f.beside} was added before without its folder and still answers beside ${f.name}. Remove it in Documents if it is the same document.`] : []));
  return {
    title,
    replaced: replaced.length ? `${replaced.join(', ')} replaced the document of the same name.` : undefined,
    ...(beside.length ? { beside: beside.join(' ') } : {}),
  };
}
