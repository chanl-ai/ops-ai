import type { Review, ReviewDecision } from '@/lib/types/domain';

/**
 * A 409 after which nothing is left to decide on the screen: someone recorded the decision first (`already_decided`,
 * `approval_changed`), the decision is already being sent (`run_active`), the run no longer waits, or the request behind the task was revoked (`request_revoked`). null for any other refusal, which leaves the task open.
 */
export function closedTaskToast(e: unknown): { title: string; description: string } | null {
  const err = e as { status?: number; code?: string; message?: string } | null;
  if (err?.status !== 409) return null;
  if (err.code === 'already_decided') return { title: 'Someone decided this task first', description: 'Their decision stands; the next task is open.' };
  if (err.code === 'approval_changed') return { title: 'This approval was already decided.', description: 'Read the task again for what waits now.' };
  if (err.code === 'run_not_waiting') return { title: 'This run no longer waits.', description: 'Nothing is left to answer here.' };
  if (err.code === 'run_active') return { title: err.message ?? 'This decision is already being sent.', description: 'Read the task again for what holds now.' };
  if (err.code === 'request_revoked') return { title: 'This request was revoked', description: 'Nothing was decided and no access was granted; the next task is open.' };
  return null;
}

/** What a person reads once their answer is recorded and the task still waits: the same words the task says it in. */
export const waitsForSameAnswer = (reviewers?: string) =>
  `Your answer is recorded. Another person${reviewers ? ` in ${reviewers}` : ''} has to give the same answer before it goes ahead.`;

/**
 * What the toast says once a review is decided, for the kinds whose payload names what was decided: a tool module
 * publish, and anything else by its own title. Only a paused step (a workflow or chat thread) "resumes"; a publish
 * request has no run to resume, so it never says so.
 */
export function decisionToast(review: Review, decision: ReviewDecision): { title: string; description: string } {
  if (review.toolModule) {
    const name = `${review.workflowName} v${review.toolModule.version}`;
    if (decision === 'approved') return { title: `Published ${name}`, description: 'Agents granted its operations call this version now.' };
    return { title: `${decision === 'rejected' ? 'Rejected' : 'Returned'} ${name}`, description: 'The requester has your reason.' };
  }
  const verb = decision === 'approved' ? 'Approved' : decision === 'rejected' ? 'Rejected' : 'Returned';
  if (review.origin) {
    return {
      title: `${verb} · ${review.id}`,
      description: decision === 'approved' ? 'The run has resumed with your decision.' : 'The agent has the reason.',
    };
  }
  return { title: `${verb} · ${review.title}`, description: decision === 'approved' ? 'Recorded with your name and the time.' : 'The requester has your reason.' };
}
