/**
 * The options of one test search of a knowledge base: what the request carries, the words that say what a run used,
 * and what Save writes. One module makes all three from the same options, so the line under a run cannot name a
 * floor the search did not use and Save cannot write the narrowing.
 */

/** The floors a base has saved. */
export interface SavedFloors {
  threshold: number;
  meaningThreshold: number;
}

/** What a person chose for a test: no agent is Search only, no collection is every collection. */
export interface TestOptions {
  agentId: string | null;
  collection: string | null;
  threshold: number;
  meaningThreshold: number;
}

/** What the search itself reports of a run: the lanes that ran, and whether it re-ordered and wrote an answer. */
export interface RanSearch {
  ran: string[];
  rerank: boolean;
  answer: boolean;
}

export type TestOutcome = 'error' | 'nothing_indexed' | 'no_results' | 'results';

const HIGHEST = 1;
const KEYWORD_LANE = 'keyword';
const MEANING_LANE = 'meaning';
const percent = (share: number) => `${Math.round(share * 100)}%`;
const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
const onOff = (on: boolean) => (on ? 'on' : 'off');

/** A floor for one run may only be raised: the saved value is the lowest, 1 the highest. */
function raised(value: number, saved: number): number {
  if (Number.isNaN(value) || value < saved) return saved;
  return Math.min(value, HIGHEST);
}

function changed(options: TestOptions, saved: SavedFloors) {
  const agent = options.agentId !== null;
  const collection = options.collection !== null;
  const threshold = options.threshold > saved.threshold;
  const meaningThreshold = options.meaningThreshold > saved.meaningThreshold;
  return { agent, collection, threshold, meaningThreshold, any: agent || collection || threshold || meaningThreshold };
}

/** The raised floors alone, keyword first: what the request carries beyond the question, and what Save writes. */
function raisedFloors(options: TestOptions, saved: SavedFloors): { threshold?: number; meaningThreshold?: number } {
  const c = changed(options, saved);
  return {
    ...(c.threshold ? { threshold: raised(options.threshold, saved.threshold) } : {}),
    ...(c.meaningThreshold ? { meaningThreshold: raised(options.meaningThreshold, saved.meaningThreshold) } : {}),
  };
}

const floorsRaised = (options: TestOptions, saved: SavedFloors) => Object.keys(raisedFloors(options, saved)).length;
const narrowedTo = (options: TestOptions) => (options.collection === null ? null : `collection ${options.collection}`);

function lanesWords(ran: string[]): string {
  const keyword = ran.includes(KEYWORD_LANE);
  const meaning = ran.includes(MEANING_LANE);
  if (keyword && meaning) return 'keywords and meaning';
  if (keyword) return 'keywords only';
  return meaning ? 'meaning only' : 'no search';
}

