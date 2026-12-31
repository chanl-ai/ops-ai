import type { WrittenRecord } from '../types/written.ts';

import { pictureOf } from './zone-picture.ts';

/** What a template made from the document leaves behind: its facts' values, and whether it has figures and pictures. */
export function leftOut({ pieces, page, fields, fieldInfo }: WrittenRecord) {
  const facts = Object.entries(fields ?? {}).flatMap(([name, value]) => (value ? [{ name, label: fieldInfo?.[name]?.label || name, value }] : []));
  const zones = [page.header, page.footer, page.firstHeader, page.firstFooter];
  return {
    facts,
    figures: pieces.some((p) => p.kind === 'chart' || (p.kind === 'table' && p.rows.some((row) => row.slice(1).some((cell) => /\d/.test(cell))))),
    pictures: pieces.some((p) => p.kind === 'image' || (p.kind === 'cover' && !!(p.pictureFileId || p.logoFileId))) || zones.some((zone) => zone && pictureOf(zone)),
  };
}
