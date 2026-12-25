import '../../lib/testing/render-hooks.ts';

import assert from 'node:assert/strict';
import { test } from 'node:test';

import * as React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

// The answers of a knowledge base test, drawn through the real components. A citation is a way to read the passage
// the answer stands on without leaving the test: every marker in the answer and every entry under it is a named
// control, and a citation that names no document stays plain text.

type Open = (documentId: string, page?: number, piece?: { number: number; version: string }) => void;

interface BaseCitation {
  n: number;
  documentId: string;
  title: string;
  section: string;
  page?: number;
  pieceNumber?: number | null;
  version: string;
  snippet: string;
}
interface BaseAnswer {
  shape: 'answer_with_citations';
  answer: string;
  citations: BaseCitation[];
  synthesisMs: number;
}
interface AgentCitation {
  n?: number | null;
  source: string;
  section: string;
  kbId?: string;
  kbName?: string;
  page?: number;
  pieceNumber?: number;
  quote?: string;
  documentId?: string;
  version?: string;
}
interface AgentTurn {
  reply: string;
  citations: AgentCitation[];
  toolCalls: { name: string; input: string; output: string }[];
  tookMs: number;
}
interface Answers {
  WrittenAnswer?: (props: { result: BaseAnswer; onOpen: Open }) => React.ReactElement;
  AgentAnswer?: (props: { answer: AgentTurn; onOpen: Open }) => React.ReactElement;
}
interface Cited {
  documentId?: string | null;
  page?: number | null;
  pieceNumber?: number | null;
  version?: string | null;
}
interface CitedPassage {
  citedPassage: (c: Cited) => { id: string; page?: number; piece?: { number: number; version: string } } | null;
}

// Read through a variable so the type check does not need what these modules do not hold yet.
const SHEET = './test-sheet.tsx';
const CITED = './cited-passage.ts';

const BASE: BaseAnswer = {
  shape: 'answer_with_citations',
  answer: 'A wire costs 25 dollars [1]. A stop costs 30 [2].',
  citations: [
    { n: 1, documentId: 'doc_wire', title: 'Wire fees', section: 'Outgoing', page: 3, pieceNumber: 4, version: 'v2', snippet: 'An outgoing wire costs 25 dollars.' },
    { n: 2, documentId: 'doc_stop', title: 'Stop payment fees', section: 'Checks', version: 'v1', snippet: 'A stop payment costs 30 dollars.' },
  ],
  synthesisMs: 420,
};

const AGENT: AgentTurn = {
  reply: 'Yes [1]. Also [2].',
  citations: [
    { source: 'Wire fees', section: 'Outgoing', kbId: 'kb_fees', kbName: 'Fees', page: 3, pieceNumber: 4, quote: 'An outgoing wire costs 25 dollars.', documentId: 'doc_wire', version: 'v2' },
    { source: 'Stop payment fees', section: 'Checks', kbId: 'kb_fees', kbName: 'Fees', quote: 'A stop payment costs 30 dollars.' },
  ],
  toolCalls: [],
  tookMs: 900,
};

const stay: Open = () => undefined;

/** Every button of the markup, whole: its opening tag and what it holds. */
const buttons = (html: string) => html.match(/<button\b[^>]*>[\s\S]*?<\/button>/g) ?? [];
const withTestId = (html: string, id: string) => buttons(html).filter((b) => b.slice(0, b.indexOf('>')).includes(`data-testid="${id}"`));
/** The markup with its buttons taken out: what is left is what a keyboard cannot reach. */
const plainText = (html: string) => html.replace(/<button\b[^>]*>[\s\S]*?<\/button>/g, '');
const opening = (button: string) => button.slice(0, button.indexOf('>') + 1);

test('each marker and each listed citation of the base answer is a named button, not text or a link away', async () => {
  const { WrittenAnswer } = (await import(SHEET)) as Answers;
  assert.equal(typeof WrittenAnswer, 'function', 'the test sheet shares the base answer so it can be drawn alone');
  const html = renderToStaticMarkup(React.createElement(WrittenAnswer!, { result: BASE, onOpen: stay }));

  const markers = withTestId(html, 'pg-marker').map(opening);
  assert.equal(markers.length, 2, html);
  for (const [i, title] of [[0, 'Wire fees'], [1, 'Stop payment fees']] as const) {
    assert.match(markers[i]!, /type="button"/, markers[i]);
    assert.ok(markers[i]!.includes(`aria-label="Citation ${i + 1}: open the passage in ${title}"`), markers[i]);
  }
  assert.doesNotMatch(plainText(html), /\[\d\]/, 'no marker is left as text beside its button');
  assert.match(html, /A wire costs 25 dollars/, 'the words around the markers are still the answer');

  const entries = withTestId(html, 'pg-citation-link');
  assert.equal(entries.length, 2, html);
  assert.ok(entries.every((e) => /type="button"/.test(opening(e))), entries.join('\n'));
  assert.ok(entries[0]!.includes('Wire fees') && entries[1]!.includes('Stop payment fees'), entries.join('\n'));
  assert.doesNotMatch(html, /<a\b[^>]*href="[^"]*doc_(wire|stop)/, 'a citation opens in place, never on another page');
});