export const testOptions = {
  /** A test starts as search only, over every collection, on the saved floors. */
  start: (saved: SavedFloors): TestOptions => ({ agentId: null, collection: null, threshold: saved.threshold, meaningThreshold: saved.meaningThreshold }),

  raised,
  changed,

  /** The options once typing is over: a floor below the saved one is the saved one. What is typed is left as typed until then. */
  settled: (options: TestOptions, saved: SavedFloors): TestOptions => ({
    ...options,
    threshold: raised(options.threshold, saved.threshold),
    meaningThreshold: raised(options.meaningThreshold, saved.meaningThreshold),
  }),

  /** Back to the saved search, keeping the agent: its answer is beside the search, not an option of it. */
  reset: (options: TestOptions, saved: SavedFloors): TestOptions => ({ ...testOptions.start(saved), agentId: options.agentId }),

  /** The query's body: the question and only what was changed. The agent has its own request. */
  body(question: string, options: TestOptions, saved: SavedFloors) {
    return { question: question.trim(), ...(options.collection === null ? {} : { collection: options.collection }), ...raisedFloors(options, saved) };
  },

  /** What a run used, in words: the floors when the request carried one, the collection when it carried that. */
  ranWith(options: TestOptions, saved: SavedFloors, search: RanSearch): string {
    const floors = raisedFloors(options, saved);
    const narrowed = narrowedTo(options);
    return [
      lanesWords(search.ran),
      `rerank ${onOff(search.rerank)}`,
      `written answer ${onOff(search.answer)}`,
      ...(Object.keys(floors).length ? [`floors ${percent(floors.threshold ?? saved.threshold)} keywords and ${percent(floors.meaningThreshold ?? saved.meaningThreshold)} meaning`] : []),
      ...(narrowed ? [`narrowed to ${narrowed}`] : []),
    ].join(', ');
  },

  /** The one line under a run. */
  summary: (passages: number, tookMs: number, ranWith: string): string =>
    `${passages ? count(passages, 'passage', 'passages') : 'No passages'} · ${(tookMs / 1000).toFixed(1)} seconds · ran with ${ranWith}.`,

  /** Meaning search was asked for and skipped while keywords still ran. */
  meaningDown: (lanes: { ran: string[]; skipped: { lane: string }[] }): boolean =>
    lanes.ran.includes(KEYWORD_LANE) && lanes.skipped.some((s) => s.lane === MEANING_LANE),

  /** The line that appears once the test differs from the saved search; an agent is not a difference of the search. */
  changedLine(options: TestOptions, saved: SavedFloors): string | null {
    const floors = floorsRaised(options, saved);
    const narrowed = options.collection !== null;
    if (!floors && !narrowed) return null;
    const what = [floors ? `${count(floors, 'option', 'options')} changed` : '', narrowed ? 'narrowed' : ''].filter(Boolean).join(' and ');
    return `${what.charAt(0).toUpperCase()}${what.slice(1)} for this test. Nothing is saved.`;
  },

  /** Beside the closed options: what is changed inside them. */
  moreHint(options: TestOptions, saved: SavedFloors, agentName?: string): string {
    const floors = floorsRaised(options, saved);
    const narrowed = narrowedTo(options);
    const parts = [
      floors ? `${count(floors, 'floor', 'floors')} changed` : '',
      narrowed ? `narrowed to ${narrowed}` : '',
      options.agentId !== null && agentName ? `answer from ${agentName}` : '',
    ].filter(Boolean);
    return parts.length ? parts.join(' · ') : 'Floors, narrowing, and an agent’s answer';
  },

  /** What Save writes to the base: the raised floors, never the collection or the agent. */
  settingsPatch(options: TestOptions, saved: SavedFloors): { retrieval: { threshold?: number; meaningThreshold?: number } } | null {
    const retrieval = raisedFloors(options, saved);
    return Object.keys(retrieval).length ? { retrieval } : null;
  },

  /** The rows of the save confirmation, one per floor Save writes, saved to new. */
  saveDetails(options: TestOptions, saved: SavedFloors): { label: string; value: string }[] {
    const floors = raisedFloors(options, saved);
    return [
      ...(floors.threshold === undefined ? [] : [{ label: 'Keyword floor', value: `${percent(saved.threshold)} → ${percent(floors.threshold)}` }]),
      ...(floors.meaningThreshold === undefined ? [] : [{ label: 'Meaning floor', value: `${percent(saved.meaningThreshold)} → ${percent(floors.meaningThreshold)}` }]),
    ];
  },

  /** The confirmation's line on what Save leaves out. */
  notSaved(options: TestOptions): string | null {
    const narrowed = narrowedTo(options);
    return narrowed ? `Narrowing used in this test (${narrowed}) is not saved.` : null;
  },

  /** What to show for a run: a failure first, then a base with nothing read, then whether anything was found. */
  outcome(run: { failed?: boolean; passages?: number }, indexedPassages: number): TestOutcome {
    if (run.failed) return 'error';
    if (indexedPassages === 0) return 'nothing_indexed';
    return run.passages ? 'results' : 'no_results';
  },
};
