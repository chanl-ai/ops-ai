/**
 * What a written document may hold in the editor: exactly the pieces files-service stores, one block per piece. A block
 * the service has no piece for (a quote, a nested list, a merged cell) cannot be made, so nothing is lost on a save.
 * Separate from the rich text editor of agents and skills, whose text is one Markdown string.
 *
 * Free of React and `@/` imports so `node --test` loads it; the drawings of a chart and a picture are added by the page
 * (`views`).
 */
import { Extension, Node, type Extensions, type NodeViewRenderer } from '@tiptap/core';
import { Table, TableCell, TableHeader, TableRow } from '@tiptap/extension-table';
import { Placeholder } from '@tiptap/extensions';
import { Plugin, PluginKey, TextSelection } from '@tiptap/pm/state';
import { StarterKit } from '@tiptap/starter-kit';
import { nanoid } from 'nanoid';

import { blockLineKey, ChartBlock, FIELD_LIMITS, lineLimits, TableBlock, type LineKey } from './block-words.ts';
import { chartData } from './chart-data.ts';
import { columnDrag } from './column-drag.ts';
import { columnTab, outOfColumns } from './commands.ts';
import { flatLists, indented } from './lists.ts';
import { Drawn } from './drawn.ts';
import { factsPlugin, factView } from './fact-view.ts';
import { placesPlugin } from './place-view.ts';
import { linkAddress } from './inline.ts';
import { backspaceInPart, breaksNoLine, deleteInPart, enterInPart, moveField, PARTS } from './parts.ts';
import { refusedBlocks } from './refused.ts';
import { eachBlock } from './walk.ts';
import type { Node as PmNode } from '@tiptap/pm/model';

/** The nodes that stand for one piece, each at the top of the document. */
export const BLOCKS = ['paragraph', 'heading', 'bulletList', 'orderedList', 'tableBlock', 'chartBlock','picture', 'pageBreak', 'figures', 'facts', 'signature', 'cover', 'columns', 'unknownPiece'];

/** A cover stands first and is the only one; a line always follows it. The first branch keeps an empty document a line. */
const Doc = Node.create({ name: 'doc', topNode: true, content: 'block+ | cover block+' });

/** The first page. In no group, so it can stand nowhere else, and it is never picked whole and typed over. */
const Cover = Node.create({
  name: 'cover',
  content: 'coverWords coverFigure{0,4} coverFact{0,4}',
  isolating: true,
  selectable: false,
  // The files are shown by use-cover.ts; the page only says which the cover has, so room is kept for a logo.
  addAttributes: () => ({
    pictureFileId: { default: null, rendered: false },
    logoFileId: { default: null, renderHTML: ({ logoFileId }) => (logoFileId ? { 'data-logo': '' } : {}) },
  }),
  parseHTML: () => [{ tag: 'div[data-cover]' }],
  renderHTML: ({ HTMLAttributes }) => ['div', { ...HTMLAttributes, 'data-cover': '' }, 0],
});

/** A line of a cover: what a heading's words may hold, and no line break, as each is one line. */
const coverLine = (name: string, mark: string, hint: string) => field(name, mark, hint).extend({ content: '(text | field)*' });

/** On the page's HTML, so a paste can tell a copy from a written document from any other page's. */
export const COPY_MARK = 'data-piece';

const KEPT = 'data-kept';

function keptFrom(el: { getAttribute: (name: string) => string | null; hasAttribute: (name: string) => boolean }): object | null {
  if (!el.hasAttribute(COPY_MARK)) return null;
  try {
    const kept = JSON.parse(el.getAttribute(KEPT) ?? '') as unknown;
    return kept && typeof kept === 'object' ? kept : null;
  } catch {
    return null;
  }
}

/**
 * Every top block has a `key` of its own: a stored piece's id, or one made here for a new block. The table and list
 * extensions copy a block's attributes on a split or a paste, so a repeated key is given to the block that had it before.
 * Pressing Enter at the start of a paragraph leaves its key on the text and not on the new empty line above.
 */
