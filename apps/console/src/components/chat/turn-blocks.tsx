'use client';

import * as React from 'react';
import Link from 'next/link';
import { Route } from 'lucide-react';

import { ChatToolCall } from '@/components/shared/chat-blocks';
import { Badge } from '@/components/ui/badge';
import { Separator } from '@/components/ui/separator';
import type { TurnBlocks, TurnHandoff, TurnHelper, TurnMode } from '@/lib/types/chat';
import type { KindNode } from '@/lib/types/widgets';

import { KindView } from './widgets/kind-view';

const MODE_LABEL: Record<TurnMode['mode'], string> = { direct: 'Direct', plan: 'Plan', helpers: 'Helpers', sandbox: 'Workspace' };

const PLAN_STATE = { pending: 'pending', doing: 'active', done: 'done', skipped: 'pending' } as const;

/** The plan frame drawn by the one plan component. A step a stopped turn never finished reads Stopped; one the agent dropped reads Skipped. */
function planNode(plan: NonNullable<TurnBlocks['plan']>, stopped: boolean): Extract<KindNode, { type: 'plan' }> {
  return {
    type: 'plan',
    title: `${plan.title === 'Plan' ? 'Plan' : plan.title} · ${plan.steps.length} ${plan.steps.length === 1 ? 'step' : 'steps'}`,
    steps: plan.steps.map((s) => ({
      label: s.text,
      detail: s.note,
      state: PLAN_STATE[s.status],
      word: s.status === 'skipped' ? 'Skipped' : stopped && (s.status === 'pending' || s.status === 'doing') ? 'Stopped' : undefined,
    })),
  };
}

/** Where a helper's own steps are: its trace for a reader who may open them, else why they are not shown. */
function helperSteps(h: TurnHelper): React.ReactNode {
  if (h.threadId && h.runId)
    return (
      <Link href={`/chat/${h.threadId}/runs/${h.runId}`} className="underline-offset-4 hover:text-foreground hover:underline" data-testid="helper-steps">
        See {h.agentName}&apos;s steps
      </Link>
    );
  if (h.stepsHidden) return <span data-testid="helper-steps-hidden">Its steps are hidden: opening {h.agentName} needs View on Agents in its team.</span>;
  return undefined;
}

/**
 * How the turn worked, above its reply: the mode and why (not for a direct answer), the plan, and each helper asked.
 * The turn's plan is the plan as it was made. Once the reply holds its plan part, which is kept as the steps go on,
 * that part is the plan on screen (`planShown`) and this one is not drawn beside it.
 */
export function TurnBlocksView({ turn, stopped, planShown = false }: { turn: TurnBlocks; stopped: boolean; planShown?: boolean }) {
  return (
    <>
      {turn.mode && turn.mode.mode !== 'direct' && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground" data-testid="turn-mode" data-mode={turn.mode.mode}>
          <Badge variant="outline" className="text-foreground">
            <Route aria-hidden /> {MODE_LABEL[turn.mode.mode]}
          </Badge>
          <span>{turn.mode.reason}</span>
        </div>
      )}
      {turn.plan && !planShown && <KindView node={planNode(turn.plan, stopped)} />}
      {turn.helpers?.map((h) => (
        <ChatToolCall
          key={h.callId}
          name={`Asked ${h.agentName}`}
          state={h.status === 'finished' ? 'success' : 'running'}
          input={h.question}
          output={h.summary}
          detail={helperSteps(h)}
        />
      ))}
    </>
  );
}

/** Where the conversation moved to another agent; the reply after it is that agent's. */
export function HandoffDivider({ handoff }: { handoff: TurnHandoff }) {
  return (
    <div className="flex items-center gap-3 text-xs text-muted-foreground" role="separator" aria-label={`Handed over to ${handoff.toName}`} data-testid="handoff-divider">
      <Separator className="flex-1" />
      <span className="shrink-0">Handed over to {handoff.toName} · it answers from here</span>
      <Separator className="flex-1" />
    </div>
  );
}

/** The reply cut at each hand-over: the text before, then the divider and the next agent's text under its name. */
export function splitAtHandoffs(content: string, handoffs: TurnHandoff[]): { text: string; from?: TurnHandoff }[] {
  const cuts = [...handoffs].sort((a, b) => a.at - b.at);
  const out: { text: string; from?: TurnHandoff }[] = [];
  let start = 0;
  let from: TurnHandoff | undefined;
  for (const h of cuts) {
    const at = Math.min(Math.max(h.at, start), content.length);
    out.push({ text: content.slice(start, at), from });
    start = at;
    from = h;
  }
  out.push({ text: content.slice(start), from });
  return out;
}
