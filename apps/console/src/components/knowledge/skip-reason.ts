import { refusalWhy } from '../../lib/embedding-refusal.ts';
import { refusalClause } from '../../lib/model-refusals.ts';

/** A code with no wording yet, as words: nothing the service said is hidden, and no raw code is shown. */
const plain = (code: string) => code.replaceAll('_', ' ').trim();

/** Why a search lane did not run (kb-service's search.py), as the end of a sentence that names the lane. */
const LANE_WORDS: Record<string, string> = {
  no_full_text: 'this installation’s database has no keyword search',
  words_not_ready: 'some documents are still being prepared for keyword search',
  no_candidates: 'no chunk in the chosen filters has been read for meaning',
  no_embedding_model: 'no model for reading meaning is set up',
  no_vector_store: 'this installation keeps no stored meanings',
  no_vectors: 'no chunk of this base has been read for meaning yet',
};

/** Why a model step around the search, or the base's written answer, did not run, in words. */
export function stepReason(reason: string): string {
  if (reason === 'no_query_model') return 'this installation has no models-service for kb-service';
  if (reason === 'timeout') return 'the model took longer than the search may wait';
  if (reason === 'unreadable_answer') return 'the model’s answer could not be read';
  if (reason.startsWith('model_unavailable')) {
    const code = reason.split(':').slice(1).join(':').trim();
    return refusalClause(code) ?? `the model did not answer (${code || 'unavailable'})`;
  }
  return plain(reason);
}

/** Why a search lane or a model step was skipped, in words, for every reason kb-service sends. */
export function skipReason(reason: string): string {
  if (LANE_WORDS[reason]) return LANE_WORDS[reason];
  if (reason.startsWith('embedding_unavailable')) return plain(refusalWhy(reason.split(':').slice(1).join(':').trim() || 'unavailable'));
  return stepReason(reason);
}
