/**
 * What one third of a header or footer may hold in its editor: at most three lines of text with bold and italic, fields
 * and one picture, which is what a Word header holds. Free of React so `node --test` can load it.
 */
import { Extension, Node, type Extensions, type JSONContent, type NodeViewRenderer } from '@tiptap/core';
import { Plugin, PluginKey } from '@tiptap/pm/state';
import { StarterKit } from '@tiptap/starter-kit';

import type { Line, Run, ZoneField } from '../types/written.ts';
import { factPieces, NO_FACTS, type Facts } from './facts.ts';
import { FIELD_NAMES, ZONE_LINES } from './zones.ts';

/** A value filled in on each page, typed as one piece that shows what this page reads. `shown` is only how it is drawn. */
const Field = Node.create({
  name: 'zoneField',
  group: 'inline',
  inline: true,
  atom: true,
  addAttributes: () => ({ field: { default: 'pageNumber', rendered: false }, shown: { default: '', rendered: false } }),
  renderHTML: ({ node }) => ['span', { class: 'rounded-sm bg-muted tabular-nums', title: FIELD_NAMES[node.attrs.field as ZoneField] }, node.attrs.shown || FIELD_NAMES[node.attrs.field as ZoneField]],
});

/** A `{name}` in the words, one piece that shows the fact's value or its mark. The words stored stay `{name}`. */
const Fact = Node.create({
  name: 'zoneFact',
  group: 'inline',
  inline: true,
  atom: true,
  addAttributes: () => ({ name: { default: '', rendered: false }, shown: { default: '', rendered: false }, missing: { default: false, rendered: false } }),
  renderHTML: ({ node }) => [node.attrs.missing ? 'mark' : 'span', node.attrs.missing ? {} : { class: 'rounded-sm bg-primary/10' }, node.attrs.shown],
  renderText: ({ node }) => `{${node.attrs.name}}`,
});

/** `src` is only how the editor draws it; the file id is what is kept. */
const Picture = Node.create({
  name: 'zonePicture',
  group: 'inline',
  inline: true,
  atom: true,
  addAttributes: () => ({ fileId: { default: '', rendered: false }, alt: { default: '', rendered: false }, widthMm: { default: 25, rendered: false }, src: { default: '', rendered: false } }),
  renderHTML: ({ node }) =>
    node.attrs.src ? ['img', { src: node.attrs.src, alt: node.attrs.alt }] : ['span', { class: 'rounded bg-muted px-1' }, node.attrs.alt || 'Picture'],
});

const Lines = Extension.create({
  name: 'zoneLines',
  addProseMirrorPlugins() {
    return [new Plugin({ key: new PluginKey('zoneLines'), filterTransaction: (tr) => !tr.docChanged || tr.doc.childCount <= ZONE_LINES })];
  },
});

/** `pictureView` is how the box draws the picture; it comes from React, which this file is free of. */
export const zoneExtensions = (pictureView?: NodeViewRenderer): Extensions => [
  StarterKit.configure({ blockquote: false, bulletList: false, code: false, codeBlock: false, dropcursor: false, gapcursor: false, hardBreak: false, heading: false, horizontalRule: false, link: false, listItem: false, listKeymap: false, orderedList: false, strike: false, trailingNode: false, underline: false }),
  Field,
  Fact,
  pictureView ? Picture.extend({ addNodeView: () => pictureView }) : Picture,
  Lines,
];

export function zoneContent(lines: Line[], images: Record<string, string>, shown: (field: ZoneField) => string = () => '', facts: Facts = NO_FACTS): JSONContent {
  const inline = (run: Run): JSONContent[] => {
    if (run.kind === 'field') return [{ type: 'zoneField', attrs: { field: run.field, shown: shown(run.field) } }];
    if (run.kind === 'image') return [{ type: 'zonePicture', attrs: { fileId: run.fileId, alt: run.alt, widthMm: run.widthMm, src: images[run.fileId] ?? '' } }];
    const marks = [...(run.bold ? [{ type: 'bold' }] : []), ...(run.italic ? [{ type: 'italic' }] : [])];
    return factPieces(run.text, facts).map((piece) => (piece.fact ? { type: 'zoneFact', attrs: { name: piece.fact, shown: piece.text, missing: !!piece.missing }, marks } : { type: 'text', text: piece.text, marks }));
  };
  return { type: 'doc', content: (lines.length ? lines : [[]]).map((line) => ({ type: 'paragraph', content: line.flatMap(inline) })) };
}

export function zoneLines(doc: JSONContent): Line[] {
  const lines = (doc.content ?? []).map((paragraph) => {
    const line: Run[] = [];
    // A fact and the words around it in the same look were one stored run.
    let fact = false;
    for (const node of paragraph.content ?? []) {
      if (node.type === 'zoneField') line.push({ kind: 'field', field: node.attrs!.field as ZoneField });
      else if (node.type === 'zonePicture') line.push({ kind: 'image', fileId: node.attrs!.fileId, alt: node.attrs!.alt, widthMm: node.attrs!.widthMm });
      else {
        const has = (type: string) => !!node.marks?.some((m) => m.type === type);
        const text = node.type === 'zoneFact' ? `{${node.attrs!.name}}` : (node.text ?? '');
        const last = line.at(-1);
        if ((fact || node.type === 'zoneFact') && last?.kind === 'text' && !!last.bold === has('bold') && !!last.italic === has('italic')) last.text += text;
        else line.push({ kind: 'text', text, ...(has('bold') && { bold: true }), ...(has('italic') && { italic: true }) });
      }
      fact = node.type === 'zoneFact';
    }
    return line;
  });
  // Empty lines after the last words say nothing.
  while (lines.length && !lines[lines.length - 1].length) lines.pop();
  return lines;
}
