/** What the insert bar and the keyboard do to a whole block of a document. */
import type { Editor, JSONContent } from '@tiptap/core';
import type { Node as PmNode } from '@tiptap/pm/model';
import { NodeSelection, Selection, TextSelection, type EditorState, type Transaction } from '@tiptap/pm/state';

import { settingsOf } from './drawn.ts';
import { isFieldName } from './inline.ts';
import { PARTS, type PartName } from './parts.ts';
import { eachBlock } from './walk.ts';

/** A block that is selected whole: an atom, or a chart with its lines. */
export const pickedWhole = (node: { isAtom: boolean; type: { name: string } }) => node.isAtom || node.type.name === 'chartBlock';

/** The block the cursor is in: a top one, or in columns the one in its column. `list` is what holds it. */
export function blockAt({ selection }: EditorState) {
  const { $from } = selection;
  const inColumn = $from.depth >= 2 && $from.node(2).type.name === 'column';
  const depth = inColumn ? 2 : 0;
  const list = $from.node(depth);
  const index = Math.min($from.index(depth), list.childCount - 1);
  let pos = $from.start(depth);
  for (let i = 0; i < index; i++) pos += list.child(i).nodeSize;
  return { index, pos, node: list.child(index), list, inColumn };
}

/** The most parts one column holds, as the files service limits them. */
const IN_A_COLUMN = 10;

/**
 * What a column cannot hold, a callout or a part past the tenth, moved to stand under the columns, where it is stored as
 * it is. A paste or a drop brings either in, and left there the service would refuse the save. Null when all may stay.
 */
export function outOfColumns(state: EditorState): Transaction | null {
  const tr = state.tr;
  const tops: { node: PmNode; pos: number }[] = [];
  state.doc.forEach((node, pos) => void (node.type.name === 'columns' && tops.push({ node, pos })));
  const { $from } = state.selection;
  // From the last, so the places before each stay as they were.
  for (const { node: columns, pos } of tops.reverse()) {
    const moved: { node: PmNode; pos: number; column: number; emptied: boolean }[] = [];
    columns.forEach((column, at, index) => {
      const out: { node: PmNode; pos: number }[] = [];
      let held = 0;
      column.forEach((child, offset) => {
        const stays = settingsOf<{ style: string }>(child).style !== 'callout' && held < IN_A_COLUMN;
        if (stays) held++;
        else out.push({ node: child, pos: pos + 1 + at + 1 + offset });
      });
      moved.push(...out.map((one) => ({ ...one, column: index, emptied: out.length === column.childCount })));
    });
    if (!moved.length) continue;
    const after = pos + columns.nodeSize;
    tr.insert(after, moved.map((m) => m.node));
    // The cursor goes with its words.
    let to = after;
    for (const m of moved) {
      if ($from.pos > m.pos && $from.pos < m.pos + m.node.nodeSize) tr.setSelection(Selection.near(tr.doc.resolve(to + ($from.pos - m.pos))));
      to += m.node.nodeSize;
    }
    for (const m of [...moved].reverse()) {
      // A column keeps a line to type in; the last of an emptied one to go leaves it.
      if (m.emptied && moved.find((o) => o.column === m.column) === m) tr.replaceWith(m.pos, m.pos + m.node.nodeSize, state.schema.nodes.paragraph.create());
      else tr.delete(m.pos, m.pos + m.node.nodeSize);
    }
  }
  return tr.docChanged ? tr.setStoredMarks(state.storedMarks) : null;
}

/** Whether a block may stand in a column: words, a list, a chart or a picture, and no callout or empty line. */
const columnable = (node: PmNode) => (node.isTextblock ? ['paragraph', 'heading'].includes(node.type.name) && node.content.size > 0 && settingsOf<{ style: string }>(node).style !== 'callout' : ['bulletList', 'orderedList', 'chartBlock', 'picture'].includes(node.type.name));

/** The block the cursor is in and the next one, side by side; null where either may not stand in a column. */
export function besideNext(state: EditorState): Transaction | null {
  const { index, pos, node, list, inColumn } = blockAt(state);
  if (inColumn || index + 1 >= list.childCount) return null;
  const next = list.child(index + 1);
  if (!columnable(node) || !columnable(next)) return null;
  const { column, columns, paragraph } = state.schema.nodes;
  const block = columns.create({ widths: [50, 50] }, [column.create(null, node), column.create(null, next)]);
  const end = pos + node.nodeSize + next.nodeSize;
  const tr = state.tr.replaceWith(pos, end, block);
  // Arrows do not leave columns, so there is a line under them to go on in.
  if (!tr.doc.nodeAt(pos + block.nodeSize)?.isTextblock) tr.insert(pos + block.nodeSize, paragraph.create());
  return tr.setSelection(Selection.near(tr.doc.resolve(pos + 1), 1)).scrollIntoView();
}

