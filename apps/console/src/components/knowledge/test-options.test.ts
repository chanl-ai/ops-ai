import assert from 'node:assert/strict';
import { test } from 'node:test';

// The Test panel lets a person try a search with other options for one run before saving them. The request, the
// words under a run, the changed line, the save confirmation and the saved settings are made from the same options by
// one module, so they cannot disagree.

interface Saved {
  threshold: number;
  meaningThreshold: number;
  searchMode?: string;
  rerank?: boolean;
  answer?: boolean;
  limit?: number;
  free?: boolean;
}

interface Options {
  agentId: string | null;
  collection: string | null;
  threshold: number;
  meaningThreshold: number;
  searchMode: string;
  rerank: boolean;
  answer: boolean;
  limit: number;
}

interface Body {
  question: string;
  collection?: string;
  threshold?: number;
  meaningThreshold?: number;
  trial?: Record<string, unknown>;
}

interface Api {
  start(saved: Saved): Options;
  raised(value: number, saved: number): number;
  settled(options: Options, saved: Saved): Options;
  changed(
    options: Options,
    saved: Saved,
  ): { agent: boolean; collection: boolean; threshold: boolean; meaningThreshold: boolean; any: boolean };
  body(question: string, options: Options, saved: Saved): Body;
  ranWith(options: Options, saved: Saved, search: { ran: string[]; rerank: boolean; answer: boolean }): string;
  summary(passages: number, tookMs: number, ranWith: string): string;
  meaningDown(lanes: { ran: string[]; skipped: { lane: string }[] }): boolean;
  changedLine(options: Options, saved: Saved): string | null;
  moreHint(options: Options, saved: Saved, agentName?: string): string;
  saveDetails(options: Options, saved: Saved): { label: string; value: string }[];
  notSaved(options: Options): string | null;
  reset(options: Options, saved: Saved): Options;
  settingsPatch(options: Options, saved: Saved): { retrieval: { threshold?: number; meaningThreshold?: number } } | null;
  outcome(
    run: { failed?: boolean; passages?: number },
    indexedPassages: number,
  ): 'error' | 'nothing_indexed' | 'no_results' | 'results';
}

// A variable path, so the type check does not need the module to compile this file.
async function load(): Promise<Api> {
  const path = './test-options.ts';
  const { testOptions } = (await import(path)) as { testOptions: Api };
  return testOptions;
}

const SAVED: Saved = { threshold: 0.5, meaningThreshold: 0.38 };
// A base that says nothing of its mode, rerank, answer or limit is read as hybrid, no rerank, an answer, 8 chunks.
const REST = { searchMode: 'hybrid', rerank: false, answer: true, limit: 8 };
const UNCHANGED: Options = { agentId: null, collection: null, threshold: 0.5, meaningThreshold: 0.38, ...REST };
const NOTHING = { agent: false, collection: false, threshold: false, meaningThreshold: false, searchMode: false, rerank: false, answer: false, limit: false, any: false };

test('a test search starts as search only, over every collection, on the saved search', async () => {
  const t = await load();
  assert.deepEqual(t.start(SAVED), UNCHANGED);
  assert.deepEqual(t.start({ threshold: 0.1, meaningThreshold: 0.9, searchMode: 'keyword', rerank: true, answer: false, limit: 3 }), {
    agentId: null,
    collection: null,
    threshold: 0.1,
    meaningThreshold: 0.9,
    searchMode: 'keyword',
    rerank: true,
    answer: false,
    limit: 3,
  });
});

test('a floor may only be raised for a run: below the saved value, above 1 and not a number are clamped', async () => {
  const t = await load();
  assert.equal(t.raised(0.2, 0.5), 0.5, 'below the saved value it is the saved value');
  assert.equal(t.raised(1.4, 0.5), 1, 'above 1 it is 1');
  assert.equal(t.raised(Number.NaN, 0.5), 0.5, 'not a number is the saved value');
  assert.equal(t.raised(0.75, 0.5), 0.75, 'a value between is kept');
});

