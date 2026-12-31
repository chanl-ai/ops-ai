/**
 * The blocks of a document that are stored as parts, in the order the service reads them: each top block, and after a
 * `columns` block what stands in its columns, column by column.
 */
import type { Node as PmNode } from '@tiptap/pm/model';
import type { EditorState, Transaction } from '@tiptap/pm/state';
import { nanoid } from 'nanoid';

/** Where a block stands in columns: the key of the `columns` block and which column, from 0. */
export interface Within {
  parent: string;
  column: number;
}

export function eachBlock(doc: PmNode, visit: (node: PmNode, pos: number, within?: Within) => void): void {
  doc.forEach((node, pos) => {
    visit(node, pos);
    if (node.type.name !== 'columns') return;
    const parent = node.attrs.key as string;
    node.forEach((column, at, index) => column.forEach((child, offset) => visit(child, pos + 1 + at + 1 + offset, { parent, column: index })));
  });
}

/**
 * Gives a key to every block without one, and to every later block of a key already met; null when none needs it. A
 * save sends by key, so two blocks of one key would be two replacements of one piece, the first one's words written over,
 * and a block with no key cannot be placed by a merge.
 */
export function keyedApart(state: EditorState): Transaction | null {
  const seen = new Set<string>();
  const tr = state.tr;
  eachBlock(state.doc, (node, pos) => {
    const key = node.attrs.key as string | null;
    if (!key || seen.has(key)) tr.setNodeAttribute(pos, 'key', nanoid());
    else seen.add(key);
  });
  return tr.docChanged ? tr.setStoredMarks(state.storedMarks).setMeta('addToHistory', false) : null;
}
