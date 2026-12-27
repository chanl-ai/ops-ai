import type { PlaygroundAnswer, RetrievalPreset } from '@/lib/types/knowledge';

/**
 * What a base gives back, named once. The Settings tab's "Gives back" select, the retrieval shapes and the "Passages
 * only" starting point below all read these labels, so one thing has one name on every screen.
 */
export const GIVES_BACK = {
  answer_with_citations: { label: 'An answer with citations', hint: 'An answer that cites the chunks it uses.' },
  chunks: { label: 'Chunks only', hint: 'No answer is withheld; the agent or workflow answers from the chunks.' },
} as const;

/** A base's sync rules, named once for the base's Settings and the page of a source the rules apply to. */
export const SYNC_RULES = {
  changes: { label: 'Changes from syncs', values: { apply: 'Apply at once', review: 'Wait in Changes for review' } },
  removedAtSource: { label: 'Removed at its source', values: { remove: 'Remove it from search', keep: 'Keep and flag it' } },
  notifyOnFailure: { label: 'Raise an event when syncs keep failing' },
  staleAfterDays: { label: 'Review period' },
} as const;

/** Who set a sync rule in force on a source: the bases by name, one the reader may not see, or nobody. */
export function setBy({ bases, setInAnotherBase }: { bases: { name: string }[]; setInAnotherBase: boolean }): string {
  if (setInAnotherBase) return 'Set in another base';
  return bases.length ? `Set by ${bases.map((b) => b.name).join(', ')}` : 'The default';
}

/** The Table rows switch of a source's and a base's Passages settings, named once for both screens. */
export const TABLE_ROWS = {
  label: 'Table rows',
  hint: 'Each table row is its own chunk, so a fee, price or other table value is cited with its whole row.',
} as const;

/**
 * What each starting point fills, as kb-service's PRESETS and DEFAULT_SETTINGS (services/kb-service/src/ops_kb/service.py)
 * hold them; that file is the one source, and these lines say it back. Each is named by what the person gets, with
 * the numbers kept apart in `numbers` for a Details control. The base does not remember its preset.
 */
export const KB_PRESETS: { value: RetrievalPreset; label: string; use: string; gets: string[]; numbers: string[] }[] = [
  {
    value: 'balanced',
    label: 'Answers with sources',
    use: 'Policy, product and procedure content. A good default.',
    gets: ['Finds chunks by meaning and by exact words', 'Answers with citations, and holds back an answer it cannot cite', 'Splits new sources at headings'],
    numbers: ['Weight 0.6 toward meaning', '8 chunks; floors 0.50 keyword, 0.38 meaning', 'New sources split at headings, 400 tokens'],
  },
  {
    value: 'precise',
    label: 'Fewer, safer answers',
    use: 'Fees, limits and regulated wording: fewer answers, fewer wrong ones.',
    gets: ['Finds chunks by meaning and by exact words, with a higher bar', 'Answers with citations, and holds back an answer it cannot cite', 'Splits new sources at headings'],
    numbers: ['Weight 0.6 toward meaning', '5 chunks; floors 0.65 keyword, 0.45 meaning', 'New sources split at headings, 400 tokens'],
  },
  {
    value: 'raw',
    label: GIVES_BACK.chunks.label,
    use: 'An agent or workflow answers from the chunks itself.',
    gets: ['Finds chunks by meaning and by exact words, with a lower bar', 'Gives back the chunks, with no written answer', 'Splits new sources at headings'],
    numbers: ['Weight 0.6 toward meaning', '10 chunks; floors 0.40 keyword, 0.30 meaning', 'New sources split at headings, 400 tokens'],
  },
];

/** The Test panel's headings and counts, in the words a person reading the result would use. */
export const TRACE_WORDS = {
  passagesHeading: 'Chunks found',
  searchesLabel: 'Searches',
  detailsLabel: 'Details',
} as const;

const COST_STEPS = { rewrite: 'rewriting it', rerank: 're-ordering chunks', answer: 'writing the answer' } as const;

/**
 * What the question cost in model use, by step, without naming tokens as "embedding" ones. A step that asked no model
 * is left out. `partial` says which calls came back with no count, so the numbers are not read as the whole cost.
 */
export function questionCost(cost: PlaygroundAnswer['cost'] | null | undefined): { said: string; partial: string | null } {
  const parts = [`reading the question ${(cost?.embeddingTokens ?? 0).toLocaleString('en-US')}`];
  const silent: string[] = [];
  for (const step of ['rewrite', 'rerank', 'answer'] as const) {
    const spent = cost?.[step];
    if (!spent) continue;
    parts.push(`${COST_STEPS[step]} ${(spent.inputTokens + spent.outputTokens).toLocaleString('en-US')}`);
    if (spent.unreported) silent.push(`${COST_STEPS[step]} (${spent.unreported} of ${spent.calls} calls)`);
  }
  return { said: `Tokens used: ${parts.join(', ')}`, partial: silent.length ? `Some use was not counted: ${silent.join(', ')}` : null };
}

/** The pages a passage covers: "page 3", or "pages 3 to 4" when its text runs on. */
export const pagesOf = (page: number, pageEnd?: number | null): string => (pageEnd ? `pages ${page} to ${pageEnd}` : `page ${page}`);

/** The base's saved search numbers, for behind a Details control. */
export function searchNumbers(s: { searchMode: string; hybridWeight: number; threshold: number; chunkLimit: number }): string {
  const weight = s.searchMode === 'hybrid' ? `Weight ${s.hybridWeight} toward meaning · ` : '';
  return `${weight}threshold ${s.threshold} · limit ${s.chunkLimit}`;
}
