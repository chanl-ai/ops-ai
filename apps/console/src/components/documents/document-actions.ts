/** What a person can do in a document, once for the bar, the slash menu and the right-click menu. */
import type { Editor } from '@tiptap/core';
import { NodeSelection, TextSelection } from '@tiptap/pm/state';
import { BookOpen, Braces,ChartColumn, Columns2, Columns3, Heading1, Heading2, Heading3, ImagePlus, List, ListOrdered, PenLine, Rows3, SeparatorHorizontal, SquareStack, Table2, Trash2, Type, type LucideIcon } from 'lucide-react';

import { addColumn, addToCover, besideNext, blockAt, columnChoices, columnsApart, countOnCover,emptyColumns, emptyPart, emptyTable, insertBlock, moveOutOfColumns, moveToColumn, ON_A_COVER, pickedWhole, removeColumn, removeFromCover, widenColumn, withoutColumns } from '@/lib/written/commands';
import { stacked } from '@/lib/written/column-drag';
import { addItem, partAt,removeItem, type PartName } from '@/lib/written/parts';
import { eachBlock } from '@/lib/written/walk';

import { EDIT_BLOCK } from './block-views';

/** The blocks that are filled in a dialog before they are added. */
/** And the cover, which the page itself puts in and takes out, its place being fixed. */
export type Adding = 'chart' | 'picture' | 'field' | 'cover' | 'remove-cover' | 'cover-picture' | 'cover-logo' | 'remove-cover-picture' | 'remove-cover-logo';

/** Where the cursor stands, which decides what can be done there. */
export function standing(e: Editor) {
  const { selection, doc } = e.state;
  const { index, list, inColumn } = blockAt(e.state);
  const part = partAt(e.state);
  return {
    inColumn,
    ...columnChoices(e.state),
    // One under another, as on a phone, a wider column would look no different.
    stacked: stacked(e.view),
    part: part?.name ?? null,
    canAdd: !!part?.canAdd,
    canRemove: !!part?.canRemove,
    bold: e.isActive('bold'),
    italic: e.isActive('italic'),
    link: e.isActive('link'),
    bullets: e.isActive('bulletList'),
    numbers: e.isActive('orderedList'),
    level: e.isActive('heading') ? (e.getAttributes('heading').level as number) : 0,
    cover: doc.firstChild?.type.name === 'cover',
    coverPicture: !!doc.firstChild?.attrs.pictureFileId,
    coverLogo: !!doc.firstChild?.attrs.logoFileId,
    coverFigures: countOnCover(e.state, 'figure'),
    coverFacts: countOnCover(e.state, 'fact'),
    inCoverItem: part?.name === 'cover' && selection.$from.node(2).type.name !== 'coverWords',
    words: selection.$from.parent.isTextblock,
    selected: !selection.empty,
    editable: selection instanceof NodeSelection && ['chartBlock', 'picture'].includes(selection.node.type.name),
    // The title and note count, so nothing turns them into a heading or a list.
    table: e.isActive('tableBlock'),
    // The header row holds the table's columns, so it is the one row that stays.
    header: e.isActive('tableHeader'),
    // The cover stays first, so neither it nor the block under it moves up, and it does not move down.
    first: index === 0 || (!inColumn && index === 1 && doc.firstChild?.type.name === 'cover'),
    last: index === list.childCount - 1 || part?.name === 'cover',
    // An editor for one part of a slide keeps no history of its own.
    undo: e.can().undo?.() ?? false,
    redo: e.can().redo?.() ?? false,
  };
}
export type Standing = ReturnType<typeof standing>;

export interface Action {
  key: string;
  label: string;
  icon?: LucideIcon;
  /** Other words a person may type for it. */
  also?: string;
  disabled?: (on: Standing) => boolean;
  run: (editor: Editor, add: (what: Adding) => void) => void;
}

// A block that is already of the kind asked for is not cleared first, which would drop what was kept on it.
const style = (level: 1 | 2 | 3, icon: LucideIcon): Action => ({ key: `heading-${level}`, label: `Heading ${level}`, icon, also: 'title', run: (e) => (e.isActive('heading') ? e.chain().focus().updateAttributes('heading', { level }).run() : e.chain().focus().clearNodes().setHeading({ level }).run()) });

export const STYLES: Action[] = [
  { key: 'text', label: 'Text', icon: Type, also: 'paragraph', run: (e) => (e.isActive('paragraph') && !e.isActive('bulletList') && !e.isActive('orderedList') ? e.chain().focus().run() : e.chain().focus().clearNodes().run()) },
  style(1, Heading1),
  style(2, Heading2),
  style(3, Heading3),
];

export const LISTS: Action[] = [
  { key: 'bullets', label: 'Bulleted list', icon: List, also: 'points', run: (e) => e.chain().focus().toggleBulletList().run() },
  { key: 'numbers', label: 'Numbered list', icon: ListOrdered, also: 'steps', run: (e) => e.chain().focus().toggleOrderedList().run() },
];

