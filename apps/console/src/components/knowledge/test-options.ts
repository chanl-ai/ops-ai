/**
 * The options of one test search of a knowledge base: what the request carries, the words that say what a run used,
 * and what Save writes. One module makes all three from the same options, so the line under a run cannot name a
 * setting the search did not use and Save cannot write the narrowing.
 *
 * A person who may edit the base tries any setting for one run (`free`): the request carries the differences as a
 * `trial`. Anyone else may only raise a floor, which the search route takes from every caller.
 */

import type { FilterGroup } from '@/lib/types/knowledge-retrieval';

export type TestMode = 'hybrid' | 'keyword' | 'meaning';

/** The search a base has saved, and whether this person may try other settings than these. */
export interface SavedFloors {
  threshold: number;
  meaningThreshold: number;
  searchMode?: TestMode;
  rerank?: boolean;
  /** Whether the base writes an answer from the chunks. */
  answer?: boolean;
  limit?: number;
  free?: boolean;
}

/** One source or document a test is narrowed to, with the name its field shows. */
export interface Named {
  id: string;
  label: string;
}

/** What a test is narrowed to beside its collection; a field left out or null narrows nothing. */
export interface Narrowing {
  source?: Named | null;
  document?: Named | null;
  tag?: string | null;
  /** Metadata conditions; one still missing its value is not sent. */
  filters?: FilterGroup | null;
}

/** What a person chose for a test: no agent is Search only, no collection is every collection. */
export interface TestOptions extends Narrowing {
  agentId: string | null;
  collection: string | null;
  threshold: number;
  meaningThreshold: number;
  searchMode: TestMode;
  rerank: boolean;
  answer: boolean;
  limit: number;
}

/** What the search itself reports of a run: the lanes that ran, and whether it re-ordered and wrote an answer. */
export interface RanSearch {
  ran: string[];
  rerank: boolean;
  answer: boolean;
}

/** The settings a trial may carry, as the query route names them. */
export interface Trial {
  searchMode?: TestMode;
  rerank?: boolean;
  answer?: boolean;
  limit?: number;
  threshold?: number;
  meaningThreshold?: number;
}

export type TestOutcome = 'error' | 'nothing_indexed' | 'no_results' | 'results';

export const MODE_WORDS: Record<TestMode, string> = { hybrid: 'Both', meaning: 'Meaning', keyword: 'Keyword' };
export const MAX_CHUNKS = 20;

const HIGHEST = 1;
const DEFAULT_LIMIT = 8;
const KEYWORD_LANE = 'keyword';
const MEANING_LANE = 'meaning';
const percent = (share: number) => `${Math.round(share * 100)}%`;
const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;
const onOff = (on: boolean) => (on ? 'on' : 'off');

const savedMode = (saved: SavedFloors): TestMode => saved.searchMode ?? 'hybrid';
const savedRerank = (saved: SavedFloors) => saved.rerank ?? false;
const savedAnswer = (saved: SavedFloors) => saved.answer ?? true;
const savedLimit = (saved: SavedFloors) => saved.limit ?? DEFAULT_LIMIT;

/** A floor for one run: anywhere from 0 to 1 for a person who may try settings, otherwise only raised from the saved one. */
function raised(value: number, saved: number, free = false): number {
  if (Number.isNaN(value)) return saved;
  if (free) return Math.min(Math.max(value, 0), HIGHEST);
  return value < saved ? saved : Math.min(value, HIGHEST);
}

function changed(options: TestOptions, saved: SavedFloors) {
  const differs = (value: number, held: number) => (saved.free ? value !== held : value > held);
  const agent = options.agentId !== null;
  const collection = options.collection !== null;
  const threshold = differs(options.threshold, saved.threshold);
  const meaningThreshold = differs(options.meaningThreshold, saved.meaningThreshold);
  const searchMode = !!saved.free && options.searchMode !== savedMode(saved);
  const rerank = !!saved.free && options.rerank !== savedRerank(saved);
  const answer = !!saved.free && options.answer !== savedAnswer(saved);
  const limit = !!saved.free && options.limit !== savedLimit(saved);
  const search = threshold || meaningThreshold || searchMode || rerank || limit;
  return { agent, collection, threshold, meaningThreshold, searchMode, rerank, answer, limit, any: agent || collection || search || answer };
}

