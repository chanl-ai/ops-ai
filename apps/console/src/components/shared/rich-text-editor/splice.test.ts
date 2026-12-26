// An edit must change only the edited block of the stored text; every other line keeps its exact bytes.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { getSchema } from '@tiptap/core';
import { Node as PmNode } from '@tiptap/pm/model';
import { MarkdownManager } from '@tiptap/markdown';
import { StarterKit } from '@tiptap/starter-kit';

import { MarkdownBlock, ReferenceNode, keepPlainText } from './markdown.ts';
import { blockAtLine, spliceEdit } from './splice.ts';

const extensions = [StarterKit, MarkdownBlock, ReferenceNode];
const manager = new MarkdownManager({ extensions });
keepPlainText(manager);
const schema = getSchema(extensions);

const SRC = ['# Refund *** 123 ****', '', 'Keep _x_ and order_id as written, and <tag> too.', '', '* if the order is new:', '    * refund in full', '* otherwise:', '    * offer credit', '', 'Last line @tool:order_lookup.', '', '```', 'a_b * c <d>', '', 'e', '```', ''].join('\n');

/** The document as the editor would hold it after `edit` changed it. */
const edited = (edit: (doc: { content: any[] }) => void) => {
  const doc = manager.parse(SRC) as { content: any[] };
  edit(doc);
  return doc;
};
const textOf = (block: any): any => block.content.find((n: any) => n.type === 'text');

test('editing one line leaves every other line byte-identical', () => {
  const doc = edited((d) => {
    textOf(d.content[1]).text = 'Keep _x_ and order_id as written, and <tag> too, then stop.';
  });
  const out = spliceEdit(manager as never, schema, SRC, doc);
  // The edited paragraph is written by the library (here it escapes `_x_`), so compare every other line.
  const lines = (s: string) => s.split('\n');
  const [a, b] = [lines(out), lines(SRC)];
  assert.equal(a.length, b.length);
  a.forEach((line, i) => {
    if (i !== 2) assert.equal(line, b[i]);
  });
});

test('an unedited document comes back as the same text', () => {
  assert.equal(spliceEdit(manager as never, schema, SRC, manager.parse(SRC)), SRC);
});

test('an edit inside a nested bullet rewrites only that list', () => {
  const doc = edited((d) => {
    const list = d.content.find((n) => n.type === 'bulletList');
    textOf(list.content[0].content[1].content[0].content[0]).text = 'refund in full today';
  });
  const out = spliceEdit(manager as never, schema, SRC, doc);
  assert.ok(out.startsWith(SRC.slice(0, SRC.indexOf('* if the order'))), 'blocks before the list are untouched');
  assert.ok(out.endsWith(SRC.slice(SRC.indexOf('Last line'))), 'blocks after the list are untouched');
  assert.ok(out.includes('refund in full today'));
});

test('text edited in the Markdown view is unchanged by a visit to the formatted view', () => {
  const typed = SRC.replace('Last line @tool:order_lookup.', 'Last line @tool:order_lookup and @knowledge:refund-policy, 2 * 3 = 6.');
  assert.equal(spliceEdit(manager as never, schema, typed, manager.parse(typed)), typed);
});

// Markdown the editor has no node for, and blank lines the editor reads as empty paragraphs.
const WIDE = ['# Plan', '', 'First step.', '', '', '', 'Second step.', '', '| a | b |', '|---|---|', '| 1 | 2 |', '', '![diagram](https://example.com/d.png)', '', '[policy]: https://example.com/policy "Policy"', '', 'See [policy].', '', '- [ ] check the id', '- [x] ask the cardholder', '', 'Last step @tool:order_lookup and done'].join('\n');
const wide = (src: string) => manager.parse(src) as { content: any[] };
const typeInto = (src: string, at: number, more: string) => {
  const doc = wide(src);
  const para = doc.content[at];
  para.content[para.content.length - 1].text += more;
  return spliceEdit(manager as never, schema, src, doc);
};

test('typing in a paragraph beside empty paragraphs adds only the typed letters, however many times', () => {
  let src = WIDE;
  for (let i = 0; i < 5; i++) src = typeInto(src, 1, 'x');
  assert.equal(src, WIDE.replace('First step.', 'First step.xxxxx'));
});

test('an edit leaves a table, an image, a link definition and a task list exactly as they were', () => {
  const out = typeInto(WIDE, 1, ' now');
  assert.equal(out, WIDE.replace('First step.', 'First step. now'));
  assert.equal(spliceEdit(manager as never, schema, WIDE, wide(WIDE)), WIDE);
});

// Adding and removing whole blocks. Each result must read back as the document the editor held, and the blocks the edit
// did not touch must keep their text.
const keyOf = (n: any) => JSON.stringify(PmNode.fromJSON(schema, n).toJSON());
const readBack = (text: string) => ((manager.parse(text).content ?? []) as any[]).map(keyOf);
const HEADING = { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text: 'Mid' }] };
const withDoc = (src: string, change: (blocks: any[]) => any[]) => {
  const next = change([...(manager.parse(src).content as any[])]);
  return { out: spliceEdit(manager as never, schema, src, { type: 'doc', content: next } as never), next };
};

