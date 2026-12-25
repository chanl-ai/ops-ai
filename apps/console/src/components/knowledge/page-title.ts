type Titled = { title: string; docType?: string | null };

const same = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();

/**
 * Whether a new page's title is already in the base, from the documents a search for it found: `page` when a typed
 * page has it (saving writes that page's next version), `document` when only another kind of document has it (the
 * page is added beside it), else null. Asked before saving so nothing is replaced unseen.
 */
export function titleClash(found: readonly Titled[], title: string): 'page' | 'document' | null {
  const hits = found.filter((d) => same(d.title, title));
  if (hits.some((d) => d.docType === 'typed')) return 'page';
  return hits.length ? 'document' : null;
}
