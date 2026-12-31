/**
 * The service sends only the parts that moved (changes since, a save's answer, a refusal) with every part's id in order.
 * These put them over the copy already held.
 */
import type { StoredPiece, WrittenChanges, WrittenItem } from '../types/written.ts';

/**
 * Every part in order: a changed one as sent, any other as held. A title or page settings sent among the parts are not
 * in `ids`, so they are not taken for parts. Null when a part is neither sent nor held, and the whole item must be read.
 */
export function wholeFrom(ids: string[], sent: StoredPiece[], held: StoredPiece[]): StoredPiece[] | null {
  const by = new Map([...held, ...sent].map((p) => [p.id, p]));
  const out = ids.map((id) => by.get(id));
  return out.every(Boolean) ? (out as StoredPiece[]) : null;
}

export type Said = Partial<Pick<WrittenItem, 'title' | 'page' | 'toFill'>>;

/** The title and page settings an answer or a refusal carries, among its parts under the ids `title` and `page`. */
export function saidOf(sent: readonly { id?: string | null }[]): Said {
  const said: Said = {};
  for (const part of sent) {
    if (part.id === 'title' && 'title' in part) said.title = part.title as WrittenItem['title'];
    if (part.id === 'page' && 'page' in part) said.page = part.page as WrittenItem['page'];
  }
  return said;
}

/** The held item brought up to date; the same object when nothing moved, null when the whole item must be read. */
export function withChanges<T extends WrittenItem>(item: T, changes: WrittenChanges): T | null {
  // What the person may do is answered every time, also when no part moved.
  const allowed = changes.can ? { can: changes.can, mayEdit: changes.can.edit.ok } : null;
  if (!changes.changed || changes.revision < item.revision) {
    if (!allowed || (allowed.mayEdit === item.mayEdit && JSON.stringify(allowed.can) === JSON.stringify(item.can))) return item;
    return { ...item, ...allowed } as T;
  }
  const pieces = changes.ids ? wholeFrom(changes.ids, (changes.pieces ?? []) as StoredPiece[], item.pieces) : null;
  if (!pieces) return null;
  const sent = (changes.pieces ?? []) as { id?: string | null; theme?: WrittenItem['theme']; value?: string }[];
  const look = sent.find((p) => p.id === 'theme')?.theme;
  const written = new Set(changes.others ?? []);
  // Every part written again with no look among them: the service answers the whole this way once it has lost count of
  // what was saved since, and a look removed meanwhile would not be named.
  if (item.theme && !look && !written.has('theme') && changes.ids!.every((id) => written.has(id))) return null;
  const theme = look ?? (written.has('theme') ? null : item.theme);
  // A fact is listed in `fieldInfo` while the document has it, and in `fields` once it has a value.
  const info = changes.fieldInfo ?? item.fieldInfo;
  const fields = Object.fromEntries(
    Object.entries(info ?? {}).flatMap(([name, fact]) => {
      // A removed fact the text still names stays listed, as missing.
      const value = fact.missing ? undefined : (sent.find((p) => p.id === `field.${name}`)?.value ?? item.fields?.[name]);
      return value ? [[name, value]] : [];
    }),
  );
  return { ...item, ...allowed, revision: changes.revision, version: changes.version ?? item.version, updatedAt: changes.updatedAt ?? item.updatedAt, title: changes.title ?? item.title, page: changes.page ?? item.page, toFill: changes.toFill ?? item.toFill, theme, fields, fieldInfo: info, ...(changes.sources ? { sources: changes.sources } : {}), pieces } as T;
}
