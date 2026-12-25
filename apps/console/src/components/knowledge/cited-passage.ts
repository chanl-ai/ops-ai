/** Where a citation opens: its document, at the cited page, and at the cited passage when the citation names one. */
export interface CitedPassage {
  id: string;
  page?: number;
  piece?: { number: number; version: string };
}

/**
 * What a pressed citation opens, or null for a citation that names no document. A passage is found by its number in
 * one version of the document, so the passage is named only when the citation carries both.
 */
export function citedPassage(c: { documentId?: string | null; page?: number | null; pieceNumber?: number | null; version?: string | null }): CitedPassage | null {
  if (!c.documentId) return null;
  return {
    id: c.documentId,
    ...(c.page ? { page: c.page } : {}),
    ...(c.pieceNumber && c.version ? { piece: { number: c.pieceNumber, version: c.version } } : {}),
  };
}