/** A column holds words, lists, charts and pictures, so the rest is not offered in one. */
const notInColumn = (on: Standing) => on.inColumn;

export const BLOCK_ACTIONS: Action[] = [
  { key: 'table', label: 'Table', icon: Table2, also: 'grid', disabled: notInColumn, run: (e) => insertBlock(e, emptyTable()) },
  { key: 'chart', label: 'Chart', icon: ChartColumn, also: 'graph figure', run: (_e, add) => add('chart') },
  { key: 'picture', label: 'Picture', icon: ImagePlus, also: 'image photo figure', run: (_e, add) => add('picture') },
  { key: 'page-break', label: 'Page break', icon: SeparatorHorizontal, also: 'new page', disabled: notInColumn, run:(e) => insertBlock(e, { type: 'pageBreak' }) },
  { key: 'columns-2', label: 'Two columns', icon: Columns2, also: 'side by side', disabled: notInColumn, run: (e) => insertBlock(e, emptyColumns(2)) },
  { key: 'columns-3', label: 'Three columns', icon: Columns3, also: 'side by side', disabled: notInColumn, run: (e) => insertBlock(e, emptyColumns(3)) },
  { key: 'figures', label: 'Figures', icon: SquareStack, also: 'tiles numbers', disabled: notInColumn, run:(e) => insertBlock(e, emptyPart('figures')) },
  { key: 'facts', label: 'Facts', icon: Rows3, also: 'terms details', disabled: notInColumn, run:(e) => insertBlock(e, emptyPart('facts')) },
  { key: 'signature', label: 'Signature', icon: PenLine, also: 'sign parties', disabled: notInColumn, run:(e) => insertBlock(e, emptyPart('signature')) },
  // Always goes first, so the right-click menu's "Add below" leaves it out.
  { key: 'cover', label: 'Cover', icon: BookOpen, also: 'title page first', run: (_e, add) => add('cover'), disabled: (on) => on.cover },
  // Goes into the words, not below the block, so the right-click menu's "Add below" leaves it out.
  { key: 'field', label: 'Field', icon: Braces, also: 'name value', disabled: (on) => !on.words, run: (_e, add) => add('field') },
];

const arrange = (e: Editor, how: typeof besideNext) => {
  const tr = how(e.state);
  if (tr) e.view.dispatch(tr);
  e.view.focus();
};

/** Blocks set side by side, and columns taken away again. Only what applies where the cursor is gets offered. */
export const COLUMN_ACTIONS: Action[] = [
  { key: 'beside-next', label: 'Put next block beside', icon: Columns2, also: 'columns side by side', disabled: (on) => !on.beside, run: (e) => arrange(e, besideNext) },
  { key: 'add-column', label: 'Add column', icon: Columns3, also: 'third', disabled: (on) => !on.canAddColumn, run: (e) => arrange(e, addColumn) },
  { key: 'remove-column', label: 'Remove empty column', icon: Columns2, disabled: (on) => !on.canRemoveColumn, run: (e) => arrange(e, removeColumn) },
  { key: 'column-wider', label: 'Make column wider', icon: Columns2, disabled: (on) => on.stacked || !on.canWiden, run: (e) => arrange(e, (s) => widenColumn(s, 5)) },
  { key: 'column-narrower', label: 'Make column narrower', icon: Columns2, disabled: (on) => on.stacked || !on.canNarrow, run: (e) => arrange(e, (s) => widenColumn(s, -5)) },
  ...[0, 1, 2].map((to): Action => ({ key: `move-column-${to + 1}`, label: `Move to column ${to + 1}`, icon: Columns3, disabled: (on) => !on.moveTo[to], run: (e) => arrange(e, (s) => moveToColumn(s, to)) })),
  { key: 'move-out', label: 'Move out of columns', icon: Rows3, disabled: (on) => !on.canMoveOut, run: (e) => arrange(e, moveOutOfColumns) },
  { key: 'columns-apart', label:'Remove columns, keep content', icon: Rows3, also: 'one column', disabled: (on) => !on.inColumn, run: (e) => arrange(e, columnsApart) },
  { key: 'delete-columns', label: 'Delete columns', icon: Trash2, disabled: (on) => !on.inColumn, run: (e) => arrange(e, withoutColumns) },
];
export const columnActions = (on: Standing) => COLUMN_ACTIONS.filter((a) => !a.disabled?.(on));

/** The actions that open a dialog, which takes the focus. After any other the text has it. */
export const OPENS_DIALOG = ['chart', 'picture', 'field', 'cover-picture', 'cover-logo'];

