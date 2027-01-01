'use client';

import * as React from 'react';

import Link from 'next/link';

import { EvalSteps } from '@/components/agents/eval-problems';
import { isOwnerProblem, OwnerRefusal } from '@/components/agents/owner-problems';
import { isOpen } from '@/components/reviews/review-columns';
import { approveBlock, type ReadChecks, type ReadEdits } from '@/components/reviews/document-read';
import { ModelValidationDecisionForm } from '@/components/reviews/model-validation';
import { OptionDecisionForm } from '@/components/reviews/option-decision-form';
import { ReviewDecisionForm } from '@/components/reviews/review-detail';
import type { useReviewDecider } from '@/components/reviews/use-review-decider';
import type { TaskView } from '@/components/tasks/task-regions';
import { named } from '@/lib/call-rows';
import type { Review, ReviewOption } from '@/lib/types/domain';

type Decider = ReturnType<typeof useReviewDecider>;

export interface TaskDecisionParts {
  /** What the person chooses between, when the form has a choice of its own (options), else null. */
  choice: React.ReactNode;
  /** The decision itself: the buttons, or the line that says who decides or decided. */
  decide: React.ReactNode;
}

/**
 * How a Human Task is decided, in one place for every surface that decides one: who decided it once closed;
 * that another team decides it; a model validation's form; a typed task's actions or a step's options; else approve,
 * reject and return. `sheet` is the All tasks quick view, `panel` the queue's decision panel, which keeps Decide in its
 * fixed footer and the choice in its scrolling middle. The forms are imported nowhere else (check-standards).
 */
export function TaskDecision({
  review,
  view,
  checks,
  edits,
  decider,
  me,
  owners,
  platformTeam,
  layout,
  children,
}: {
  review: Review;
  view: TaskView | null;
  checks: ReadChecks;
  /** What the reviewer has typed into the read, which Approve counts against the required fields. */
  edits: ReadEdits;
  decider: Decider;
  me: string[];
  owners: string[];
  platformTeam: boolean;
  layout: 'sheet' | 'panel';
  children: (parts: TaskDecisionParts) => React.ReactNode;
}) {
  const { onDecide, onOption, pendingDecision, pendingOption, publishBlocked } = decider;
  const blockedHere = publishBlocked?.reviewId === review.id ? publishBlocked.problems : null;
  const panel = layout === 'panel';
  const ownerBlocks = blockedHere?.filter((p) => isOwnerProblem(p.kind)) ?? [];
  const otherBlocks = blockedHere?.filter((p) => !isOwnerProblem(p.kind)) ?? [];
  if (!isOpen(review))
    return (
      <>
        {children({
          choice: null,
          decide: (
            <p className="text-sm text-muted-foreground" data-testid="task-decided">
              {review.decidedBy ? `Decided by ${review.decidedBy}` : 'Decided'}
              {review.decisionReason ? `: ${review.decisionReason}` : ''}
            </p>
          ),
        })}
      </>
    );
  if (review.canDecide === false)
    return (
      <>
        {children({
          choice: null,
          decide: (
            <p className="text-sm text-muted-foreground" data-testid="review-decided-by">
              {review.finishedBy ?? 'Only a reviewer or admin of the team that reviews this can decide it. Ask one of them, or ask a team admin for the reviewer role.'}
            </p>
          ),
        })}
      </>
    );
  if (review.kind === 'model_validation')
    return <>{children({ choice: <ModelValidationDecisionForm review={review} currentUser={me} owners={owners} pending={pendingDecision} onDecide={onDecide} />, decide: null })}</>;
  const actions = view?.actions;
  // With calls under several choices, the reader's yes may be of another one than Approve's.
  const waits = (o: ReviewOption, typed: { inputs: Record<string, unknown>; reason: string }) =>
    o.name === 'approve' && !named(review) && decider.waits(review, me, typed, !!o.inputs?.length) ? 'waiting for a second approver' : undefined;
  if (actions?.length)
    return (
      // A typed task decides by its type's actions, each posting its port.
      <OptionDecisionForm
        reviewId={review.id}
        options={actions.map((a) => ({ name: a.port, label: a.label, consequence: a.consequence, inputs: a.inputs, reason: a.reason, tone: a.tone, stepUp: a.port === 'approve' ? review.stepUp : undefined }))}
        blocked={Object.fromEntries(
          actions.filter((a) => a.requires === 'key_fields_confirmed' || a.requires === 'required_fields_filled' || a.port === 'approve').map((a) => [a.port, approveBlock(view?.read, checks.confirmed, edits)]),
        )}
        waits={waits}
        suggested={actions.find((a) => a.name === view?.suggested)?.port}
        pending={pendingOption}
        onDecide={onOption}
        layout={panel ? 'panel' : 'sheet'}
        parts={panel ? children : undefined}
      />
    );
  if (review.options?.length)
    return panel ? (
      <OptionDecisionForm reviewId={review.id} options={review.options} waits={waits} pending={pendingOption} onDecide={onOption} layout="panel" parts={children} />
    ) : (
      <>{children({ choice: null, decide: <OptionDecisionForm reviewId={review.id} options={review.options} waits={waits} pending={pendingOption} onDecide={onOption} /> })}</>
    );
  return (
    <>
      {children({
        choice: null,
        decide: (
          <>
            {blockedHere && (
              <div className="mb-2 flex flex-col gap-2 rounded-md border border-destructive/40 bg-card p-3 text-sm" role="alert" data-testid={ownerBlocks.length && !otherBlocks.length ? 'decision-refused' : 'eval-blocked'}>
                <p className="font-medium">This version cannot be published yet. The request stays open.</p>
                {otherBlocks.map((p, i) => (
                  <div key={i} className="flex flex-col gap-1">
                    <p>{p.message}</p>
                    {p.details?.steps && <EvalSteps steps={p.details.steps} />}
                  </div>
                ))}
                <OwnerRefusal problems={ownerBlocks} agentId={review.agentPublish?.agentId} />
                {review.agentPublish && otherBlocks.length > 0 && (
                  <Link href={`/build/agents/${review.agentPublish.agentId}?tab=evals`} className="text-primary underline-offset-4 hover:underline" data-testid="eval-blocked-evals-link">
                    Open the agent’s Evals tab
                  </Link>
                )}
              </div>
            )}
          <ReviewDecisionForm
            review={review}
            currentUser={me}
            waits={decider.waits(review, me)}
            pending={pendingDecision}
            layout={panel ? 'footer' : 'sheet'}
            approveBlocked={approveBlock(review.read, checks.confirmed, edits)}
            consequence={panel ? view?.consequence || undefined : undefined}
            onDecide={(d, reason, addTestCase) => onDecide(d, reason, undefined, undefined, addTestCase)}
            platformTeam={platformTeam}
          />
          </>
        ),
      })}
    </>
  );
}