const BlockKeys = Extension.create({
  name: 'blockKeys',
  addGlobalAttributes() {
    return [
      {
        types: BLOCKS,
        attributes: {
          // Never read from HTML: a pasted copy is a new block, wherever it comes from.
          key: { default: null, keepOnSplit: false, parseHTML: () => null, renderHTML: () => ({ [COPY_MARK]: '' }) },
          // What the editor does not change (kept-fields.ts). Read back only from a copy of a written document.
          kept: { default: null, keepOnSplit: false, parseHTML: (el) => keptFrom(el), renderHTML: (a) => (a.kept ? { [KEPT]: JSON.stringify(a.kept) } : {}) },
        },
      },
      // How far in a list item sits; a split gives the new item the same.
      { types: ['listItem'], attributes: { level: { default: null, parseHTML: (el) => (el.getAttribute('data-level') ? Math.min(5, Math.max(0, Math.trunc(Number(el.getAttribute('data-level'))) || 0)) : null), renderHTML: (a) => (a.level == null ? {} : { 'data-level': a.level }) } } },
      // How the stored text wrote the emphasis (`**` or `__`), so an edit beside it leaves it as it was.
      { types: ['bold', 'italic'], attributes: { written: { default: null, rendered: false } } },
    ];
  },
  addProseMirrorPlugins() {
    return [
      new Plugin({ key: new PluginKey('columnsHold'), appendTransaction: (trs, _before, now) => (trs.some((t) => t.docChanged) ? outOfColumns(now) : null) }),
      new Plugin({
        key: new PluginKey('blockKeys'),
        appendTransaction: (trs, before, now) => {
          if (!trs.some((t) => t.docChanged)) return null;
          const stood = new Map<string, number>();
          eachBlock(before.doc, (node, pos) => {
            if (!node.attrs.key) return;
            const at = trs.reduce((r, t) => (r.deleted ? r : t.mapping.mapResult(r.pos, 1)), { pos, deleted: false } as { pos: number; deleted: boolean });
            if (!at.deleted) stood.set(node.attrs.key, at.pos);
          });
          // What stands in columns is a block too: a split there copies the key as one on the page does.
          const blocks: { pos: number; key: string | null; kept: object | null; empty: boolean; list: PmNode }[] = [];
          eachBlock(now.doc, (node, pos) => {
            blocks.push({ pos, key: node.attrs.key, kept: node.attrs.kept, empty: node.isTextblock && node.content.size === 0, list: now.doc.resolve(pos).parent });
          });
          /** Blocks whose words moved down a line, with the settings that go with them. */
          const moved: number[] = [];
          const held = new Set(blocks.filter((b) => b.key && stood.get(b.key) === b.pos).map((b) => b.key));
          const taken = new Set<string>();
          const next = blocks.map((b) => {
            const keep = b.key && !taken.has(b.key) && (!held.has(b.key) || stood.get(b.key) === b.pos) ? b.key : null;
            if (keep) taken.add(keep);
            return keep;
          });
          blocks.forEach((b, i) => {
            const below = blocks[i + 1];
            if (next[i] && b.empty && below && below.list === b.list && !next[i + 1] && !below.empty && now.doc.nodeAt(below.pos)!.isTextblock && !wasEmpty(before.doc, next[i]!)) {
              next[i + 1] = next[i];
              next[i] = null;
              moved.push(i);
            }
          });
          const tr = now.tr;
          for (const i of moved) {
            if (blocks[i].kept) tr.setNodeAttribute(blocks[i + 1].pos, 'kept', blocks[i].kept).setNodeAttribute(blocks[i].pos, 'kept', null);
          }
          blocks.forEach((b, i) => {
            const key = next[i] ?? nanoid();
            if (key !== b.key) tr.setNodeAttribute(b.pos, 'key', key);
          });
          // A list that starts at 3 or counts in letters has no stored form.
          eachBlock(now.doc, (node, pos) => {
            if (node.type.name !== 'orderedList' || (node.attrs.start === 1 && !node.attrs.type)) return;
            tr.setNodeAttribute(pos, 'start', 1).setNodeAttribute(pos, 'type', null);
          });
          return tr.docChanged ? tr.setStoredMarks(now.storedMarks) : null;
        },
      }),
    ];
  },
});

function wasEmpty(doc: PmNode, key: string): boolean {
  let empty = false;
  eachBlock(doc, (node) => {
    if (node.attrs.key === key) empty = node.content.size === 0;
  });
  return empty;
}

