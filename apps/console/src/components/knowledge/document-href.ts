/**
 * The document view of an item, opened at `page` when a citation names one, with passage `piece` marked when a found
 * passage names it. The passage number is the piece's number on the document's pieces tab, counted from 1.
 */
export function documentHref(id: string, page?: number, piece?: number): string {
  const query = new URLSearchParams();
  if (page) query.set('page', String(page));
  if (piece) query.set('piece', String(piece));
  const asked = query.toString();
  return `/data/knowledge/documents/${id}${asked ? `?${asked}` : ''}`;
}