test('settling lifts a floor typed below the saved one to the saved one and changes nothing else', async () => {
  const t = await load();
  assert.equal(typeof t.settled, 'function', 'the floors settle in one place, when typing is over');
  const typed: Options = { ...UNCHANGED, agentId: 'agent-1', collection: 'Limits', threshold: 0.2, meaningThreshold: 0.6 };
  assert.deepEqual(t.settled(typed, SAVED), { ...typed, threshold: 0.5 }, 'the lower floor settles, the higher is kept');
  assert.deepEqual(typed, { ...UNCHANGED, agentId: 'agent-1', collection: 'Limits', threshold: 0.2, meaningThreshold: 0.6 }, 'what was typed is not written over');
  // On the way to 0.7 over a saved 0.5 the box holds 0: only settling lifts it, and the request sends no floor for it.
  const onTheWay: Options = { ...UNCHANGED, threshold: 0 };
  assert.deepEqual(t.body('q', onTheWay, SAVED), { question: 'q' });
  assert.deepEqual(t.settled(onTheWay, SAVED), UNCHANGED);
  assert.deepEqual(t.settled({ ...UNCHANGED, threshold: 0.7 }, SAVED), { ...UNCHANGED, threshold: 0.7 });
  assert.deepEqual(t.settled({ ...UNCHANGED, meaningThreshold: 0.1 }, SAVED), UNCHANGED);
});

test('changed marks exactly what differs from the saved search, and a lowered floor is not a change', async () => {
  const t = await load();
  assert.deepEqual(t.changed(UNCHANGED, SAVED), NOTHING);
  assert.deepEqual(t.changed({ ...UNCHANGED, agentId: 'agent-1' }, SAVED), { ...NOTHING, agent: true, any: true });
  assert.deepEqual(t.changed({ ...UNCHANGED, collection: 'Limits' }, SAVED), {
    ...NOTHING,
    collection: true,
    any: true,
  });
  assert.deepEqual(t.changed({ ...UNCHANGED, threshold: 0.8 }, SAVED), { ...NOTHING, threshold: true, any: true });
  assert.deepEqual(t.changed({ ...UNCHANGED, meaningThreshold: 0.6 }, SAVED), {
    ...NOTHING,
    meaningThreshold: true,
    any: true,
  });
  assert.deepEqual(t.changed({ ...UNCHANGED, threshold: 0.2, meaningThreshold: 0.1 }, SAVED), NOTHING);
});

test('the request carries only what was changed: the trimmed question, never an agent, never a lowered floor', async () => {
  const t = await load();
  assert.deepEqual(t.body('  what is the limit?  ', UNCHANGED, SAVED), { question: 'what is the limit?' });
  assert.deepEqual(t.body('q', { ...UNCHANGED, agentId: 'agent-1' }, SAVED), { question: 'q' });
  assert.deepEqual(t.body('q', { ...UNCHANGED, threshold: 0.2, meaningThreshold: 0.1 }, SAVED), { question: 'q' });
  assert.deepEqual(t.body('q', { ...UNCHANGED, collection: 'Limits' }, SAVED), { question: 'q', collection: 'Limits' });
  assert.deepEqual(t.body('q', { ...UNCHANGED, threshold: 0.8 }, SAVED), { question: 'q', threshold: 0.8 });
  assert.deepEqual(t.body('q', { ...UNCHANGED, meaningThreshold: 0.6 }, SAVED), { question: 'q', meaningThreshold: 0.6 });
  const all = t.body('q', { ...UNCHANGED, agentId: 'agent-1', collection: 'Limits', threshold: 0.8, meaningThreshold: 0.6 }, SAVED);
  assert.deepEqual(all, { question: 'q', collection: 'Limits', threshold: 0.8, meaningThreshold: 0.6 });
  // deepEqual reads an undefined value as a missing key in loose mode only; the key list holds it either way.
  assert.deepEqual(Object.keys(t.body('q', UNCHANGED, SAVED)), ['question']);
});

test('the line under a run counts the chunks, the seconds to one decimal, and says in words what ran', async () => {
  const t = await load();
  const both = { ran: ['keyword', 'meaning'], rerank: false, answer: true };
  assert.equal(t.ranWith(UNCHANGED, SAVED, both), 'keywords and meaning, rerank off, written answer on');
  assert.equal(
    t.ranWith(UNCHANGED, SAVED, { ran: ['keyword'], rerank: true, answer: false }),
    'keywords only, rerank on, written answer off',
  );
  assert.equal(
    t.ranWith(UNCHANGED, SAVED, { ran: ['meaning'], rerank: false, answer: false }),
    'meaning only, rerank off, written answer off',
  );
  const narrowed = t.ranWith({ ...UNCHANGED, collection: 'Limits', threshold: 0.8 }, SAVED, both);
  assert.equal(
    narrowed,
    'keywords and meaning, rerank off, written answer on, floors 80% keywords and 38% meaning, narrowed to collection Limits',
  );
  assert.equal(t.summary(4, 1900, narrowed), `4 chunks · 1.9 seconds · ran with ${narrowed}.`);
  assert.equal(t.summary(1, 1234, 'x'), '1 chunk · 1.2 seconds · ran with x.');
  assert.equal(t.summary(0, 400, 'x'), 'No chunks · 0.4 seconds · ran with x.');
});