/** Paragraphs in one item are its lines; a list inside a list has no stored form, so an item says its level instead. */
const ListItem = Node.create({
  name: 'listItem',
  content: 'paragraph+',
  defining: true,
  parseHTML: () => [{ tag: 'li' }],
  renderHTML: ({ HTMLAttributes }) => ['li', HTMLAttributes, 0],
  // Tab moves an item's level (PartKeys); Shift+Tab at the first level takes it out of the list.
  addKeyboardShortcuts() {
    return { Enter: () => this.editor.commands.splitListItem(this.name), 'Shift-Tab': () => this.editor.commands.liftListItem(this.name) };
  },
  addProseMirrorPlugins: () => [new Plugin({ key: new PluginKey('pastedLists'), props: { transformPastedHTML: flatLists } })],
});

/** Merged cells and column widths have no stored form, so a cell has neither to set. */
const plainCell = () => ({ colspan: { default: 1, rendered: false, parseHTML: () => 1 }, rowspan: { default: 1, rendered: false, parseHTML: () => 1 }, colwidth: { default: null, rendered: false, parseHTML: () => null } });

/**
 * The top row is the table's columns, so it is always the header, also after its row was deleted or one was added above.
 * A table or chart block also gets the lines it lacks, as after a paste; one whose chart was deleted out of it goes.
 * The lines' length limits are kept here too.
 */
const HeaderRow = Extension.create<{ full?: (limit: number) => void }>({
  name: 'headerRow',
  addProseMirrorPlugins() {
    return [
      lineLimits(this.options.full),
      refusedBlocks(),
      new Plugin({
        key: new PluginKey('headerRow'),
        appendTransaction: (trs, _before, now) => {
          if (!trs.some((t) => t.docChanged)) return null;
          const { tableHeader, tableCell, tableTitle, tableNote, chartTitle, chartUnit, chartNote } = now.schema.nodes;
          const tr = now.tr;
          const missing: [number, typeof tableTitle][] = [];
          const emptied: [number, number][] = [];
          eachBlock(now.doc, (block, at) => {
            if (block.type.name === 'chartBlock') {
              const lines: string[] = [];
              let chartAt = 0;
              let drawn = false;
              block.forEach((line, offset) => {
                lines.push(line.type.name);
                if (line.type.name === 'chart') [chartAt, drawn] = [at + 1 + offset, !!line.attrs.data];
              });
              if (!drawn) return void emptied.push([at, at + block.nodeSize]);
              if (!lines.includes('chartTitle')) missing.push([at + 1, chartTitle]);
              if (!lines.includes('chartUnit')) missing.push([chartAt, chartUnit]);
              if (!lines.includes('chartNote')) missing.push([at + block.nodeSize - 1, chartNote]);
              return;
            }
            if (block.type.name !== 'tableBlock') return;
            if (block.firstChild!.type !== tableTitle) missing.push([at + 1, tableTitle]);
            block.forEach((table, tableAt) => {
              if (table.type.name !== 'table') return;
              table.forEach((row, rowAt, r) =>
                row.forEach((cell, cellAt) => {
                  const want = r === 0 ? tableHeader : tableCell;
                  if (cell.type !== want) tr.setNodeMarkup(at + 1 + tableAt + 1 + rowAt + 1 + cellAt, want);
                }),
              );
            });
            if (block.lastChild!.type !== tableNote) missing.push([at + block.nodeSize - 1, tableNote]);
          });
          // From the end, so an insert leaves the places before it where they are.
          for (const [pos, type] of missing.reverse()) tr.insert(pos, type.create());
          for (const [from, to] of emptied.reverse()) tr.delete(tr.mapping.map(from), tr.mapping.map(to));
          return tr.docChanged ? tr : null;
        },
      }),
    ];
  },
});

/** A stored file's id: never an address, so a pasted picture cannot point the page at another site. */
export const isFileId = (id: string | null | undefined): id is string => !!id && /^[\w-]{1,64}$/.test(id);

const atom = { group: 'block', atom: true, selectable: true, draggable: true } as const;

/** A chart's drawing. It stands only inside its block, which is what is selected, moved and deleted. */
const Chart = Node.create({
  name: 'chart',
  atom: true,
  selectable: false,
  addAttributes: () => ({ data: { default: null, parseHTML: (el) => chartData(el.getAttribute('data-chart')), renderHTML: (a) => ({ 'data-chart': JSON.stringify(a.data) }) } }),
  parseHTML: () => [{ tag: 'figure[data-chart]', getAttrs: (el) => (chartData(el.getAttribute('data-chart')) ? null : false) }],
  renderHTML: ({ HTMLAttributes }) => ['figure', HTMLAttributes],
});

