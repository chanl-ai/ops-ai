'use client';

import { useQueryClient } from '@tanstack/react-query';
import * as React from 'react';
import { toast } from 'sonner';

import { StepUpCancelled, useStepUpGate } from '@/components/auth/reauth-dialog';
import { closedTaskToast, decisionToast, waitsForSameAnswer } from '@/components/reviews/decision-toast';
import { hasCorrections, type ReadConfirmed, type ReadEdits } from '@/components/reviews/document-read';
import { useDecideReview } from '@/hooks/queries';
import { answerOf, approveWaits, type SentAnswer, type Typed } from '@/lib/approvals';
import { correctedRecords } from '@/lib/read-state';
import type { PublishBlocker } from '@/lib/types/references';
import type { ConditionInput } from '@/lib/types/model-validation';
import type { Review, ReviewDecision, ReviewOption } from '@/lib/types/domain';

/**
 * Deciding the open review, shared by the queue's quick view and the task's own page: the step-up a call may be
 * set to ask for, a corrected read sent as the whole records list, an option's own call, and the toast each kind of review
 * says. `onDone` runs once the decision is recorded and the review is closed (not when it waits on a second approver).
 */
/** An approval the publish gate stops (a failed eval): 422 `cannot_publish` with the problems, the refusal a publish request gives; the review stays open. */
const publishBlockedOf = (e: unknown): PublishBlocker[] | null => {
  const err = e as { status?: number; code?: string; details?: { problems?: PublishBlocker[] } } | null;
  return err?.status === 422 && err.code === 'cannot_publish' ? (err.details?.problems ?? []) : null;
};

