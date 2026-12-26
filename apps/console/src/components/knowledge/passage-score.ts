/** What the score cell reads of a found passage: the reranker's score, each lane's own score, and the fused score. */
export interface ScoredPassage {
  reranked?: number | null;
  lanes?: Record<string, number>;
  score: number;
}

/** The score that decided a passage's place, as a person reads it: the value, what it is, and the lane scores. */
export interface PassageScore {
  value: string;
  label: string;
  detail: string;
}

export const RERANK_LABEL = 'Rerank score of 10';
export const RANK_LABEL = 'Rank';
export const LANE_LABEL: Record<string, string> = { keyword: 'Keyword', meaning: 'Meaning' };

/** One lane's own score, from 0 to 1, to two decimals; a dash when the lane did not find the passage. */
export const laneScore = (n: number | undefined) => (n === undefined ? '—' : n.toFixed(2));

/**
 * The score that set a passage's place in the results. When a model reranked, its score of 10; otherwise the passage's
 * rank, since the fused score behind it (about 0.016 for a first place) only orders passages and is no match out of 1.
 * The keyword and meaning scores are the detail either way.
 */
export function passageScore(passage: ScoredPassage, rank: number): PassageScore {
  const detail = Object.entries(passage.lanes ?? {})
    .map(([lane, n]) => `${LANE_LABEL[lane] ?? lane} ${laneScore(n)}`)
    .join(' · ');
  if (passage.reranked !== undefined && passage.reranked !== null) return { value: String(passage.reranked), label: RERANK_LABEL, detail };
  return { value: `#${rank}`, label: RANK_LABEL, detail };
}

/** How strong a match is, as a share: a rerank score is out of 10, otherwise the better of the two lane scores. */
export function relevance(passage: ScoredPassage): number | null {
  if (passage.reranked !== undefined && passage.reranked !== null) return Math.min(Math.max(passage.reranked / 10, 0), 1);
  const lanes = Object.values(passage.lanes ?? {});
  return lanes.length ? Math.min(Math.max(...lanes), 1) : null;
}

/** The colour a relevance share is read in: strong, middling or weak. */
export const relevanceTone = (share: number): 'strong' | 'middling' | 'weak' => (share >= 0.7 ? 'strong' : share >= 0.4 ? 'middling' : 'weak');