/** The columns the cursor is in, gone, and what stood in them left one under another; null outside columns. */
export function columnsApart(state: EditorState): Transaction | null {
  const { $from } = state.selection;
  if (!blockAt(state).inColumn) return null;
  const columns = $from.node(1);
  const parts: PmNode[] = [];
  columns.forEach((column) => column.forEach((child) => void (!(child.type.name === 'paragraph' && !child.content.size) && parts.push(child))));
  const pos = $from.before(1);
  const tr = state.tr.replaceWith(pos, pos + columns.nodeSize, parts.length ? parts : state.schema.nodes.paragraph.create());
  return tr.setSelection(Selection.near(tr.doc.resolve(pos), 1)).scrollIntoView();
}

/** The columns the cursor is in, and all that stands in them, gone; null outside columns. */
export function withoutColumns(state: EditorState): Transaction | null {
  const { $from } = state.selection;
  if (!blockAt(state).inColumn) return null;
  const pos = $from.before(1);
  const tr = state.tr.delete(pos, $from.after(1));
  return tr.setSelection(Selection.near(tr.doc.resolve(Math.min(pos, tr.doc.content.size)), -1)).scrollIntoView();
}

const onlyALine = (column: PmNode) => column.childCount === 1 && column.firstChild!.type.name === 'paragraph' && !column.firstChild!.content.size;

/** A third column after two, empty. */
export function addColumn(state: EditorState): Transaction | null {
  const { $from } = state.selection;
  if (!blockAt(state).inColumn || $from.node(1).childCount > 2) return null;
  const columns = $from.node(1);
  const { column, paragraph } = state.schema.nodes;
  const end = $from.after(1) - 1;
  const tr = state.tr.insert(end, column.create(null, paragraph.create())).setNodeMarkup($from.before(1), null, { ...columns.attrs, widths: [34, 33, 33] });
  return tr.setSelection(TextSelection.create(tr.doc, end + 2)).scrollIntoView();
}

/** Takes away the column the cursor is in, the third of three, once nothing stands in it. */
export function removeColumn(state: EditorState): Transaction | null {
  const { $from } = state.selection;
  if (!blockAt(state).inColumn || $from.node(1).childCount < 3 || !onlyALine($from.node(2))) return null;
  const from = $from.before(2);
  const tr = state.tr.delete(from, $from.after(2)).setNodeMarkup($from.before(1), null, { ...$from.node(1).attrs, widths: [50, 50] });
  return tr.setSelection(Selection.near(tr.doc.resolve(from), -1)).scrollIntoView();
}

/** The least share of the width one column may have, as the files service limits it. */
const NARROWEST = 20;

/** `widths` with `by` percent moved over the gap after column `gap`, in whole percents. */
export function resized(widths: number[], gap: number, by: number): number[] {
  const two = widths[gap] + widths[gap + 1];
  const left = Math.min(Math.max(Math.round(widths[gap] + by), NARROWEST), two - NARROWEST);
  return widths.map((width, i) => (i === gap ? left : i === gap + 1 ? two - left : width));
}

/** The column the cursor is in `by` percent wider at its neighbour's cost, or narrower; null when neither has room. */
export function widenColumn(state: EditorState, by: number): Transaction | null {
  if (!blockAt(state).inColumn) return null;
  const { $from } = state.selection;
  const columns = $from.node(1);
  const widths = columns.attrs.widths as number[];
  const last = $from.index(1) === widths.length - 1;
  const next = resized(widths, last ? $from.index(1) - 1 : $from.index(1), last ? -by : by);
  if (next.every((width, i) => width === widths[i])) return null;
  const tr = state.tr.setNodeMarkup($from.before(1), null, { ...columns.attrs, widths: next });
  return tr.setSelection(state.selection.getBookmark().resolve(tr.doc));
}

/** Takes the block at the cursor off the page; a column left with nothing keeps a line to type in. */
function lift(state: EditorState): Transaction {
  const { pos, node, list, inColumn } = blockAt(state);
  return inColumn && list.childCount === 1 ? state.tr.replaceWith(pos, pos + node.nodeSize, state.schema.nodes.paragraph.create()) : state.tr.delete(pos, pos + node.nodeSize);
}

