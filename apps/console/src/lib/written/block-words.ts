/**
 * A table or a chart with the lines around it (title, unit, source note): one block, one stored piece. The lines are
 * ordinary inline text, so bold, links, fields and undo work in them as anywhere. An empty one shows only while the block
 * is chosen.
 */
import { Node, type Editor, type JSONContent } from '@tiptap/core';
import { closeHistory } from '@tiptap/pm/history';
import type { Node as PmNode, Slice } from '@tiptap/pm/model';
import { NodeSelection, Plugin, PluginKey, Selection, type EditorState, type Transaction } from '@tiptap/pm/state';
import { Decoration, DecorationSet } from '@tiptap/pm/view';

import { writeInline } from './inline.ts';
import { PARTS } from './parts.ts';

/** Every such line with the longest text files-service stores in it. */
export const LINE_LIMITS: Record<string, number> = { tableTitle: 200, tableNote: 300, chartTitle: 200, chartUnit: 80, chartNote: 300 };
/** The same for every field of a document with a limit, the fields of figures, facts and a signature block too. */
export const FIELD_LIMITS: Record<string, number> = { ...LINE_LIMITS, figureValue: 40, figureLabel: 80, figureNote: 200, factName: 1000, factValue: 1000, partyFor: 200, partyName: 200, partyRole: 200, coverLabel: 40, coverTitle: 80, coverSubtitle: 120, coverFigureValue: 12, coverFigureLabel: 30, coverFactName: 30, coverFactValue: 80 };

export const isWordedBlock = (node: PmNode) => node.type.name === 'tableBlock' || node.type.name === 'chartBlock';

/**
 * Marks what the cursor is in (a table or chart block, the selected chart, or one tile, row or party) for a person who
 * may type in it and has been in the text: a document opens with its cursor at the start, which may be in a block nobody
 * chose. Only there do empty lines and fields say what they are for.
 */
const chosen = (editor: Editor) => {
  const key = new PluginKey<boolean>('chosenWordedBlock');
  return new Plugin<boolean>({
    key,
    state: { init: () => false, apply: (tr, been) => been || !!tr.getMeta('focus') },
    props: {
      decorations: (state) => {
        const { doc, selection } = state;
        const { $from } = selection;
        const picked = selection instanceof NodeSelection && isWordedBlock(selection.node);
        const inPart = !picked && $from.depth > 1 &&Object.hasOwn(PARTS, $from.node(1).type.name);
        const block = $from.depth > 2 && $from.node(2).type.name === 'column' ? 3 : 1;
        if (!key.getState(state) || !editor.isEditable || (!picked && !inPart && ($from.depth < block || !isWordedBlock($from.node(block))))) return null;
        const depth = inPart ? 2 : block;
        const from = picked ? selection.from : $from.before(depth);
        const to = picked ? selection.to : $from.after(depth);
        return DecorationSet.create(doc, [Decoration.node(from, to, { 'data-chosen': '' })]);
      },
    },
  });
};

// A field's node is the same object until it changes, so a keystroke measures only the field it is in.
const measured = new WeakMap<PmNode, number>();

/** A field that may run to more than one line, and to how many. */
const LINES: Record<string, number> = { coverFactValue: 2 };

const written = (node: PmNode) => [...writeInline((node.toJSON() as JSONContent).content)];

/** By how many characters and lines the fields of a document are over their limits, counted as the service counts them. */
function excess(doc: PmNode): number {
  let over = 0;
  doc.descendants((node) => {
    const limit = FIELD_LIMITS[node.type.name];
    if (!limit) return true;
    let one = measured.get(node);
    if (one === undefined) {
      const characters = written(node);
      const lines = LINES[node.type.name] ? characters.filter((c) => c === '\n').length + 1 - LINES[node.type.name]! : 0;
      measured.set(node, (one = Math.max(0, characters.length - limit) + Math.max(0, lines)));
    }
    over += one;
    return false;
  });
  return over;
}

const fits = (tr: Transaction) => excess(tr.doc) <= excess(tr.before);

/**
 * A paste that is too long for the field it goes into, cut to fit, with the limit to tell the person; null where it
 * fits. It is a step of its own to undo.
 */
