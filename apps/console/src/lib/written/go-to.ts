/**
 * Where an open thing stands on the page: the part it is in, and for a place in brackets the words to select. A part is
 * known by its key, which for a stored part is its id.
 */
import type { Node as PmNode } from '@tiptap/pm/model';

import { pieceOf } from './pieces.ts';
import { seen, standing } from './places.ts';
import type { Stop } from './to-fill.ts';
import { eachBlock } from './walk.ts';

export interface Range {
  from: number;
  to: number;
}

export function blockAt(doc: PmNode, key: string): { node: PmNode; pos: number } | null {
  let found: { node: PmNode; pos: number } | null = null;
  eachBlock(doc, (node, pos) => {
    if (node.attrs.key === key) found = { node, pos };
  });
  return found;
}

/** A textblock's words as the service reads them, each character with where it starts and ends on the page. */
function words(block: PmNode, start: number): { text: string; at: Range[] } {
  let text = '';
  const at: Range[] = [];
  block.forEach((inline, offset) => {
    const pos = start + 1 + offset;
    // A field reads as its mark, and a line break as one; neither can be selected part way.
    // Words that became a link are no longer read, as `seen` leaves them out.
    const linked = inline.marks.some((mark) => mark.type.name === 'link');
    const read = linked ? '\0'.repeat(inline.nodeSize) : inline.isText ? inline.text! : inline.type.name === 'field' ? `{${inline.attrs.name}}` : '\n';
    for (let i = 0; i < read.length; i++) at.push(inline.isText ? { from: pos + i, to: pos + i + 1 } : { from: pos, to: pos + inline.nodeSize });
    text += read;
  });
  return { text, at };
}

/** The first place under `node` that shows one of `entries`, the earliest in the text first. */
function inText(node: PmNode, pos: number, entries: string[]): Range | null {
  if (node.isTextblock) {
    const { text, at } = words(node, pos);
    let first: { index: number; length: number } | null = null;
    for (const entry of entries) {
      const shown = seen(entry);
      const index = shown ? text.indexOf(shown) : -1;
      if (index >= 0 && (!first || index < first.index)) first = { index, length: shown.length };
    }
    return first && { from: at[first.index].from, to: at[first.index + first.length - 1].to };
  }
  let found: Range | null = null;
  node.forEach((child, offset) => {
    found ??= inText(child, pos + 1 + offset, entries);
  });
  return found;
}

/** Every spot where a part still shows one of its places, judged as the service counts them: to mark on screen. */
export function placeRanges(doc: PmNode): Range[] {
  const out: Range[] = [];
  eachBlock(doc, (block, start) => {
    // A block kept as stored has no words on the page.
    if (!(block.attrs.kept as { toConfirm?: unknown } | null)?.toConfirm) return;
    const places = standing(pieceOf(block)).map(seen);
    const mark = (node: PmNode, pos: number) => {
      if (!node.isTextblock) return void node.forEach((child, offset) => mark(child, pos + 1 + offset));
      const { text, at } = words(node, pos);
      for (const place of places) {
        for (let index = text.indexOf(place); index >= 0; index = text.indexOf(place, index + place.length)) out.push({ from: at[index].from, to: at[index + place.length - 1].to });
      }
    };
    mark(block, start);
  });
  return out;
}

/** The words to select for a place. A table's stop names one of its open cells, counted in reading order. */
export function placeRange(doc: PmNode, stop: Extract<Stop, { kind: 'place' }>): Range | null {
  const block = blockAt(doc, stop.pieceId);
  if (!block) return null;
  if (stop.cell === undefined) return inText(block.node, block.pos, [stop.words]);
  const piece = pieceOf(block.node);
  const entries = ('toConfirm' in piece && piece.toConfirm) || [stop.words];
  const open: Range[] = [];
  block.node.descendants((node, offset) => {
    if (node.type.name !== 'tableCell' && node.type.name !== 'tableHeader') return true;
    const found = inText(node, block.pos + 1 + offset, entries);
    if (found) open.push(found);
    return false;
  });
  return open[stop.cell] ?? inText(block.node, block.pos, [stop.words]);
}