/** The changed floors alone, keyword first: what the request carries beyond the question, and what Save writes. */
function raisedFloors(options: TestOptions, saved: SavedFloors): { threshold?: number; meaningThreshold?: number } {
  const c = changed(options, saved);
  return {
    ...(c.threshold ? { threshold: raised(options.threshold, saved.threshold, saved.free) } : {}),
    ...(c.meaningThreshold ? { meaningThreshold: raised(options.meaningThreshold, saved.meaningThreshold, saved.free) } : {}),
  };
}

/** Every setting this test differs in from the saved search, as the query route's trial. */
function trial(options: TestOptions, saved: SavedFloors): Trial {
  const c = changed(options, saved);
  return {
    ...(c.searchMode ? { searchMode: options.searchMode } : {}),
    ...(c.rerank ? { rerank: options.rerank } : {}),
    ...(c.answer ? { answer: options.answer } : {}),
    ...(c.limit ? { limit: options.limit } : {}),
    ...raisedFloors(options, saved),
  };
}

const settingsChanged = (options: TestOptions, saved: SavedFloors) => Object.keys(trial(options, saved)).length;
/** The conditions a run carries: those with a value, or that only ask whether the field is set. */
const heldConditions = (options: TestOptions) => (options.filters?.conditions ?? []).filter((c) => c.op === 'exists' || c.value.trim());
/** What the test is narrowed to, in words; null when it searches the whole base. */
function narrowedTo(options: TestOptions): string | null {
  const parts = [
    options.collection === null ? '' : `collection ${options.collection}`,
    options.source ? `source ${options.source.label}` : '',
    options.document ? `document ${options.document.label}` : '',
    options.tag ? `tag ${options.tag}` : '',
    heldConditions(options).length ? count(heldConditions(options).length, 'metadata condition', 'metadata conditions') : '',
  ].filter(Boolean);
  return parts.length ? parts.join(' and ') : null;
}

function lanesWords(ran: string[]): string {
  const keyword = ran.includes(KEYWORD_LANE);
  const meaning = ran.includes(MEANING_LANE);
  if (keyword && meaning) return 'keywords and meaning';
  if (keyword) return 'keywords only';
  return meaning ? 'meaning only' : 'no search';
}