test('a run says its floors or its collection exactly when the request carries them', async () => {
  const t = await load();
  const search = { ran: ['keyword', 'meaning'], rerank: false, answer: false };
  for (const agentId of [null, 'agent-1']) {
    for (const collection of [null, 'X']) {
      for (const threshold of [0.2, 0.5, 0.8, 1]) {
        for (const meaningThreshold of [0.1, 0.38, 0.6, 1]) {
          const options: Options = { ...UNCHANGED, agentId, collection, threshold, meaningThreshold };
          const where = JSON.stringify(options);
          const body = t.body('q', options, SAVED);
          const parts = t.ranWith(options, SAVED, search).split(', ');
          const floors = parts.filter((part) => part.startsWith('floors '));
          const carried = 'threshold' in body || 'meaningThreshold' in body;
          assert.equal(floors.length, carried ? 1 : 0, `floors: ${where}`);
          if (carried) {
            const keyword = Math.round((body.threshold ?? SAVED.threshold) * 100);
            const meaning = Math.round((body.meaningThreshold ?? SAVED.meaningThreshold) * 100);
            assert.equal(floors[0], `floors ${keyword}% keywords and ${meaning}% meaning`, `both floors: ${where}`);
          }
          assert.equal(parts.includes('narrowed to collection X'), 'collection' in body, `collection: ${where}`);
          assert.equal(parts.some((part) => part.startsWith('narrowed')), 'collection' in body, `narrowed: ${where}`);
        }
      }
    }
  }
});

test('meaning search counts as down only when it was skipped and keywords still ran', async () => {
  const t = await load();
  assert.equal(t.meaningDown({ ran: ['keyword'], skipped: [{ lane: 'meaning' }] }), true);
  assert.equal(t.meaningDown({ ran: ['keyword', 'meaning'], skipped: [] }), false, 'both ran');
  assert.equal(t.meaningDown({ ran: ['keyword'], skipped: [] }), false, 'a keywords-only base skips nothing');
  assert.equal(t.meaningDown({ ran: ['meaning'], skipped: [{ lane: 'keyword' }] }), false, 'the keyword lane was skipped');
  assert.equal(t.meaningDown({ ran: [], skipped: [{ lane: 'meaning' }] }), false, 'nothing ran');
});

test('the changed line counts raised floors and narrowing, never an agent or a lowered floor, and reset clears it', async () => {
  const t = await load();
  assert.equal(t.changedLine(UNCHANGED, SAVED), null);
  assert.equal(t.changedLine({ ...UNCHANGED, agentId: 'agent-1' }, SAVED), null, 'an agent alone');
  assert.equal(t.changedLine({ ...UNCHANGED, threshold: 0.2, meaningThreshold: 0.1 }, SAVED), null, 'lowered floors');
  assert.equal(
    t.changedLine({ ...UNCHANGED, threshold: 0.8 }, SAVED),
    '1 option changed for this test. Nothing is saved.',
  );
  assert.equal(
    t.changedLine({ ...UNCHANGED, threshold: 0.2, meaningThreshold: 0.6 }, SAVED),
    '1 option changed for this test. Nothing is saved.',
    'one raised, one lowered',
  );
  assert.equal(
    t.changedLine({ ...UNCHANGED, collection: 'Limits', threshold: 0.8, meaningThreshold: 0.6 }, SAVED),
    '2 options changed and narrowed for this test. Nothing is saved.',
  );
  assert.equal(t.changedLine({ ...UNCHANGED, collection: 'Limits' }, SAVED), 'Narrowed for this test. Nothing is saved.');
  const all: Options = { ...UNCHANGED, agentId: 'agent-1', collection: 'Limits', threshold: 0.8, meaningThreshold: 0.6 };
  assert.deepEqual(t.reset(all, SAVED), { ...UNCHANGED, agentId: 'agent-1' });
  assert.equal(t.changedLine(t.reset(all, SAVED), SAVED), null);
});