test('a citation of the agent answer opens its passage when it names a document and stays text when it names none', async () => {
  const { AgentAnswer } = (await import(SHEET)) as Answers;
  assert.equal(typeof AgentAnswer, 'function', 'the test sheet shares the agent answer so it can be drawn alone');
  const html = renderToStaticMarkup(React.createElement(AgentAnswer!, { answer: AGENT, onOpen: stay }));

  const name = 'aria-label="Citation 1: open the passage in Wire fees"';
  const markers = withTestId(html, 'pg-marker').map(opening);
  assert.equal(markers.length, 1, html);
  assert.ok(/type="button"/.test(markers[0]!) && markers[0]!.includes(name), markers[0]);
  const entries = withTestId(html, 'pg-citation-link');
  assert.equal(entries.length, 1, html);
  assert.ok(/type="button"/.test(opening(entries[0]!)) && entries[0]!.includes('Wire fees'), entries[0]);

  // The second citation names no document: nothing to press, and nothing of it lost.
  assert.ok(buttons(html).every((b) => !b.includes('Citation 2') && !b.includes('Stop payment fees')), html);
  const rest = plainText(html);
  assert.ok(rest.includes('[2]') && rest.includes('Stop payment fees') && rest.includes('A stop payment costs 30 dollars.'), rest);
  assert.ok(!rest.includes('[1]'), 'the marker that can open is not also left as text');
});

/** A cited passage of an agent's reply, under the number the reply cites it by. */
const cited = (n: number, source: string, documentId: string): AgentCitation => ({ n, source, section: 'Fees', kbId: 'kb_fees', kbName: 'Fees', quote: `${source} in full.`, documentId, version: 'v1' });
const names = (html: string) => withTestId(html, 'pg-marker').map((b) => /aria-label="([^"]*)"/.exec(opening(b))?.[1]);

test('a reply citing only its second passage opens that passage from the marker, not a first one that is not there', async () => {
  const { AgentAnswer } = (await import(SHEET)) as Answers;
  const answer: AgentTurn = { reply: 'Stops cost 30 [2].', citations: [cited(2, 'Stop payment fees', 'doc_stop')], toolCalls: [], tookMs: 900 };
  const html = renderToStaticMarkup(React.createElement(AgentAnswer!, { answer, onOpen: stay }));

  assert.deepEqual(names(html), ['Citation 2: open the passage in Stop payment fees'], html);
  assert.doesNotMatch(plainText(html), /\[\d\]/, 'the marker is a button, not text nothing answers to');
});

test('markers cited out of order each open the passage of their own number', async () => {
  const { AgentAnswer } = (await import(SHEET)) as Answers;
  const answer: AgentTurn = { reply: 'Limits [3], then fees [1].', citations: [cited(3, 'Daily limits', 'doc_limits'), cited(1, 'Wire fees', 'doc_wire')], toolCalls: [], tookMs: 900 };
  const html = renderToStaticMarkup(React.createElement(AgentAnswer!, { answer, onOpen: stay }));

  assert.deepEqual(names(html), ['Citation 3: open the passage in Daily limits', 'Citation 1: open the passage in Wire fees'], html);
});

test('a pressed citation opens its document at the cited passage, and opens nothing without a document', async () => {
  const { citedPassage } = (await import(CITED)) as CitedPassage;
  assert.deepEqual(citedPassage({ documentId: 'doc_wire', page: 3, pieceNumber: 4, version: 'v2' }), { id: 'doc_wire', page: 3, piece: { number: 4, version: 'v2' } });
  // A piece is found by its number in one version: either alone names no passage.
  assert.deepEqual(citedPassage({ documentId: 'doc_wire', page: 3, pieceNumber: 4 }), { id: 'doc_wire', page: 3 });
  assert.deepEqual(citedPassage({ documentId: 'doc_wire', page: null, pieceNumber: null, version: 'v2' }), { id: 'doc_wire' });
  assert.equal(citedPassage({ page: 3, pieceNumber: 4, version: 'v2' }), null);
  assert.equal(citedPassage({ documentId: null }), null);
});
