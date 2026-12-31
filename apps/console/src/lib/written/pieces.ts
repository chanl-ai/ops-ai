/** Pieces as files-service stores them, and the editor's blocks: one to one, both ways. */
import type { JSONContent } from '@tiptap/core';
import type { Node as PmNode, Schema } from '@tiptap/pm/model';

import type { Piece, StoredPiece } from '../types/written.ts';
import { chartOnly, type ChartData } from './chart-data.ts';
import { fieldRuns, readInline, writeInline, writeLines } from './inline.ts';
import { fitColumns, keptOf, withKept, type Kept } from './kept-fields.ts';
import { markers } from './lists.ts';
import { PARTS } from './parts.ts';
import { settled } from './places.ts';
import { eachBlock } from './walk.ts';

const paragraph = (text: string, attrs?: Record<string, unknown>): JSONContent => {
  const content = readInline(text);
  return { type: 'paragraph', ...(attrs ? { attrs } : {}), ...(content.length ? { content } : {}) };
};

const within = (name: keyof typeof PARTS, count: number) => count >= PARTS[name].min && count <= PARTS[name].max;

/** A tile, a row or a party: each field's name with its words. */
const fields = (type: string, of: [string, string | null | undefined][]): JSONContent => ({
  type,
  content: of.map(([name, text]) => {
    const content = readInline(text ?? '');
    return { type: name, ...(content.length ? { content } : {}) };
  }),
});

/** How the key of a column's own empty line starts: a line that is there to type in and was never stored. */
export const blankKey = 'empty-';

/** The block for a piece. A piece this console cannot draw is a locked block that holds it as it came. */
export function blockOf(piece: Piece, key: string | null = null): JSONContent {
  const attrs = { key, kept: keptOf(piece) };
  /** A title, unit or note line. */
  const words = (type: string, text: string | null | undefined): JSONContent => ({ ...paragraph(text ?? ''), type });
  switch (piece.kind) {
    case 'text':
      return paragraph(piece.text, attrs);
    case 'heading': {
      const content = readInline(piece.text);
      return { type: 'heading', attrs: { ...attrs, level: piece.level }, ...(content.length ? { content } : {}) };
    }
    case 'list':
      if (!piece.items.length) break;
    {
      // How far in each item sits is held by the item, so it follows the items as they are added and removed.
      const levels = piece.attrs?.levels;
      const item = (t: string, i: number): JSONContent => ({ type: 'listItem', ...(levels?.length === piece.items.length ? { attrs: { level: levels[i] } } : {}), content: [paragraph(t)] });
      return { type: piece.ordered ? 'orderedList' : 'bulletList', attrs, content: piece.items.map(item) };
    }
    case 'table': {
      if (!piece.columns.length || piece.rows.some((r) => r.length !== piece.columns.length)) break;
      const row = (type: string, cells: string[]) => ({ type: 'tableRow', content: cells.map((t) => ({ type, content: [paragraph(t)] })) });
      const table = { type: 'table', content: [row('tableHeader', piece.columns), ...piece.rows.map((r) => row('tableCell', r))] };
      return { type: 'tableBlock', attrs, content: [words('tableTitle', piece.title), table, words('tableNote', piece.sourceNote)] };
    }
    case 'chart':
      return { type: 'chartBlock', attrs, content: [words('chartTitle', piece.title), words('chartUnit', piece.unit), { type: 'chart', attrs: { data: chartOnly(piece) } }, words('chartNote', piece.sourceNote)] };
    case 'image':
      return { type: 'picture', attrs: { ...attrs, fileId: piece.fileId, alt: piece.alt } };
    case 'pageBreak':
      return { type: 'pageBreak', attrs };
    case 'figures':
      if (!within('figures', piece.items.length)) break;
      return { type: 'figures', attrs, content: piece.items.map((i) => fields('figureTile', [['figureLabel', i.label], ['figureValue', i.value], ['figureNote', i.note]])) };
    case 'facts':
      if (!within('facts', piece.rows.length) || piece.rows.some((r) => r.length !== 2)) break;
      return { type: 'facts', attrs, content: piece.rows.map(([name, value]) => fields('factRow', [['factName', name], ['factValue', value]])) };
    case 'signature':
      if (!within('signature', piece.parties.length)) break;
      return { type: 'signature', attrs, content: piece.parties.map((p) => fields('party', [['partyFor', p.for], ['partyName', p.name], ['partyRole', p.role]])) };
    case 'columns': {
      // What stands in them is put in by `contentOf`; each column has a line to type in until then.
      const widths = piece.attrs?.widths ?? [50, 50];
      return { type: 'columns', attrs: { ...attrs, widths }, content: widths.map((_, i) => ({ type: 'column', content: [{ type: 'paragraph', attrs: { key: `${blankKey}${key}-${i}` } }] })) };
    }
    case 'cover':
      return {
        type: 'cover',
        attrs: { ...attrs, pictureFileId: piece.pictureFileId ?? null, logoFileId: piece.logoFileId ?? null },
        content: [
          fields('coverWords', [['coverLabel', piece.label], ['coverTitle', piece.title], ['coverSubtitle', piece.subtitle]]),
          ...(piece.figures ?? []).map(([value, label]) => fields('coverFigure', [['coverFigureValue', value], ['coverFigureLabel', label]])),
          ...(piece.facts ?? []).map(([name, value]) => fields('coverFact', [['coverFactName', name], ['coverFactValue', value]])),
        ],
      };
  }
  return { type: 'unknownPiece', attrs: { ...attrs, raw: piece } };
}