const Picture = Node.create({
  name: 'picture',
  ...atom,
  addAttributes: () => ({
    fileId: { default: '', parseHTML: (el) => el.getAttribute('data-file-id'), renderHTML: (a) => ({ 'data-file-id': a.fileId }) },
    alt: { default: '', parseHTML: (el) => el.getAttribute('data-alt') ?? '', renderHTML: (a) => ({ 'data-alt': a.alt }) },
  }),
  parseHTML: () => [{ tag: 'figure[data-file-id]', getAttrs: (el) => (isFileId(el.getAttribute('data-file-id')) ? null : false) }],
  renderHTML: ({ HTMLAttributes }) => ['figure', HTMLAttributes],
});

const PageBreak = Node.create({
  name: 'pageBreak',
  ...atom,
  parseHTML: () => [{ tag: 'hr[data-page-break]' }],
  renderHTML: ({ HTMLAttributes }) => ['hr', { ...HTMLAttributes, 'data-page-break': '' }],
});

/** A `{name}` in the words: one thing on the page, marked, shown as written until a document holds values. */
const Field = Node.create({
  name: 'field',
  group: 'inline',
  inline: true,
  atom: true,
  addAttributes: () => ({ name: { default: '', parseHTML: (el) => el.getAttribute('data-field'), renderHTML: (a) => ({ 'data-field': a.name }) } }),
  parseHTML: () => [{ tag: 'span[data-field]', getAttrs: (el) => (/^[a-z][A-Za-z0-9_]{0,39}$/.test(el.getAttribute('data-field') ?? '') ? null : false) }],
  renderHTML: ({ node, HTMLAttributes }) => ['span', { ...HTMLAttributes, title: 'No value yet' }, `{${node.attrs.name}}`],
  renderText: ({ node }) => `{${node.attrs.name}}`,
  addProseMirrorPlugins: () => [factsPlugin(), placesPlugin()],
  addNodeView: () => factView,
  // So the words of a block read with the field in them.
  extendNodeSchema: (extension) => (extension.name === 'field' ? { leafText: (node: { attrs: { name: string } }) => `{${node.attrs.name}}` } : {}),
});

/** One short text typed in place inside a part; `hint` shows while it is empty. */
const field = (name: string, mark: string, hint: string) =>
  Node.create({
    name,
    content: 'inline*',
    defining: true,
    parseHTML: () => [{ tag: `div[data-${mark}]` }],
    renderHTML: () => ['div', { [`data-${mark}`]: '', 'data-hint': hint }, 0],
  });

/** A tile, a row of facts or a party: a fixed set of fields. */
const item = (name: string, mark: string, content: string) =>
  Node.create({
    name,
    content,
    isolating: true,
    parseHTML: () => [{ tag: `div[data-${mark}]` }],
    renderHTML: () => ['div', { [`data-${mark}`]: '' }, 0],
  });

/** A part of such items. With `boxed`, the sheets move it to the next page whole (lib/written/pages.ts). */
const part = (name: keyof typeof PARTS, boxed: boolean) =>
  Node.create({
    name,
    group: 'block',
    content: `${PARTS[name].item}{${PARTS[name].min},${PARTS[name].max}}`,
    isolating: true,
    selectable: true,
    parseHTML: () => [{ tag: `div[data-${name}]`, ...(boxed ? { contentElement: '[data-sheet-box]' } : {}) }],
    renderHTML: ({ HTMLAttributes }) => ['div', { ...HTMLAttributes, [`data-${name}`]: '' }, ...(boxed ? [['div', { 'data-sheet-box': '' }, 0]] : [0])] as never,
  });

/** The name of a party, under the drawn lines for a signature and a date, which nobody types in. */
const PartyName = Node.create({
  name: 'partyName',
  content: 'inline*',
  defining: true,
  parseHTML: () => [{ tag: 'div[data-party-name]', contentElement: '[data-text]' }],
  renderHTML: () => ['div', { 'data-party-name': '' }, ['div', { 'data-lines': '', contenteditable: 'false' }, ['span', 'Signature'], ['span', 'Date']], ['div', { 'data-text': '', 'data-hint': 'Name' }, 0]],
});

