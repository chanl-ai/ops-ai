import assert from 'node:assert/strict';
import { test } from 'node:test';

// The Test panel lets a person try a search with other options for one run before saving them. The request, the
// summary line and the saved settings are made from the same options by one module, so the three cannot disagree.

interface Saved {
  threshold: number;
  meaningThreshold: number;
}

interface Options {
  agentId: string | null;
  collection: string | null;
  threshold: number;
  meaningThreshold: number;
}

interface Body {
  question: string;
  collection?: string;
  threshold?: number;
  meaningThreshold?: number;
}

interface Api {
  start(saved: Saved): Options;
  raised(value: number, saved: number): number;
  changed(
    options: Options,
    saved: Saved,
  ): { agent: boolean; collection: boolean; threshold: boolean; meaningThreshold: boolean; any: boolean };
  body(question: string, options: Options, saved: Saved): Body;
  summary(options: Options, saved: Saved, agentName?: string): string;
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
const UNCHANGED: Options = { agentId: null, collection: null, threshold: 0.5, meaningThreshold: 0.38 };
const NOTHING = { agent: false, collection: false, threshold: false, meaningThreshold: false, any: false };

test('a test search starts as search only, over every collection, on the saved floors', async () => {
  const t = await load();
  assert.deepEqual(t.start(SAVED), UNCHANGED);
  assert.deepEqual(t.start({ threshold: 0.1, meaningThreshold: 0.9 }), {
    agentId: null,
    collection: null,
    threshold: 0.1,
    meaningThreshold: 0.9,
  });
});

test('a floor may only be raised for a run: below the saved value, above 1 and not a number are clamped', async () => {
  const t = await load();
  assert.equal(t.raised(0.2, 0.5), 0.5, 'below the saved value it is the saved value');
  assert.equal(t.raised(1.4, 0.5), 1, 'above 1 it is 1');
  assert.equal(t.raised(Number.NaN, 0.5), 0.5, 'not a number is the saved value');
  assert.equal(t.raised(0.75, 0.5), 0.75, 'a value between is kept');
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
  const all = t.body('q', { agentId: 'agent-1', collection: 'Limits', threshold: 0.8, meaningThreshold: 0.6 }, SAVED);
  assert.deepEqual(all, { question: 'q', collection: 'Limits', threshold: 0.8, meaningThreshold: 0.6 });
  // deepEqual reads an undefined value as a missing key in loose mode only; the key list holds it either way.
  assert.deepEqual(Object.keys(t.body('q', UNCHANGED, SAVED)), ['question']);
});

test('the summary line names what the run used, with both floors to two decimals', async () => {
  const t = await load();
  assert.equal(t.summary(t.start(SAVED), SAVED), 'Search only · All collections · Keyword floor 0.50 · Meaning floor 0.38');
  assert.equal(
    t.summary({ ...UNCHANGED, collection: 'Limits', threshold: 1 }, SAVED),
    'Search only · Collection Limits · Keyword floor 1.00 (saved 0.50) · Meaning floor 0.38',
  );
  assert.equal(
    t.summary({ ...UNCHANGED, agentId: 'agent-1' }, SAVED, 'Lending desk'),
    'Search and answer by Lending desk · All collections · Keyword floor 0.50 · Meaning floor 0.38',
  );
});

test('the summary says a floor or a collection was changed exactly when the request carries it', async () => {
  const t = await load();
  for (const agentId of [null, 'agent-1']) {
    for (const collection of [null, 'X']) {
      for (const threshold of [0.2, 0.5, 0.8, 1]) {
        for (const meaningThreshold of [0.1, 0.38, 0.6, 1]) {
          const options: Options = { agentId, collection, threshold, meaningThreshold };
          const where = JSON.stringify(options);
          const body = t.body('q', options, SAVED);
          const parts = t.summary(options, SAVED, 'Lending desk').split(' · ');
          const keyword = parts.find((part) => part.startsWith('Keyword floor')) ?? '';
          const meaning = parts.find((part) => part.startsWith('Meaning floor')) ?? '';
          assert.ok(keyword && meaning, `both floors are named: ${where}`);
          assert.equal(keyword.includes('(saved '), 'threshold' in body, `keyword floor: ${where}`);
          assert.equal(meaning.includes('(saved '), 'meaningThreshold' in body, `meaning floor: ${where}`);
          assert.equal(parts.includes('Collection X'), 'collection' in body, `collection: ${where}`);
          assert.equal(parts.includes('All collections'), !('collection' in body), `every collection: ${where}`);
        }
      }
    }
  }
});

test('saving a test search as the settings keeps only the raised floors, never the collection or the agent', async () => {
  const t = await load();
  const options: Options = { agentId: 'agent-1', collection: 'Limits', threshold: 0.5, meaningThreshold: 0.6 };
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
