/** A picture's width, a share of the text's as the Word file has it, and its side. Its height follows its shape. */
import type { EditorState, Transaction } from '@tiptap/pm/state';

import type { Kept } from './kept-fields.ts';

export type Side = 'left' | 'center' | 'right';

export const PICTURE_SIZES = [
  { id: 'small', label: 'Small', width: 25 },
  { id: 'medium', label: 'Medium', width: 50 },
  { id: 'large', label: 'Large', width: 75 },
  { id: 'full', label: 'Full width', width: 100 },
];

/** A picture this much taller than the text is wide still stands on one page of either paper size. */
const TALLEST = 1.35;

/** The nearest width the picture can have: what the service takes, and no taller than a page. `shape` is height over width. */
export function fitWidth(percent: number, shape: number): number {
  const most = shape > 0 ? Math.max(10, Math.min(100, Math.floor((TALLEST * 100) / shape))) : 100;
  return Math.max(10, Math.min(most, Math.round(percent)));
}

/**
 * The width after a corner is dragged `moved` to the right, in the same pixels as `width` and `column`. A centred picture
 * grows on both sides, so its corner keeps under the pointer at twice the change.
 */
export function draggedWidth({ width, moved, corner, align, column, shape }: { width: number; moved: number; corner: 'left' | 'right'; align: Side; column: number; shape: number }): number {
  const grown = (corner === 'right' ? moved : -moved) * (align === 'center' ? 2 : 1);
  return fitWidth(((width + grown) * 100) / column, shape);
}

/**
 * The picture at `pos` given another width or side; its caption and the rest stay. One attribute is set, not the node
 * replaced, so the picture stays chosen and keeps its handles.
 */
export function sized(state: EditorState, pos: number, change: { width?: number; align?: Side }): Transaction {
  const kept = state.doc.nodeAt(pos)!.attrs.kept as Kept | null;
  return state.tr.setNodeAttribute(pos, 'kept', { ...kept, kind: 'image', attrs: { ...(kept?.attrs as object | undefined), ...change } });
}