const PART_NODES = [
  part('figures', true),
  item('figureTile', 'tile', 'figureLabel figureValue figureNote'),
  field('figureLabel', 'figure-label', 'Label'),
  field('figureValue', 'figure-value', 'Value'),
  field('figureNote', 'figure-note', 'Note'),
  part('facts', false),
  item('factRow', 'fact', 'factName factValue'),
  field('factName', 'fact-name', 'Name'),
  field('factValue', 'fact-value', 'Value'),
  part('signature', true),
  item('party', 'party', 'partyFor partyName partyRole'),
  field('partyFor', 'party-for', 'For'),
  PartyName,
  field('partyRole', 'party-role', 'Role'),
];

const PartKeys = Extension.create({
  name: 'partKeys',
  // Before the editor's own Enter and Backspace, which would split or join the fields.
  priority: 1000,
  // A selection that starts in a field ends in it, however it was made (a key, a drag), so typing over it never empties
  // or replaces another field.
  addProseMirrorPlugins() {
    return [
      new Plugin({
        key: new PluginKey('fieldSelection'),
        appendTransaction: (_all, _old, state) => {
          const { $anchor, $head } = state.selection;
          if (!(state.selection instanceof TextSelection) || !FIELD_LIMITS[$anchor.parent.type.name] || $anchor.sameParent($head)) return null;
          return state.tr.setSelection(TextSelection.create(state.doc, $anchor.pos, $head.pos > $anchor.pos ? $anchor.end() : $anchor.start()));
        },
      }),
    ];
  },
  addKeyboardShortcuts() {
    const run = (change: (state: typeof this.editor.state) => ReturnType<typeof enterInPart>) => () => {
      const tr = change(this.editor.state);
      if (tr) this.editor.view.dispatch(tr);
      return !!tr;
    };
    // Tab past a chart's lines, or from any words in a column, goes on to the next column.
    const both = (inPart: (state: typeof this.editor.state) => ReturnType<typeof enterInPart>, key: LineKey, tab?: -1 | 1) => run((state) => inPart(state) ?? blockLineKey(state, key) ?? (tab ? columnTab(state, tab) : null));
    // Fields stand side by side and share a line on screen, so the browser's Home would go into the one beside, and with
    // Shift take its words into the selection. Home and End stop at the field's own edges.
    const edge = (at: 'start' | 'end', extend: boolean) => () => {
      const { $anchor, $head } = this.editor.state.selection;
      if (!FIELD_LIMITS[$head.parent.type.name]) return false;
      const head = at === 'start' ? $head.start() : $head.end();
      this.editor.view.dispatch(this.editor.state.tr.setSelection(TextSelection.create(this.editor.state.doc, extend ? $anchor.pos : head, head)).scrollIntoView());
      return true;
    };
    // Select all, in a field, is all of that field.
    const all = () => {
      const { $head } = this.editor.state.selection;
      if (!FIELD_LIMITS[$head.parent.type.name]) return false;
      this.editor.view.dispatch(this.editor.state.tr.setSelection(TextSelection.create(this.editor.state.doc, $head.start(), $head.end())));
      return true;
    };
    const noBreak = () => breaksNoLine(this.editor.state);
    return { 'Shift-Enter': noBreak, 'Mod-Enter': noBreak, 'Mod-a': all, Enter: both(enterInPart, 'enter'),Backspace: both(backspaceInPart, 'backspace'), Delete: both(deleteInPart, 'delete'), Tab: both((state) => indented(state, 1) ?? moveField(state, 1), 'next', 1), 'Shift-Tab': both((state) => indented(state, -1) ?? moveField(state, -1), 'previous', -1), Home: edge('start', false), 'Shift-Home': edge('start', true), End: edge('end', false), 'Shift-End': edge('end', true) };
  },
});

/** Two or three side by side, each a share of the width. It is stored as one part and those that stand in it. */
const Columns = Node.create({
  name: 'columns',
  group: 'block',
  content: 'column{2,3}',
  isolating: true,
  selectable: true,
  addAttributes: () => ({
    widths: {
      default: [50, 50],
      parseHTML: (el) => (el.getAttribute('data-columns') ?? '').split(' ').map(Number),
      renderHTML: (a) => ({ 'data-columns': (a.widths as number[]).join(' '), style: `grid-template-columns:${(a.widths as number[]).map((w) => `minmax(0, ${w}fr)`).join(' ')}` }),
    },
  }),
  parseHTML: () => [{ tag: 'div[data-columns]', contentElement: '[data-sheet-box]' }],
  renderHTML: ({ HTMLAttributes }) => ['div', HTMLAttributes, ['div', { 'data-sheet-box': '' }, 0]],
  addProseMirrorPlugins: () => [columnDrag()],
});

