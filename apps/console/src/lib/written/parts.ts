/**
 * The parts made of short fields: key figures (tiles), facts (rows) and a signature block (parties). Each change is a
 * transaction over the state, so the keys, the menus and `node --test` use the same one.
 */
import type { EditorState, Transaction } from '@tiptap/pm/state';
import { Selection, TextSelection } from '@tiptap/pm/state';

/** How many tiles, rows or parties each may hold, as the files service limits them. */
export const PARTS = {
  figures: { item: 'figureTile', word: 'tile', min: 2, max: 4 },
  facts: { item: 'factRow', word: 'row', min: 1, max: 50 },
  signature: { item: 'party', word: 'party', min: 1, max: 4 },
  // A cover's words are one item of three lines, so Enter, Backspace and Tab move among them as in any part.
  cover: { item: 'coverWords', word: '', min: 1, max: 1 },
} as const;
export type PartName = keyof typeof PARTS;

/** The part the cursor is typing in, or null. */
export function partAt({ selection }: EditorState) {
  const { $from } = selection;
  if ($from.depth < 3) return null;
  const node = $from.node(1);
  const name = node.type.name;
  if (!(name in PARTS)) return null;
  const rule = PARTS[name as PartName];
  return { ...rule, name: name as PartName, node, pos: $from.before(1), canAdd: node.childCount < rule.max, canRemove: node.childCount > rule.min };
}

/** A new tile, row or party after the one the cursor is in, with the cursor in it. */
export function addItem(state: EditorState): Transaction | null {
  const part = partAt(state);
  if (!part?.canAdd) return null;
  const at = state.selection.$from.after(2);
  const tr = state.tr.insert(at, state.schema.nodes[part.item].createAndFill()!);
  return tr.setSelection(TextSelection.create(tr.doc, at + 2)).scrollIntoView();
}

export function removeItem(state: EditorState): Transaction | null {
  const part = partAt(state);
  if (!part?.canRemove) return null;
  const { $from } = state.selection;
  const first = $from.index(1) === 0;
  const tr = state.tr.delete($from.before(2), $from.after(2));
  return tr.setSelection(Selection.near(tr.doc.resolve(tr.mapping.map($from.before(2))), first ? 1 : -1)).scrollIntoView();
}

/** Whether the cursor is in a line that holds no break. A break put there anyway would cut its row into two. */
export function breaksNoLine({ schema, selection: { $from } }: EditorState): boolean {
  return $from.parent.isTextblock && !$from.parent.canReplaceWith($from.index(), $from.index(), schema.nodes.hardBreak!);
}

/** The cursor at the end of the next or the last field of the part; null past either end. */
export function moveField(state: EditorState, by: -1 | 1): Transaction | null {
  const part = partAt(state);
  if (!part) return null;
  const fields: { from: number; to: number }[] = [];
  part.node.descendants((node, offset) => {
    if (!node.isTextblock) return true;
    const from = part.pos + offset + 2;
    fields.push({ from, to: from + node.content.size });
    return false;
  });
  const { from } = state.selection;
  const target = fields[fields.findIndex((f) => from >= f.from && from <= f.to) + by];
  return target ? state.tr.setSelection(TextSelection.create(state.doc, target.to)).scrollIntoView() : null;
}

/** Enter: a new row of facts, else on to the next field. A field is never split. Null outside these parts. */
export function enterInPart(state: EditorState): Transaction | null {
  const part = partAt(state);
  if (!part) return null;
  return (part.name === 'facts' ? addItem(state) : moveField(state, 1)) ?? state.tr;
}

/** Backspace at the start of a field: an empty row of facts goes, and no field is ever joined to another. */
export function backspaceInPart(state: EditorState): Transaction | null {
  const part = partAt(state);
  const { $from, empty } = state.selection;
  if (!part || !empty || $from.parentOffset > 0) return null;
  const rowEmpty = part.name === 'facts' && $from.node(2).textContent === '';
  return (rowEmpty ? removeItem(state) : null) ?? moveField(state, -1) ?? state.tr;
}

/** Delete at the end of a field does nothing, so the next one is not pulled in. */
export function deleteInPart(state: EditorState): Transaction | null {
  const { $from, empty } = state.selection;
  return partAt(state) && empty && $from.parentOffset === $from.parent.content.size ? state.tr : null;
}