/** Puts the cursor in the block moved to `pos`, or on it. */
const follow = (tr: Transaction, node: PmNode, pos: number) => tr.setSelection(pickedWhole(node) ? NodeSelection.create(tr.doc, pos) : Selection.near(tr.doc.resolve(pos + 1), 1)).scrollIntoView();

/**
 * The block at the cursor, put last in column `to`: from another column, or from just above or below the columns. Null
 * where it may not stand in one, is there already, or that column is missing or full.
 */
export function moveToColumn(state: EditorState, to: number): Transaction | null {
  const { index, pos, node, list, inColumn } = blockAt(state);
  if (!columnable(node)) return null;
  const { $from } = state.selection;
  let columns: PmNode;
  let start: number;
  if (inColumn) [columns, start] = [$from.node(1), $from.before(1)];
  else {
    const above = index > 0 && list.child(index - 1).type.name === 'columns';
    const beside = above ? list.child(index - 1) : index + 1 < list.childCount ? list.child(index + 1) : null;
    if (beside?.type.name !== 'columns') return null;
    [columns, start] = [beside, above ? pos - beside.nodeSize : pos + node.nodeSize];
  }
  if (to >= columns.childCount || (inColumn && $from.index(1) === to) || columns.child(to).childCount >= IN_A_COLUMN) return null;
  const tr = lift(state);
  let at = tr.mapping.map(start, -1);
  const now = tr.doc.nodeAt(at)!;
  at += 1;
  for (let i = 0; i < to; i++) at += now.child(i).nodeSize;
  const column = now.child(to);
  // It takes the place of the line an empty column holds.
  const empty = onlyALine(column);
  const into = empty ? at + 1 : at + column.nodeSize - 1;
  tr.replaceWith(into, empty ? at + column.nodeSize - 1 : into, node);
  return follow(tr, node, into);
}

/** The part at the cursor, taken out of its columns to stand under them. */
export function moveOutOfColumns(state: EditorState): Transaction | null {
  const { node, inColumn } = blockAt(state);
  if (!inColumn || (node.type.name === 'paragraph' && !node.content.size)) return null;
  const { $from } = state.selection;
  const tr = lift(state);
  const after = tr.mapping.map($from.after(1));
  tr.insert(after, node);
  return follow(tr, node, after);
}

/** Which column actions apply at the cursor. `typedFrom`: where “/” and its words start, judged as if already gone. */
export function columnChoices(state: EditorState, typedFrom?: number) {
  const now = typedFrom === undefined ? state : state.apply(state.tr.delete(typedFrom, state.selection.from));
  return {
    beside: !!besideNext(now),
    canAddColumn: !!addColumn(now),
    canRemoveColumn: !!removeColumn(now),
    canWiden: !!widenColumn(now, 5),
    canNarrow: !!widenColumn(now, -5),
    canMoveOut: !!moveOutOfColumns(now),
    moveTo: [0, 1, 2].map((to) => !!moveToColumn(now, to)),
  };
}

/** The cursor at the end of the next or the last column, or past them beside the columns; null outside columns. */
export function columnTab(state: EditorState, by: -1 | 1): Transaction | null {
  const { $from } = state.selection;
  if ($from.depth < 2 || $from.node(2).type.name !== 'column') return null;
  const columns = $from.node(1);
  const next = $from.index(1) + by;
  let pos = by < 0 ? $from.before(1) : $from.after(1);
  if (next >= 0 && next < columns.childCount) {
    pos = $from.start(1);
    for (let i = 0; i < next; i++) pos += columns.child(i).nodeSize;
    // The end of the words in that column.
    pos += columns.child(next).nodeSize - 1;
  }
  const found = Selection.findFrom(state.doc.resolve(pos), pos === $from.after(1) ? 1 : -1, true);
  return found ? state.tr.setSelection(found).scrollIntoView() : null;
}

/** Moves the block one place by carrying its neighbour over it, so the cursor stays in the words it is in. */
export function moveBlock(editor: Editor, by: -1 | 1): boolean {
  const { state, view } = editor;
  const { index, pos, node, list } = blockAt(state);
  const other = index + by;
  if (other < 0 || other >= list.childCount) return false;
  // The cover is the first page, so it does not move and nothing moves above it.
  if (node.type.name === 'cover' || list.child(other).type.name === 'cover') return false;
  const neighbour = list.child(other);
  const tr = state.tr;
  if (by < 0) tr.delete(pos - neighbour.nodeSize, pos).insert(pos - neighbour.nodeSize + node.nodeSize, neighbour);
  else tr.delete(pos + node.nodeSize, pos + node.nodeSize + neighbour.nodeSize).insert(pos, neighbour);
  view.dispatch(tr.scrollIntoView());
  view.focus();
  return true;
}