export const testOptions = {
  /** A test starts as search only, over every collection, on the saved search. */
  start: (saved: SavedFloors): TestOptions => ({
    agentId: null,
    collection: null,
    threshold: saved.threshold,
    meaningThreshold: saved.meaningThreshold,
    searchMode: savedMode(saved),
    rerank: savedRerank(saved),
    answer: savedAnswer(saved),
    limit: savedLimit(saved),
  }),

  raised,
  changed,
  trial,

  /** The options once typing is over: a floor outside what this person may send is the nearest one inside it. */
  settled: (options: TestOptions, saved: SavedFloors): TestOptions => ({
    ...options,
    threshold: raised(options.threshold, saved.threshold, saved.free),
    meaningThreshold: raised(options.meaningThreshold, saved.meaningThreshold, saved.free),
    limit: Number.isNaN(options.limit) ? savedLimit(saved) : Math.min(Math.max(Math.round(options.limit), 1), MAX_CHUNKS),
  }),

  /** Back to the saved search, keeping the agent: its answer is beside the search, not an option of it. */
  reset: (options: TestOptions, saved: SavedFloors): TestOptions => ({ ...testOptions.start(saved), agentId: options.agentId }),

  /** The query's body: the question and only what was changed. The agent has its own request. */
  body(question: string, options: TestOptions, saved: SavedFloors) {
    const narrowed = {
      ...(options.collection === null ? {} : { collection: options.collection }),
      ...(options.source ? { sourceIds: [options.source.id] } : {}),
      ...(options.document ? { itemIds: [options.document.id] } : {}),
      ...(options.tag ? { tags: [options.tag] } : {}),
      ...(heldConditions(options).length ? { filters: { match: options.filters?.match ?? 'all', conditions: heldConditions(options) } } : {}),
    };
    if (!saved.free) return { question: question.trim(), ...narrowed, ...raisedFloors(options, saved) };
    const tried = trial(options, saved);
    return { question: question.trim(), ...narrowed, ...(Object.keys(tried).length ? { trial: tried } : {}) };
  },

  /** What a run used, in words: the floors when the request carried one, what it was narrowed to when it carried that. */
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
  summary: (chunks: number, tookMs: number, ranWith: string): string =>
    `${chunks ? count(chunks, 'chunk', 'chunks') : 'No chunks'} · ${(tookMs / 1000).toFixed(1)} seconds · ran with ${ranWith}.`,

  /** Meaning search was asked for and skipped while keywords still ran. */
  meaningDown: (lanes: { ran: string[]; skipped: { lane: string }[] }): boolean =>
    lanes.ran.includes(KEYWORD_LANE) && lanes.skipped.some((s) => s.lane === MEANING_LANE),

  /** The line that appears once the test differs from the saved search; an agent is not a difference of the search. */
  changedLine(options: TestOptions, saved: SavedFloors): string | null {
    const settings = settingsChanged(options, saved);
    const narrowed = narrowedTo(options) !== null;
    if (!settings && !narrowed) return null;
    const what = [settings ? `${count(settings, 'option', 'options')} changed` : '', narrowed ? 'narrowed' : ''].filter(Boolean).join(' and ');
    return `${what.charAt(0).toUpperCase()}${what.slice(1)} for this test. Nothing is saved.`;
  },

  /** Beside the closed options: what is changed inside them. */
  moreHint(options: TestOptions, saved: SavedFloors, agentName?: string): string {
    const floors = Object.keys(raisedFloors(options, saved)).length;
    const narrowed = narrowedTo(options);
    const parts = [
      floors ? `${count(floors, 'floor', 'floors')} changed` : '',
      narrowed ? `narrowed to ${narrowed}` : '',
      options.agentId !== null && agentName ? `answer from ${agentName}` : '',
    ].filter(Boolean);
    return parts.length ? parts.join(' · ') : saved.free ? 'Search mode, floors, narrowing, and an agent’s answer' : 'Floors, narrowing, and an agent’s answer';
  },

  /** What Save writes to the base: the search settings that were changed, never the narrowing, the agent or the answer. */
  settingsPatch(options: TestOptions, saved: SavedFloors): { retrieval: { threshold?: number; meaningThreshold?: number; searchMode?: TestMode; rerank?: boolean; chunkLimit?: number } } | null {
    const c = changed(options, saved);
    const retrieval = {
      ...(c.searchMode ? { searchMode: options.searchMode } : {}),
      ...(c.rerank ? { rerank: options.rerank } : {}),
      ...(c.limit ? { chunkLimit: options.limit } : {}),
      ...raisedFloors(options, saved),
    };
    return Object.keys(retrieval).length ? { retrieval } : null;
  },

  /** The rows of the save confirmation, one per setting Save writes, saved to new. */
  saveDetails(options: TestOptions, saved: SavedFloors): { label: string; value: string }[] {
    const c = changed(options, saved);
    const floors = raisedFloors(options, saved);
    return [
      ...(c.searchMode ? [{ label: 'Search mode', value: `${MODE_WORDS[savedMode(saved)]} → ${MODE_WORDS[options.searchMode]}` }] : []),
      ...(c.rerank ? [{ label: 'Re-rank', value: `${onOff(savedRerank(saved))} → ${onOff(options.rerank)}` }] : []),
      ...(c.limit ? [{ label: 'Chunks returned', value: `${savedLimit(saved)} → ${options.limit}` }] : []),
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