const textIn = (node: PmNode): string => writeInline((node.toJSON() as JSONContent).content);
const childrenOf = (node: PmNode): PmNode[] => Array.from({ length: node.childCount }, (_, i) => node.child(i));
/** An item or a cell is one string; its paragraphs are the lines of it. */
const linesIn = (node: PmNode): string => writeLines(childrenOf(node).map((line) => (line.toJSON() as JSONContent).content));

/** The words of each named line of a block, the empty and missing ones left out. */
function wordsOf(lines: PmNode[], names: Record<string, string>): Record<string, string> {
  return Object.fromEntries(lines.filter((n) => names[n.type.name] && n.content.size).map((n) => [names[n.type.name], textIn(n)]));
}

/** A list's item levels, over whatever was kept: none where no item has one. */
function withLevels(piece: Piece, node: PmNode): Piece {
  if (piece.kind !== 'list') return piece;
  const { levels: _old, ...attrs } = piece.attrs ?? {};
  const levels = childrenOf(node).map((item) => item.attrs.level as number | null);
  const next = levels.some((l) => l != null) ? { ...attrs, levels: levels.map((l) => l ?? 0) } : attrs;
  const { attrs: _held, ...rest } = piece;
  return (Object.keys(next).length ? { ...rest, attrs: next } : rest) as Piece;
}

/** The piece a block stands for, with no id. */
export function pieceOf(node: PmNode): Piece {
  if (node.type.name === 'unknownPiece') return node.attrs.raw as Piece;
  return withLevels(fitColumns(withKept(editedOf(node), node.attrs.kept as Kept | null)), node);
}

/** The part of a block's piece the editor writes. */
function editedOf(node: PmNode): Piece {
  switch (node.type.name) {
    case 'heading':
      return { kind: 'heading', level: node.attrs.level as number, text: textIn(node) };
    case 'bulletList':
    case 'orderedList':
      return { kind: 'list', ordered: node.type.name === 'orderedList', items: childrenOf(node).map(linesIn) };
    case 'tableBlock': {
      const lines = childrenOf(node);
      const cells = childrenOf(lines.find((n) => n.type.name === 'table')!).map((row) => childrenOf(row).map(linesIn));
      const width = Math.max(...cells.map((row) => row.length));
      const [columns, ...rows] = cells.map((row) => [...row, ...Array<string>(width - row.length).fill('')]);
      return { kind: 'table', columns, rows, ...wordsOf(lines, { tableTitle: 'title', tableNote: 'sourceNote' }) };
    }
    case 'chartBlock': {
      const lines = childrenOf(node);
      const chart = lines.find((n) => n.type.name === 'chart')!.attrs.data as ChartData;
      return { kind: 'chart', ...chart, ...wordsOf(lines, { chartTitle: 'title', chartUnit: 'unit', chartNote: 'sourceNote' }) };
    }
    case 'picture':
      return { kind: 'image', fileId: node.attrs.fileId as string, alt: node.attrs.alt as string };
    case 'pageBreak':
      return { kind: 'pageBreak' };
    case 'cover': {
      const lines = childrenOf(node.firstChild!);
      const title = textIn(lines[1]!);
      const rows = (type: string) => childrenOf(node).filter((c) => c.type.name === type).map((c) => childrenOf(c).map(textIn));
      const figures = rows('coverFigure');
      const facts = rows('coverFact');
      return { kind: 'cover', title, ...wordsOf(lines, { coverLabel: 'label', coverSubtitle: 'subtitle' }), ...(figures.length ? { figures } : {}), ...(facts.length ? { facts } : {}), ...(node.attrs.pictureFileId ? { pictureFileId: node.attrs.pictureFileId as string } : {}), ...(node.attrs.logoFileId ? { logoFileId: node.attrs.logoFileId as string } : {}) };
    }
    case 'columns':
      return { kind: 'columns', attrs: { widths: node.attrs.widths as number[] } };
    case 'figures':
      return {
        kind: 'figures',
        items: childrenOf(node).map((tile) => {
          const [label, value, note] = childrenOf(tile).map(textIn);
          return { value, label, note };
        }),
      };
    case 'facts':
      return { kind: 'facts', rows: childrenOf(node).map((row) => childrenOf(row).map(textIn)) };
    case 'signature':
      return {
        kind: 'signature',
        parties: childrenOf(node).map((party) => {
          const [of, name, role] = childrenOf(party).map(textIn);
          return { for: of, name, role };
        }),
      };
    default:
      return { kind: 'text', text: textIn(node) };
  }
}