test('the closed options name what is changed inside: floors, the collection, and an agent only by its name', async () => {
  const t = await load();
  const nothing = 'Floors, narrowing, and an agent’s answer';
  assert.equal(t.moreHint(UNCHANGED, SAVED), nothing);
  assert.equal(t.moreHint({ ...UNCHANGED, threshold: 0.2, meaningThreshold: 0.1 }, SAVED), nothing, 'lowered floors');
  assert.equal(t.moreHint({ ...UNCHANGED, agentId: 'agent-1' }, SAVED), nothing, 'an agent with no name to show');
  assert.equal(t.moreHint(UNCHANGED, SAVED, 'Lending desk'), nothing, 'a name with no agent chosen');
  assert.equal(t.moreHint({ ...UNCHANGED, agentId: 'agent-1' }, SAVED, 'Lending desk'), 'answer from Lending desk');
  assert.equal(t.moreHint({ ...UNCHANGED, meaningThreshold: 0.6 }, SAVED), '1 floor changed');
  assert.equal(
    t.moreHint({ ...UNCHANGED, agentId: 'agent-1', collection: 'Limits', threshold: 0.8, meaningThreshold: 0.6 }, SAVED, 'Lending desk'),
    '2 floors changed · narrowed to collection Limits · answer from Lending desk',
  );
});

test('the save confirmation lists exactly the floors the save writes, saved to new, and says narrowing is not saved', async () => {
  const t = await load();
  const all: Options = { ...UNCHANGED, agentId: 'agent-1', collection: 'Limits', threshold: 0.8, meaningThreshold: 0.6 };
  assert.deepEqual(t.saveDetails(all, SAVED), [
    { label: 'Keyword floor', value: '50% → 80%' },
    { label: 'Meaning floor', value: '38% → 60%' },
  ]);
  assert.equal(t.notSaved(all), 'Narrowing used in this test (collection Limits) is not saved.');
  assert.equal(t.notSaved(UNCHANGED), null);
  const key: Record<string, string> = { 'Keyword floor': 'threshold', 'Meaning floor': 'meaningThreshold' };
  for (const threshold of [0.2, 0.5, 0.8, 1]) {
    for (const meaningThreshold of [0.1, 0.38, 0.6, 1]) {
      const options: Options = { ...all, threshold, meaningThreshold };
      const written = Object.keys(t.settingsPatch(options, SAVED)?.retrieval ?? {});
      const listed = t.saveDetails(options, SAVED).map((row) => key[row.label]);
      assert.deepEqual(listed, written, JSON.stringify(options));
    }
  }
});

test('saving a test search as the settings keeps only the raised floors, never the collection or the agent', async () => {
  const t = await load();
  const options: Options = { ...UNCHANGED, agentId: 'agent-1', collection: 'Limits', threshold: 0.5, meaningThreshold: 0.6 };
  const patch = t.settingsPatch(options, SAVED);
  assert.deepEqual(patch, { retrieval: { meaningThreshold: 0.6 } });
  assert.deepEqual(Object.keys(patch!.retrieval), ['meaningThreshold']);
  assert.deepEqual(t.settingsPatch({ ...options, threshold: 0.8 }, SAVED), {
    retrieval: { threshold: 0.8, meaningThreshold: 0.6 },
  });
  assert.equal(t.settingsPatch({ ...options, meaningThreshold: 0.38 }, SAVED), null, 'nothing raised');
  assert.equal(t.settingsPatch({ ...options, threshold: 0.2, meaningThreshold: 0.1 }, SAVED), null, 'only lowered');
});

test('a run on a base with nothing indexed says so instead of no results, and a failed run is an error first', async () => {
  const t = await load();
  assert.equal(t.outcome({ passages: 3 }, 12), 'results');
  assert.equal(t.outcome({ passages: 0 }, 12), 'no_results');
  assert.equal(t.outcome({ passages: 0 }, 0), 'nothing_indexed');
  assert.equal(t.outcome({ passages: 3 }, 0), 'nothing_indexed', 'whatever came back');
  assert.equal(t.outcome({ failed: true, passages: 3 }, 12), 'error');
  assert.equal(t.outcome({ failed: true, passages: 0 }, 0), 'error', 'an error wins over nothing indexed');
});