/** One column: the parts that may stand in one, and no other. */
const Column = Node.create({
  name: 'column',
  content: '(paragraph | heading | bulletList | orderedList | chartBlock | picture | unknownPiece)+',
  isolating: true,
  parseHTML: () => [{ tag: 'div[data-column]' }],
  renderHTML: () => ['div', { 'data-column': '' }, 0],
});

/** A piece of a kind this console does not know yet: kept in its place and never sent back changed. */
const UnknownPiece = Node.create({
  name: 'unknownPiece',
  ...atom,
  addAttributes: () => ({ raw: { default: null, rendered: false } }),
  renderHTML: ({ HTMLAttributes }) => ['figure', { ...HTMLAttributes, 'data-unknown': '' }, 'This part can’t be shown here. It is kept as it is.'],
});

export type BlockViews = Partial<Record<'chart' | 'picture', NodeViewRenderer>>;

/** `one` names the blocks one of which the editor holds: it then has a single block and keeps no history of its own, as one part of a slide does. */
export function documentExtensions({ views = {}, placeholder = '', full, one }: { views?: BlockViews; placeholder?: string; full?: (limit: number) => void; one?: string } = {}): Extensions {
  const drawn = (node: typeof Chart, name: keyof BlockViews) => (views[name] ? node.extend({ addNodeView: () => views[name]! }) : node);
  return [
    StarterKit.configure({
      heading: { levels: [1, 2, 3, 4, 5, 6] },
      listItem: false,
      blockquote: false,
      code: false,
      codeBlock: false,
      horizontalRule: false,
      strike: false,
      underline: false,
      document: false,
      ...(one ? { undoRedo: false as const, trailingNode: false as const } : {}),
      link: { openOnClick: false, autolink: false, protocols: ['http', 'https', 'mailto'], isAllowedUri: (href) => !!href && !!linkAddress(href), HTMLAttributes: { rel: 'noopener noreferrer nofollow', target: '_blank' } },
    }),
    one ? Doc.extend({ content: one }) : Doc,
    Cover,
    item('coverWords', 'cover-words', 'coverLabel coverTitle coverSubtitle'),
    coverLine('coverLabel', 'cover-label', 'Label'),
    coverLine('coverTitle', 'cover-title', 'A cover needs a title'),
    coverLine('coverSubtitle', 'cover-subtitle', 'Subtitle'),
    item('coverFigure', 'cover-figure', 'coverFigureValue coverFigureLabel'),
    coverLine('coverFigureValue', 'cover-figure-value', 'Figure'),
    coverLine('coverFigureLabel', 'cover-figure-label', 'What it is'),
    item('coverFact', 'cover-fact', 'coverFactName coverFactValue'),
    coverLine('coverFactName', 'cover-fact-name', 'Name'),
    // A fact's value may run to two lines, as a name and its firm do.
    field('coverFactValue', 'cover-fact-value', 'Value'),
    ListItem,
    // No column widths are stored, so the table is drawn plainly in a frame that scrolls sideways on its own.
    TableBlock,
    field('tableTitle', 'table-title', 'Title'),
    // A table stands only inside its block.
    Table.extend({ group: '' }).configure({ resizable: false, renderWrapper: true, View: null }),
    field('tableNote', 'table-note', 'Source'),
    // A row with no cells is a table with no columns, which the service does not store.
    TableRow.extend({ content: '(tableCell | tableHeader)+' }),
    TableHeader.extend({ content: 'paragraph+', addAttributes: plainCell }),
    TableCell.extend({ content: 'paragraph+', addAttributes: plainCell }),
    ChartBlock,
    field('chartTitle', 'chart-title', 'Title'),
    field('chartUnit', 'chart-unit', 'Unit'),
    drawn(Chart, 'chart'),
    field('chartNote', 'chart-note', 'Source'),
    drawn(Picture, 'picture'),
    PageBreak,
    Field,
    ...PART_NODES,
    PartKeys,
    Columns,
    Column,
    UnknownPiece,
    HeaderRow.configure({ full }),
    BlockKeys,
    Drawn,
    ...(placeholder ? [Placeholder.configure({ placeholder })] : []),
  ];
}
