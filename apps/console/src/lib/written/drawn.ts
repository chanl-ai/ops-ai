/**
 * The saved settings the page draws over the words: a paragraph's style and alignment, a heading's alignment, a table's
 * column widths, alignment and total row. They ride on the block as `kept` (kept-fields.ts) and are drawn with
 * decorations, so drawing them never changes what is saved. A picture reads its own (components/documents/block-views).
 */
import { Extension } from '@tiptap/core';
import type { Node as PmNode } from '@tiptap/pm/model';
import { Plugin, PluginKey } from '@tiptap/pm/state';
import { Decoration, DecorationSet } from '@tiptap/pm/view';

import type { Kept } from './kept-fields.ts';
import { markers } from './lists.ts';
import { eachBlock } from './walk.ts';

/** The kind of piece a block is, for the blocks whose settings are drawn here. */
const KIND: Record<string, string> = { paragraph: 'text', heading: 'heading', tableBlock: 'table', picture: 'image' };

/** A block's settings, or none where the block has since become another kind. */
export function settingsOf<T extends object>(node: PmNode): Partial<T> {
  const kept = node.attrs.kept as Kept | null;
  return kept && kept.kind === KIND[node.type.name] ? ((kept.attrs as Partial<T> | undefined) ?? {}) : {};
}

interface TableSettings {
  columnWidths: number[];
  align: string[];
  totalRow: boolean;
}

/** What each cell of a table is drawn with. A setting for each column holds only while the columns are as many. */
function cells(block: PmNode, at: number): Decoration[] {
  const { columnWidths, align, totalRow } = settingsOf<TableSettings>(block);
  if (!columnWidths && !align && !totalRow) return [];
  const out: Decoration[] = [];
  block.forEach((table, tableAt) => {
    if (table.type.name !== 'table') return;
    const columns = table.firstChild!.childCount;
    const widths = columnWidths?.length === columns ? columnWidths : null;
    const whole = widths?.reduce((sum, share) => sum + share, 0) ?? 0;
    const aligns = align?.length === columns ? align : null;
    table.forEach((row, rowAt, r) => {
      // The heading row alone is no total.
      const total = totalRow && r > 0 && r === table.childCount - 1;
      row.forEach((cell, cellAt, c) => {
        const style = [widths && `width:${(widths[c] * 100) / whole}%`, aligns && `text-align:${aligns[c]}`].filter(Boolean).join(';');
        if (!style && !total) return;
        const from = at + 1 + tableAt + 1 + rowAt + 1 + cellAt;
        out.push(Decoration.node(from, from + cell.nodeSize, { ...(style ? { style } : {}), ...(total ? { 'data-total': '' } : {}) }));
      });
    });
  });
  return out;
}

/**
 * What stands before each item of a list (lists.ts). It rides on the item's first line, so it moves with that line when
 * the line is put on the next sheet.
 */
function marksOf(list: PmNode, at: number): Decoration[] {
  const levels: number[] = [];
  list.forEach((item) => levels.push((item.attrs.level as number | null) ?? 0));
  const marks = markers(list.type.name === 'orderedList', levels);
  const out: Decoration[] = [];
  list.forEach((item, offset, i) => {
    const line = at + 1 + offset + 1;
    out.push(Decoration.node(line, line + item.firstChild!.nodeSize, { 'data-mark': marks[i] }));
  });
  return out;
}

/** Where a shaded box's title ends: a first line all in bold, with more under it. 0 for a box without one. */
export function titleOf(box: PmNode): number {
  let end = 0;
  for (let i = 0; i < box.childCount; i++) {
    const words = box.child(i);
    if (words.type.name === 'hardBreak') return i < box.childCount - 1 ? end : 0;
    if (!words.marks.some((mark) => mark.type.name === 'bold')) return 0;
    end += words.nodeSize;
  }
  return 0;
}

export function drawnOn(doc: PmNode): Decoration[] {
  const out: Decoration[] = [];
  eachBlock(doc, (block, at) => {
    if (block.type.name === 'tableBlock') return void out.push(...cells(block, at));
    if (block.type.name === 'orderedList' || block.type.name === 'bulletList') return void out.push(...marksOf(block, at));
    if (block.type.name === 'columns') {
      // Air over the row only under a heading, and when a column starts with one or with a titled chart. It is marked
      // here because a stylesheet cannot look for a title that has words.
      let titled = false;
      block.forEach((column) => {
        const first = column.firstChild!;
        titled ||= first.type.name === 'heading' || (first.type.name === 'chartBlock' && first.firstChild!.type.name === 'chartTitle' && first.firstChild!.content.size > 0);
      });
      return void (titled && doc.resolve(at).nodeBefore?.type.name === 'heading' && out.push(Decoration.node(at, at + block.nodeSize, { 'data-air': '' })));
    }
    if (block.type.name === 'figures') {
      // With no note under any tile, the line one would take is left out (components/documents/part-class.ts).
      let noted = false;
      block.forEach((tile) => (noted ||= tile.lastChild!.content.size > 0));
      return void (noted || out.push(Decoration.node(at, at + block.nodeSize, { 'data-bare': '' })));
    }
    if (block.type.name !== 'paragraph' && block.type.name !== 'heading') return;
    const { style, align } = settingsOf<{ style: string; align: string }>(block);
    const title = style === 'callout' ? titleOf(block) : 0;
    if (title) out.push(Decoration.inline(at + 1, at + 1 + title, { 'data-callout-title': '' }));
    if (style || align) out.push(Decoration.node(at, at + block.nodeSize, { ...(style ? { 'data-style': style } : {}), ...(align ? { 'data-align': align } : {}) }));
  });
  return out;
}

export const Drawn = Extension.create({
  name: 'drawnSettings',
  addProseMirrorPlugins() {
    return [new Plugin({ key: new PluginKey('drawnSettings'), props: { decorations: (state) => DecorationSet.create(state.doc, drawnOn(state.doc)) } })];
  },
});