export function deleteBlock(editor: Editor): boolean {
  const { state, view } = editor;
  const { pos, node, list } = blockAt(state);
  const tr = state.tr;
  // A column, as the page, keeps a line to type in.
  if (list.childCount === 1) tr.replaceWith(pos, pos + node.nodeSize, state.schema.nodes.paragraph.create());
  else tr.delete(pos, pos + node.nodeSize);
  tr.setSelection(Selection.near(tr.doc.resolve(Math.min(pos, tr.doc.content.size)), 1));
  view.dispatch(tr.scrollIntoView());
  view.focus();
  return true;
}

/** Puts a copy of the block under it, with the cursor in the copy. */
export function duplicateBlock(editor: Editor): boolean {
  const { state, view } = editor;
  const { pos, node } = blockAt(state);
  if (node.type.name === 'cover') return false;
  const at = pos + node.nodeSize;
  const tr = state.tr.insert(at, node.copy(node.content));
  tr.setSelection(pickedWhole(node) ? NodeSelection.create(tr.doc, at) : Selection.near(tr.doc.resolve(at + 1), 1));
  view.dispatch(tr.scrollIntoView());
  view.focus();
  return true;
}

/** Puts a block under the one the cursor is in, or in place of it when that is an empty line. */
export function insertBlock(editor: Editor, content: JSONContent): boolean {
  const { state, view } = editor;
  const { pos, node, list, index } = blockAt(state);
  const block = state.schema.nodeFromJSON(content);
  // What may not stand in a column goes under the columns.
  if (!list.canReplaceWith(index, index + 1, block.type)) {
    const after = state.selection.$from.after(1);
    const tr = state.tr.insert(after, block);
    view.dispatch(tr.setSelection(Selection.near(tr.doc.resolve(after + 1), 1)).scrollIntoView());
    view.focus();
    return true;
  }
  const at = node.isTextblock && node.content.size === 0 ? pos : pos + node.nodeSize;
  const tr = state.tr.replaceWith(at, at === pos ? pos + node.nodeSize : at, block);
  const end = at + block.nodeSize;
  if (pickedWhole(block)) {
    // The person goes on typing under what they added.
    if (!tr.doc.nodeAt(end)?.isTextblock) tr.insert(end, state.schema.nodes.paragraph.create());
    tr.setSelection(TextSelection.create(tr.doc, end + 1));
    // A new table is typed in from its first cell, past the empty title.
  } else {
    // Arrows do not leave columns, so there is a line under new ones to go on in.
    if (block.type.name === 'columns' && !tr.doc.nodeAt(end)?.isTextblock) tr.insert(end, state.schema.nodes.paragraph.create());
    tr.setSelection(Selection.near(tr.doc.resolve(at + (block.type.name === 'tableBlock' ? 3 : 1)), 1));
  }
  view.dispatch(tr.scrollIntoView());
  view.focus();
  return true;
}

/** Selects a block by its key and brings it into view. */
export function showBlock(editor: Editor, key: string): void {
  const { state, view } = editor;
  eachBlock(state.doc, (node, pos) => {
    if (node.attrs.key !== key) return;
    view.dispatch(state.tr.setSelection(pickedWhole(node) ? NodeSelection.create(state.doc, pos) : Selection.near(state.doc.resolve(pos + 1), 1)).scrollIntoView());
    view.focus();
  });
}

/** The names of the fields a document uses, each once, in the order they first stand. */
export function fieldNames(doc: EditorState['doc']): string[] {
  const names = new Set<string>();
  doc.descendants((node) => {
    if (node.type.name === 'field') names.add(node.attrs.name as string);
  });
  return [...names];
}

/** A field at the cursor, in place of what is selected there; null where no words can stand or the name is not one. */
export function withField(state: EditorState, name: string): Transaction | null {
  const { $from, $to } = state.selection;
  if (!isFieldName(name) || !$from.parent.isTextblock || !$from.sameParent($to)) return null;
  return state.tr.replaceSelectionWith(state.schema.nodes.field.create({ name })).scrollIntoView();
}