/** A block of the document as a save compares it. */
export interface Block {
  key: string;
  piece: Piece;
  /** The piece as one string: equal strings are equal pieces. */
  same: string;
  /** An empty line or heading: there to type in, and not stored. */
  blank: boolean;
  /** The key of the `columns` block it stands in, and which column. */
  parent?: string;
  column?: number;
}

// A block's node is the same object until it changes, so a keystroke reads only the block it is in.
const read = new WeakMap<PmNode, Pick<Block, 'piece' | 'same' | 'blank'>>();

export function blocksOf(doc: PmNode): Block[] {
  const out: Block[] = [];
  eachBlock(doc, (node, _pos, within) => {
    let held = read.get(node);
    if (!held) {
      const piece = pieceOf(node);
      const words = piece.kind === 'text' || piece.kind === 'heading' ? [piece.text] : piece.kind === 'list' ? piece.items : null;
      // Settled as a stored part is (sameOf), so a list that no longer stands is no change.
      held = { piece, same: JSON.stringify(settled(piece)), blank: !!words && words.every((w) => w === '') };
      read.set(node, held);
    }
    out.push({ key: node.attrs.key as string, ...held, ...within });
  });
  return out;
}

/** The content a list of stored pieces opens as; an empty one opens on a line to type in. */
export function contentOf(pieces: StoredPiece[]): JSONContent {
  const content: JSONContent[] = [];
  const columns = new Map<string, JSONContent[]>();
  for (const { id, parent, column, ...piece } of pieces) {
    const block = blockOf(piece as Piece, id);
    const into = parent ? columns.get(parent)?.[column ?? 0] : undefined;
    if (!into) content.push(block);
    else {
      // The first part takes the place of the column's empty line.
      if (String(into.content![0]?.attrs?.key).startsWith(blankKey)) into.content = [];
      into.content!.push(block);
    }
    if (block.type === 'columns') columns.set(id, block.content!);
  }
  // A line follows a cover, so there is somewhere to type under it. It is sent only once something is typed.
  if (!content.length || (content.length === 1 && content[0]!.type === 'cover')) content.push({ type: 'paragraph', attrs: { key: 'first-line' } });
  return { type: 'doc', content };
}

/** A piece in words, one string a line, for where it is shown outside the document. */
export function linesOf(piece: Piece): string[] {
  const plain = (text: string) => fieldRuns(text).map((r) => r.text).join('');
  switch (piece.kind) {
    case 'text':
    case 'heading':
      return [plain(piece.text)];
    case 'list': {
      const levels = piece.items.map((_, i) => piece.attrs?.levels?.[i] ?? 0);
      const before = markers(piece.ordered, levels);
      return piece.items.map((t, i) => `${'   '.repeat(levels[i])}${before[i]} ${plain(t)}`);
    }
    case 'table':
      return [...(piece.title ? [plain(piece.title)] : []), ...[piece.columns, ...piece.rows].map((row) => row.map(plain).join(' | ')), ...(piece.sourceNote ? [plain(piece.sourceNote)] : [])];
    case 'chart':
      return [
        piece.title ? plain(piece.title) : `${piece.type[0].toUpperCase()}${piece.type.slice(1)} chart`,
        ...(piece.unit ? [plain(piece.unit)] : []),
        ...piece.series.map((s) => `${s.name}: ${piece.categories.map((c, i) => `${c} ${s.values[i]}`).join(', ')}`),
        ...(piece.target ? [`${piece.target.label || 'Target'}: ${piece.target.value}`] : []),
        ...(piece.sourceNote ? [plain(piece.sourceNote)] : []),
      ];
    case 'image':
      return [piece.alt ? `Picture: ${piece.alt}` : 'Picture'];
    case 'pageBreak':
      return ['Page break'];
    case 'figures':
      return piece.items.map((i) => [i.label, i.value, i.note].map(plain).filter(Boolean).join(' · '));
    case 'facts':
      return piece.rows.map((r) => r.map(plain).join(': '));
    case 'signature':
      return piece.parties.map((p) => [p.for, p.name, p.role].map(plain).filter(Boolean).join(' · '));
    case 'cover':
      return [piece.label, piece.title, piece.subtitle, ...[...(piece.figures ?? []), ...(piece.facts ?? [])].map((row) => row.filter(Boolean).join(' · '))].flatMap((line) => (line ? [plain(line)] : []));
    default:
      return ['A part this page can’t show'];
  }
}

/** A stored piece as the editor gives it back when nobody touches it, so a later comparison is like with like. */
export const sameOf = (schema: Schema, piece: Piece): string => JSON.stringify(settled(pieceOf(schema.nodeFromJSON(blockOf(piece)))));