test('a block inserted between two empty paragraphs of one run of blank lines keeps both empty paragraphs', () => {
  const { out, next } = withDoc('A\n\n\n\n\n\nB', (d) => (d.splice(2, 0, HEADING), d));
  assert.deepEqual(readBack(out), next.map(keyOf));
  assert.ok(out.startsWith('A') && out.endsWith('B'));
});

test('a block deleted between two runs of blank lines leaves both runs, and between plain blank lines leaves one', () => {
  assert.equal(withDoc('A\n\n\n\nB\n\n\n\nC', (d) => d.filter((_, i) => i !== 2)).out, 'A\n\n\n\n\n\nC');
  assert.equal(withDoc('A\n\nB\n\nC', (d) => d.filter((_, i) => i !== 1)).out, 'A\n\nC');
});

test('deleting the first or the last block leaves no stray blank lines at that end', () => {
  assert.equal(withDoc('A\n\nB\n\nC', (d) => d.slice(1)).out, 'B\n\nC');
  assert.equal(withDoc('A\n\nB\n\nC', (d) => d.slice(0, -1)).out, 'A\n\nB');
  assert.equal(withDoc('A\n\nB', () => []).out, '');
});

test('a block added at the start or the end keeps the other blocks exactly', () => {
  assert.equal(withDoc('A\n\nB\n', (d) => [HEADING, ...d]).out, '## Mid\n\nA\n\nB\n');
  assert.equal(withDoc('A\n\nB\n', (d) => [...d, HEADING]).out, 'A\n\nB\n\n## Mid');
});

test('a line of the text is found in the block that holds it, and one past the end in the last block', () => {
  const src = 'A\n\n\n\nB\n\n- x\n- y\n\nC';
  // Blocks: A, an empty paragraph, B, the list, C.
  assert.deepEqual([1, 5, 7, 8, 10, 40].map((line) => blockAtLine(manager as never, schema, src, line)), [0, 2, 3, 3, 4, 4]);
});

test('when the blocks do not line up with the text, the whole document is written again', () => {
  // A lexer that finds no blocks in text that reads as two paragraphs is a text the splice cannot cut.
  const unreadable = { instance: { lexer: () => [] }, parse: (t: string) => manager.parse(t), serialize: (d: never) => manager.serialize(d) };
  const doc = manager.parse('A\n\nB');
  assert.equal(spliceEdit(unreadable as never, schema, 'A\n\nB', doc), manager.serialize(doc));
  assert.equal(spliceEdit(unreadable as never, schema, 'A\n\nB', { type: 'doc', content: [] }), '');
});

const nodesOf = (n: any): string[] => [n.type, ...(n.content ?? []).flatMap(nodesOf)];

test('indented lines of a plain-text skill stay indented text through a load, an edit and a save', () => {
  const plain = ['If power is already reported:', '', '    Give the restore time.', '', 'Otherwise:', '', '    Log a new outage.', ''].join('\n');
  const doc = manager.parse(plain) as { content: any[] };
  assert.ok(!doc.content.flatMap(nodesOf).includes('codeBlock'), 'no indented line reads as code');
  textOf(doc.content[1]).text = '    Give the restore time, then say sorry.';
  const out = spliceEdit(manager as never, schema, plain, doc);
  assert.ok(out.includes('\n    Give the restore time, then say sorry.'), out);
  assert.ok(!out.includes('```'), out);
  // The next open reads it the same way, and the other indented line keeps its bytes.
  assert.ok(!(manager.parse(out) as { content: any[] }).content.flatMap(nodesOf).includes('codeBlock'));
  assert.ok(out.includes('\n    Log a new outage.\n'), out);
});

test('editing a list under a heading keeps the heading and list adjacent, and undoing restores the text', () => {
  const src = '## Rules\n- a\n- b\n';
  const doc = manager.parse(src) as { content: any[] };
  textOf(doc.content[1].content[1].content[0]).text = 'b2';
  const out = spliceEdit(manager as never, schema, src, doc);
  assert.equal(out, '## Rules\n- a\n- b2\n');
  assert.equal(spliceEdit(manager as never, schema, out, manager.parse(src)), src);
});

test('text typed or pasted on a new line between two blocks stays its own block', () => {
  const src = 'Check the account.\n\n    if blocked: say so\n';
  const opened = manager.parse(src) as { content: any[] };
  opened.content.splice(1, 0, { type: 'paragraph' });
  const withLine = spliceEdit(manager as never, schema, src, opened);
  opened.content[1] = { type: 'paragraph', content: [{ type: 'text', text: 'Fee\tAmount\nLate\t25' }] };
  assert.equal(spliceEdit(manager as never, schema, withLine, opened), 'Check the account.\n\nFee\tAmount\nLate\t25\n\n    if blocked: say so\n');
});

test('a heading turned off above a line one break away stays two blocks', () => {
  const src = '## Rules\nCheck the account.\n';
  const doc = manager.parse(src) as { content: any[] };
  doc.content[0] = { type: 'paragraph', content: doc.content[0].content };
  const out = spliceEdit(manager as never, schema, src, doc);
  assert.deepEqual((manager.parse(out) as { content: any[] }).content.map((n) => n.type), ['paragraph', 'paragraph']);
});