export function pasteWithin(state: EditorState, slice: Slice): { tr: Transaction; limit: number } | null {
  const { $from, $to } = state.selection;
  const limit = FIELD_LIMITS[$from.parent.type.name];
  if (!$from.sameParent($to) || !limit || fits(state.tr.replaceSelection(slice))) return null;
  const text = [...slice.content.textBetween(0, slice.content.size, ' ')];
  let [low, high] = [0, text.length];
  while (low < high) {
    const mid = Math.ceil((low + high) / 2);
    if (fits(state.tr.insertText(text.slice(0, mid).join('')))) low = mid;
    else high = mid - 1;
  }
  return { tr: closeHistory(state.tr.insertText(text.slice(0, low).join(''))).scrollIntoView(), limit };
}

/** The limit of the field a refused change would have filled past it: one it touched, which `fits` has measured. */
function limitOf(tr: Transaction): number | undefined {
  const before = new Set<PmNode>();
  tr.before.descendants((node) => void before.add(node));
  let limit: number | undefined;
  tr.doc.descendants((node) => {
    // A line too many is refused without a word, as the number of characters would be the wrong one to say.
    if (limit === undefined && !before.has(node) && measured.get(node) && written(node).length > FIELD_LIMITS[node.type.name]!) limit = FIELD_LIMITS[node.type.name];
    return limit === undefined;
  });
  return limit;
}

/**
 * A field that would grow past its limit is refused, so a save is never turned down for it. `full` is told the limit, so
 * typed or dropped text does not vanish without a word.
 */
export const lineLimits = (full?: (limit: number) => void) =>
  new Plugin({
    key: new PluginKey('lineLimits'),
    filterTransaction: (tr) => {
      // What comes from the service is stored already.
      if (!tr.docChanged || tr.getMeta('fromElsewhere') || fits(tr)) return true;
      const limit = full && limitOf(tr);
      if (limit) full!(limit);
      return false;
    },
  });

export const TableBlock = Node.create({
  name: 'tableBlock',
  group: 'block',
  // The lines are optional in the schema so a pasted table is wrapped by itself; `HeaderRow` (schema.ts) adds them.
  content: 'tableTitle? table tableNote?',
  isolating: true,
  parseHTML: () => [{ tag: 'div[data-table-block]' }],
  renderHTML: ({ HTMLAttributes }) => ['div', { ...HTMLAttributes, 'data-table-block': '' }, 0],
  addProseMirrorPlugins() {
    return [chosen(this.editor)];
  },
});

export const ChartBlock = Node.create({
  name: 'chartBlock',
  group: 'block',
  content: 'chartTitle? chartUnit? chart chartNote?',
  isolating: true,
  selectable: true,
  parseHTML: () => [{ tag: 'div[data-chart-block]' }],
  renderHTML: ({ HTMLAttributes }) => ['div', { ...HTMLAttributes, 'data-chart-block': '' }, 0],
});

export type LineKey = 'enter' | 'backspace' | 'delete' | 'next' | 'previous';

/** The keys inside such a line, which never split it or join it to a neighbour; null anywhere else. */
export function blockLineKey(state: EditorState, key: LineKey): Transaction | null {
  const { $from, empty } = state.selection;
  // In a column the block is two deeper.
  const under = $from.depth > 2 && $from.node(2).type.name === 'column' ? 2 : 0;
  if ($from.depth !== 2 + under || !LINE_LIMITS[$from.parent.type.name]) return null;
  /** The cursor in the nearest words after or before this line, inside the same block. */
  const step = (by: 1 | -1) => {
    const found = Selection.findFrom(state.doc.resolve(by > 0 ? $from.after(2 + under) : $from.before(2 + under)), by, true);
    return found && found.from > $from.before(1 + under) && found.to < $from.after(1 + under) ? state.tr.setSelection(found).scrollIntoView() : null;
  };
  if (key === 'enter') return step(1) ?? state.tr;
  if (key === 'next') return step(1);
  if (key === 'previous') return step(-1);
  if (!empty) return null;
  if (key === 'backspace') return $from.parentOffset > 0 ? null : (step(-1) ?? state.tr);
  return $from.parentOffset < $from.parent.content.size ? null : state.tr;
}
