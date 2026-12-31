import type { Review, ReviewDecision } from '@/lib/types/domain';

import { callRows } from './call-rows.ts';

/**
 * Why a picked review is left out of a bulk approval, or null when it goes: high risk, two approvers, or a call
 * whose values are read on the review itself.
 */
export function bulkEligibility(r: Review, decision: ReviewDecision): string | null {
  if (decision !== 'approved') return null;
  if (r.risk === 'critical' || r.risk === 'high') return `${r.risk[0].toUpperCase()}${r.risk.slice(1)} risk needs an individual decision`;
  if (r.policy.fourEyes) return 'Needs two approvers';
  // A call without inputs has an empty list of values; a publish request names an action too, but has no list.
  const sendsCall = (r.actionFields && r.actionTool) || callRows(r).length || r.options?.some((o) => o.fields?.length);
  return sendsCall ? 'Sends a call: approve it on its own' : null;
}

/** The picked reviews as the dialog lists them, and the ids it sends. */
export function splitPicked(reviews: Review[], decision: ReviewDecision) {
  const rows = reviews.map((r) => ({ r, excluded: bulkEligibility(r, decision) }));
  return { rows, eligible: rows.filter((x) => !x.excluded).map((x) => x.r.id) };
}