/** A tile, row or party more or less, where the cursor is in a part that has them. */
export const PART_ACTIONS: Record<PartName, { name: string; actions: Action[] }> = (() => {
  const of = (name: string, word: string) => ({
    name,
    actions: [
      { key: `add-${word}`, label: `Add ${word}`, disabled: (on: Standing) => !on.canAdd, run: (e: Editor) => arrange(e, addItem) },
      { key: `remove-${word}`, label: `Remove ${word}`, disabled: (on: Standing) => !on.canRemove, run: (e: Editor) => arrange(e, removeItem) },
    ],
  });
  const cover = {
    name: 'Cover',
    actions: [
      { key: 'add-figure', label: 'Add figure', run: (e: Editor) => arrange(e, (s) => addToCover(s, 'figure')), disabled: (on: Standing) => on.coverFigures >= ON_A_COVER },
      { key: 'add-fact', label: 'Add fact', run: (e: Editor) => arrange(e, (s) => addToCover(s, 'fact')), disabled: (on: Standing) => on.coverFacts >= ON_A_COVER },
      { key: 'delete-cover-item', label: 'Delete figure or fact', run: (e: Editor) => arrange(e, removeFromCover), disabled: (on: Standing) => !on.inCoverItem },
      ...(['picture', 'logo'] as const).flatMap((what): Action[] => [
        { key: `cover-${what}`, label: `Set ${what}`, run: (_e, add) => add(`cover-${what}`) },
        { key: `remove-cover-${what}`, label: `Remove ${what}`, run: (_e, add) => add(`remove-cover-${what}`), disabled: (on) => !(what === 'logo' ? on.coverLogo : on.coverPicture) },
      ]),
      { key: 'remove-cover', label: 'Remove cover', run: (_e: Editor, add: (what: Adding) => void) => add('remove-cover') },
    ],
  };
  return { figures: of('Figures', 'tile'), facts: of('Facts', 'row'), signature: of('Signature', 'party'), cover };
})();

export const TABLE_ADDS: Action[] = [
  { key: 'row-below', label: 'Row below', run: (e) => e.chain().focus().addRowAfter().run() },
  { key: 'row-above', label: 'Row above', disabled: (on) => on.header, run: (e) => e.chain().focus().addRowBefore().run() },
  { key: 'column-right', label: 'Column right', run: (e) => e.chain().focus().addColumnAfter().run() },
  { key: 'column-left', label: 'Column left', run: (e) => e.chain().focus().addColumnBefore().run() },
];

export const TABLE_DELETES: Action[] = [
  { key: 'delete-row', label: 'Delete row', disabled: (on) => on.header, run: (e) => e.chain().focus().deleteRow().run() },
  { key: 'delete-column', label: 'Delete column', run: (e) => e.chain().focus().deleteColumn().run() },
];

/** Presses the Edit button of the selected chart or picture. */
export function editBlock({ view }: Editor): boolean {
  const button = (view.nodeDOM(view.state.selection.from) as HTMLElement | null)?.querySelector?.<HTMLElement>(`[${EDIT_BLOCK}]`);
  button?.click();
  return !!button;
}

/** Moves the cursor to what was right-clicked, unless that is inside the selection already. */
export function aimAt({ view }: Editor, { target, clientX, clientY }: { target: EventTarget; clientX: number; clientY: number }): void {
  const { state } = view;
  const { doc, selection } = state;
  const select = (next: typeof selection) => view.dispatch(state.tr.setSelection(next));
  let block = target as Element;
  while (block.parentElement && block.parentElement !== view.dom) block = block.parentElement;
  let atom = -1;
  // In a chart's title, unit or note the cursor goes to the words, as in any line.
  const inWords = !!(target as Element).closest('[data-hint]');
  eachBlock(doc, (node, pos, within) => {
    // In columns the block clicked is the one under the pointer, not the whole row.
    if (pickedWhole(node) && !inWords && (within ? view.nodeDOM(pos)?.contains(target as globalThis.Node) : view.nodeDOM(pos) === block)) atom = pos;
  });
  if (atom >= 0) return select(NodeSelection.create(doc, atom));
  const at = view.posAtCoords({ left: clientX, top: clientY })?.pos;
  if (at === undefined || selection.ranges.some((r) => at >= r.$from.pos && at <= r.$to.pos)) return;
  select(TextSelection.near(doc.resolve(at)));
}

/** Pastes from a menu, by the same rules as the keyboard; false when the browser does not let the page read. */
export async function pasteFromClipboard({ view }: Editor): Promise<boolean> {
  try {
    const data = new DataTransfer();
    for (const item of await navigator.clipboard.read())
      for (const type of ['text/html', 'text/plain']) if (item.types.includes(type)) data.setData(type, await (await item.getType(type)).text());
    const event = new ClipboardEvent('paste', { clipboardData: data });
    const html = data.getData('text/html');
    view.focus();
    if (html) view.pasteHTML(html, event);
    else view.pasteText(data.getData('text/plain'), event);
    return true;
  } catch {
    return false;
  }
}
