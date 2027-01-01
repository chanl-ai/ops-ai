import { slugify } from '../../lib/validation/names.ts';

type Titled = { title: string; docType?: string | null; path?: string | null };

const same = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();
const isPage = (d: Titled) => d.docType === 'typed';

/**
 * The name a page of this title is stored under: the service names a page from its title the same way (kb-service
 * `add_page`), and a page of that name is the one a save writes the next version of. Until a route answers what a
 * title would replace, this is the one place the console spells that name.
 */
export const pageName = (title: string): string => `${slugify(title, { width: 200, sep: '_' }) || 'page'}.md`;

/**
 * The page a save under `title` would replace, from what a search of the base or source found: the page stored under
 * that title's name, else a page with the same title stored under another name (it is replaced under its own).
 */
export function pageToReplace<T extends Titled>(found: readonly T[], title: string): T | null {
  const pages = found.filter(isPage);
  return pages.find((d) => d.path === pageName(title)) ?? pages.find((d) => same(d.title, title)) ?? null;
}

/**
 * Whether a new page's title is already in the base, from the documents a search for it found: `page` when a typed
 * page has it (saving writes that page's next version), `document` when only another kind of document has it (the
 * page is added beside it), else null. Asked before saving so nothing is replaced unseen.
 */
export function titleClash(found: readonly Titled[], title: string): 'page' | 'document' | null {
  if (pageToReplace(found, title)) return 'page';
  return found.some((d) => same(d.title, title)) ? 'document' : null;
}

/**
 * What an Add page dialog asks before it saves: the list is searched by the title and by the name a page of that
 * title is stored under (a title that differs only in marks is found by the second), and the answer is whether a
 * page or a document is in the way and which page a save would replace.
 */
export async function lookUpTitle<T extends Titled>(find: (search: string) => Promise<{ data: readonly T[] }>, title: string): Promise<{ clash: 'page' | 'document' | null; page: T | null }> {
  const found = (await Promise.all([find(title), find(pageName(title))])).flatMap((f) => [...f.data]);
  return { clash: titleClash(found, title), page: pageToReplace(found, title) };
}