export function useReviewDecider({
  active,
  edits,
  confirmed,
  onDone,
  action,
}: {
  active: Review | null;
  edits: ReadEdits;
  confirmed?: ReadConfirmed;
  onDone: () => void;
  /** A link on the recorded decision's toast (Human Tasks links the case). */
  action?: (r: Review) => { label: string; onClick: () => void } | undefined;
}) {
  const decide = useDecideReview();
  const queries = useQueryClient();
  const [pendingDecision, setPendingDecision] = React.useState<ReviewDecision | null>(null);
  const [pendingOption, setPendingOption] = React.useState<string | null>(null);
  const [publishBlocked, setPublishBlocked] = React.useState<{ reviewId: string; problems: PublishBlocker[] } | null>(null);

  const [sent, setSent] = React.useState<SentAnswer | null>(null);

  // A corrected read goes with an approval as the whole records list; the case opens on what was approved.
  const corrections = (r: Review) => (r.read?.editable && hasCorrections(r.read, edits) ? { edited: correctedRecords(r.read, edits) } : undefined);
  /** Whether approving `r` with what is `typed` waits for another person; the reader may still send other values. */
  const waits = (r: Review, me: string[], typed?: Typed, takesInputs = false) =>
    approveWaits(r, me, { takesValues: takesInputs || !!r.read?.editable, sent, now: answerOf(r, typed, corrections(r)) });

  // A task with nothing left to decide leaves the screen: the list is read again, since a refused write refreshes none.
  const closeTask = (said: { title: string; description: string }) => {
    toast(said.title, { description: said.description });
    void queries.invalidateQueries({ queryKey: ['reviews'] });
    onDone();
  };

  // Approving a call set to ask for a step-up needs one the API checks; the gate asks once per 5 minutes and retries with the token.
  const stepUp = useStepUpGate();
  const onDecide = (decision: ReviewDecision, reason: string, conditions?: ConditionInput[], actingAsId?: string, addTestCase?: boolean) => {
    if (!active) return;
    setPendingDecision(decision);
    setPublishBlocked(null);
    const target = active;
    const inputs = decision === 'approved' ? corrections(target) : undefined;
    const answer = answerOf(target, undefined, corrections(target));
    const decided = (updated: Review) => {
    if (updated.status === 'in_review' && decision === 'approved') {
      setSent({ reviewId: target.id, answer });
      toast(`${updated.id} waits for another person`, { description: waitsForSameAnswer(updated.policy.reviewers) });
      return;
    }
    if (updated.kind === 'model_validation' && updated.modelValidation) {
      const mv = updated.modelValidation;
      toast.success(
        decision === 'approved' ? (mv.scope === 'tier_change' ? `${mv.entryName} is now ${mv.toTier} tier` : `Validated ${mv.entryName}${mv.conditions?.length ? ` with ${mv.conditions.length === 1 ? '1 condition' : `${mv.conditions.length} conditions`}` : ''}`) : decision === 'rejected' ? `Rejected ${updated.id}` : `Returned ${updated.id} to ${mv.requestedBy}`,
        { description: 'Recorded in the model inventory and the audit log.' },
      );
    } else if (updated.kind === 'skill_publish' && updated.skillPublish) {
      const sp = updated.skillPublish;
      toast.success(
        decision === 'approved' ? `Published ${sp.skillName} v${sp.toVersion}` : decision === 'rejected' ? `Rejected ${updated.id}` : `Returned ${updated.id} to ${sp.requestedBy}`,
        { description: decision === 'approved' ? 'Agents keep their pinned version until their owners move it.' : 'The requester has your reason.' },
      );
    } else if (updated.kind === 'template_submission' && updated.templateSubmission) {
      const ts = updated.templateSubmission;
      toast.success(
        decision === 'approved' ? `Published template ${ts.templateName}` : decision === 'rejected' ? `Rejected ${updated.id}` : `Returned ${updated.id} to ${ts.submittedBy}`,
        { description: decision === 'approved' ? 'Every team can now pick it under Agents → Templates.' : 'The submitter has your reason.' },
      );
    } else if (updated.kind === 'agent_publish' && updated.agentPublish) {
      const ap = updated.agentPublish;
      toast.success(
        decision === 'approved' ? `Published ${ap.agentName} v${ap.version}` : decision === 'rejected' ? `Rejected ${updated.id}` : `Returned ${updated.id} to ${ap.requestedBy}`,
        { description: decision === 'approved' ? 'Workflows can pin it now; each adopts it on its next publish.' : 'The requester has your reason.' },
      );
    } else if (updated.kind === 'publish_request' && updated.publish) {
      toast.success(
        decision === 'approved' ? `${updated.workflowName} v${updated.publish.toVersion} is live` : decision === 'rejected' ? `Rejected ${updated.id}` : `Returned ${updated.id} to ${updated.publish.requestedBy}`,
        { description: decision === 'approved' ? 'New runs use it. Deployments move when you update them.' : 'The requester has your reason.' },
      );
    } else {
      const t = decisionToast(updated, decision);
      toast.success(t.title, { description: t.description, action: action?.(updated) });
    }
    if (addTestCase && decision !== 'approved' && updated.testTarget) {
      toast(`Added a draft case to ${updated.testTarget.name}’s suite`, { description: 'It shows under Evals → Suites. The owner activates it before the gate runs it.' });
    }
    onDone();
    };
    stepUp
      .withStepUp(`Approving ${target.id}`, (stepUpToken) => decide.mutateAsync({ id: target.id, approvalId: target.approvalId, decision, reason, conditions, actingAsId, addTestCase, inputs, stepUpToken }), { upfront: decision === 'approved' && !!target.stepUp })
      .then(decided, (e) => {
        const blocked = publishBlockedOf(e);
        const closed = closedTaskToast(e);
        if (blocked) setPublishBlocked({ reviewId: target.id, problems: blocked });
        else if (closed) closeTask(closed);
        else if (!(e instanceof StepUpCancelled)) toast.error(`Couldn’t record the decision on ${target.id}`, { description: (e as Error).message });
      })
      .finally(() => setPendingDecision(null));
  };

  /** One of the step's options: the API mints the token for that option's call; an option whose policy asks for a step-up is confirmed first. */
  const onOption = (option: ReviewOption, input: { inputs: Record<string, unknown>; reason: string }) => {
    if (!active) return;
    const target = active;
    setPendingOption(option.name);
    // A typed task's approve sends a corrected read the way the decision form does, and the key fields the person
    // confirmed, which the server counts before it lets an approve through.
    const answer = answerOf(target, input, corrections(target));
    const approving = option.name === 'approve';
    const inputs = {
      ...input.inputs,
      ...(approving ? corrections(target) : {}),
      ...(approving && confirmed && Object.keys(confirmed).length ? { confirmed } : {}),
    };
    stepUp
      .withStepUp(`Deciding ${target.id}`, (stepUpToken) => decide.mutateAsync({ id: target.id, approvalId: target.approvalId, decision: option.name, inputs, reason: input.reason || undefined, stepUpToken }), { upfront: !!option.stepUp })
      .then(
        (updated) => {
          if (updated.status === 'in_review') {
            setSent(approving ? { reviewId: target.id, answer } : null);
            toast(`${updated.id} waits for another person`, { description: waitsForSameAnswer(updated.policy.reviewers) });
            return;
          }
          toast.success(`${option.label ?? `${option.name.charAt(0).toUpperCase()}${option.name.slice(1)}`} · ${updated.title}`, { description: 'The run has resumed with your decision; its outcome is on the case.', action: action?.(updated) });
          onDone();
        },
        (e) => {
          const closed = closedTaskToast(e);
          if (closed) closeTask(closed);
          else if (!(e instanceof StepUpCancelled)) toast.error(`Couldn’t record the decision on ${target.id}`, { description: (e as Error).message });
        },
      )
      .finally(() => setPendingOption(null));
  };

  // The gate's dialog renders once on the page that holds it; bulk decisions there reuse the same gate.
  return { onDecide, onOption, waits, pendingDecision, pendingOption, stepUp, publishBlocked };
}