/** A new part of figures (two tiles), facts (two rows) or signature (two parties), with every field empty. */
export function emptyPart(name: Exclude<PartName, 'cover'>): JSONContent {
  const fields = { figureTile: ['figureLabel', 'figureValue', 'figureNote'], factRow: ['factName', 'factValue'], party: ['partyFor', 'partyName', 'partyRole'] };
  const { item } = PARTS[name];
  return { type: name, content: Array.from({ length: 2 }, () => ({ type: item, content: fields[item].map((type) => ({ type })) })) };
}

/** Two or three empty columns of equal width, as the service shares it out. */
export const emptyColumns = (count: 2 | 3) => ({ type: 'columns', attrs: { widths: count === 3 ? [34, 33, 33] : [50, 50] }, content: Array.from({ length: count }, () => ({ type: 'column', content: [{ type: 'paragraph' }] })) });

export const emptyTable =(columns = 3, rows = 2): JSONContent => {
  const row = (type: string): JSONContent => ({ type: 'tableRow', content: Array.from({ length: columns }, () => ({ type, content: [{ type: 'paragraph' }] })) });
  const table = { type: 'table', content: [row('tableHeader'), ...Array.from({ length: rows }, () => row('tableCell'))] };
  return { type: 'tableBlock', content: [{ type: 'tableTitle' }, table, { type: 'tableNote' }] };
};

/** How many figures and how many facts a cover holds at most, as the files service limits them. */
export const ON_A_COVER = 4;
export type CoverItem = 'figure' | 'fact';
const ITEMS = { figure: ['coverFigure', 'coverFigureValue', 'coverFigureLabel'], fact: ['coverFact', 'coverFactName', 'coverFactValue'] } as const;

export function countOnCover({ doc }: EditorState, what: CoverItem): number {
  let count = 0;
  if (doc.firstChild?.type.name === 'cover') doc.firstChild.forEach((child) => void (child.type.name === ITEMS[what][0] && count++));
  return count;
}

/** A new figure or fact after the others of its kind, with the cursor in it. Null without a cover or past four. */
export function addToCover(state: EditorState, what: CoverItem): Transaction | null {
  const cover = state.doc.firstChild;
  if (cover?.type.name !== 'cover' || countOnCover(state, what) >= ON_A_COVER) return null;
  const [item, first, second] = ITEMS[what];
  // Figures stand before facts.
  let at = 1;
  cover.forEach((child, offset) => {
    if (what === 'fact' || child.type.name !== 'coverFact') at = 1 + offset + child.nodeSize;
  });
  const tr = state.tr.insert(at, state.schema.nodeFromJSON({ type: item, content: [{ type: first }, { type: second }] }));
  return tr.setSelection(TextSelection.create(tr.doc, at + 2)).scrollIntoView();
}

/** Takes away the figure or fact the cursor is in. */
export function removeFromCover(state: EditorState): Transaction | null {
  const { $from } = state.selection;
  if ($from.depth < 3 || $from.node(1).type.name !== 'cover' || $from.node(2).type.name === 'coverWords') return null;
  const tr = state.tr.delete($from.before(2), $from.after(2));
  return tr.setSelection(Selection.near(tr.doc.resolve($from.before(2)), -1)).scrollIntoView();
}

export type CoverFile = 'pictureFileId' | 'logoFileId';

export const hasCover = ({ doc }: EditorState) => doc.firstChild?.type.name === 'cover';

/** Sets or takes off a cover's picture or logo. Null without a cover. */
export function setCoverFile(state: EditorState, which: CoverFile, fileId: string | null): Transaction | null {
  return hasCover(state) ? state.tr.setNodeAttribute(0, which, fileId) : null;
}

/** Puts a cover first, titled with the document's name, selected so that typing replaces it. Null where one stands. */
export function withCover(state: EditorState, name: string): Transaction | null {
  if (hasCover(state)) return null;
  const title = name.slice(0, 80);
  const lines = [{ type: 'coverLabel' }, { type: 'coverTitle', ...(title ? { content: [{ type: 'text', text: title }] } : {}) }, { type: 'coverSubtitle' }];
  const cover = state.schema.nodeFromJSON({ type: 'cover', content: [{ type: 'coverWords', content: lines }] });
  const tr = state.tr.insert(0, cover);
  // Past the cover, its words and the empty label.
  return tr.setSelection(TextSelection.create(tr.doc, 5, 5 + title.length)).scrollIntoView();
}

/** Puts back a cover that was removed, above whatever has been typed since. Null where there is one again. */
export function withCoverBack(state: EditorState, cover: JSONContent): Transaction | null {
  return hasCover(state) ? null : state.tr.insert(0, state.schema.nodeFromJSON(cover)).scrollIntoView();
}
