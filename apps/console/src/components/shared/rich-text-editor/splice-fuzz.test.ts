// Random edits of every block kind: whatever the edit, the saved text must read back as the document the editor holds.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { getSchema } from '@tiptap/core';
import { Node as PmNode } from '@tiptap/pm/model';
import { MarkdownManager } from '@tiptap/markdown';
import { StarterKit } from '@tiptap/starter-kit';

import { MarkdownBlock, ReferenceNode, keepPlainText } from './markdown.ts';
import { spliceEdit } from './splice.ts';

const extensions = [StarterKit, MarkdownBlock, ReferenceNode];
const manager = new MarkdownManager({ extensions });
keepPlainText(manager);
const schema = getSchema(extensions);

type Json = { type: string; attrs?: Record<string, unknown>; content?: Json[]; text?: string };
const key = (doc: Json) => JSON.stringify(PmNode.fromJSON(schema, doc).toJSON());
const read = (src: string) => manager.parse(src) as Json;

const BLOCKS = [
  'Check the account.',
  'Ask what changed.',
  'Steps:',
  '## Rules',
  '# Refund',
  '- check the id\n- ask the cardholder',
  '1. one\n2. two',
  '```\nrun this\n```',
  '> as quoted',
  '---',
  '    if blocked: say so',
  'Fee\tAmount',
  'Use @tool:order_lookup first.',
  '| a | b |\n|---|---|\n| 1 | 2 |',
];
const BREAKS = ['\n', '\n\n', '\n\n\n\n'];

/** Small seeded generator, so a failure names the seed that reproduces it. */
function rng(seed: number) {
  let s = seed >>> 0;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const textIn = (n: Json): string => (n.text ?? '') + (n.content ?? []).map(textIn).join(' ');
const para = (text: string): Json => (text ? { type: 'paragraph', content: [{ type: 'text', text }] } : { type: 'paragraph' });

/** One edit the editor can make: a block's type changed (the Format menu), a line inserted, removed or typed into. */
function edit(doc: Json, r: () => number): Json {
  const next = structuredClone(doc);
  const blocks = (next.content ??= []);
  const at = Math.floor(r() * (blocks.length + 1));
  const pick = r();
  const node = blocks[Math.min(at, blocks.length - 1)];
  const i = Math.min(at, blocks.length - 1);
  if (pick < 0.3 && node) blocks[i] = para(textIn(node).replace(/\s+/g, ' ').trim());
  else if (pick < 0.4 && node) blocks[i] = { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text: textIn(node).replace(/\s+/g, ' ').trim() || 'Part' }] };
  else if (pick < 0.5 && node) blocks[i] = { type: 'bulletList', content: [{ type: 'listItem', content: [para(textIn(node).replace(/\s+/g, ' ').trim() || 'item')] }] };
  else if (pick < 0.65) blocks.splice(at, 0, para(r() < 0.5 ? '' : 'Next part.'));
  else if (pick < 0.75 && node) blocks.splice(i, 1);
  else if (node?.type === 'paragraph') blocks[i] = para(`${textIn(node)}x`.trim());
  else blocks.splice(at, 0, { type: 'horizontalRule' });
  return next;
}

test('a few thousand random edits of every block kind each save text that reads back as the editor document', (t) => {
  let edits = 0;
  const broken: string[] = [];
  for (let seed = 1; seed <= 600; seed++) {
    const r = rng(seed);
    const n = 2 + Math.floor(r() * 5);
    let src = Array.from({ length: n }, (_, k) => BLOCKS[Math.floor(r() * BLOCKS.length)] + (k < n - 1 ? BREAKS[Math.floor(r() * BREAKS.length)] : '\n')).join('');
    let doc = read(src);
    for (let step = 0; step < 5; step++) {
      const want = edit(doc, r);
      // An edit the library itself cannot write and read back is not the splice's to keep.
      if (key(read(manager.serialize(want))) !== key(want)) continue;
      edits++;
      const saved = spliceEdit(manager as never, schema, src, want);
      if (key(read(saved)) !== key(want)) {
        broken.push(`seed ${seed} step ${step}: ${JSON.stringify(src)} -> ${JSON.stringify(saved)}`);
        break;
      }
      [src, doc] = [saved, want];
    }
  }
  assert.ok(edits > 2000, `only ${edits} edits ran`);
  t.diagnostic(`random edits: ${edits - broken.length} of ${edits} read back as the editor document`);
  assert.equal(broken.length, 0, `${broken.length} of ${edits} edits read back as another document, e.g.\n${broken.slice(0, 5).join('\n')}`);
});
