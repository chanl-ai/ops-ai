'use client';

import * as React from 'react';
import Link from 'next/link';
import { AlertTriangle, CheckCircle2, FlaskConical, Route, XCircle } from 'lucide-react';

import { LoadingButton } from '@/components/shared/loading-button';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { count, dateTime, plural } from '@/lib/format';
import type { KnowledgeChange } from '@/lib/types/knowledge-changes';

import { statusWord } from './change-chips';
import { decidable } from './change-decisions';
import { DecisionReason } from './decision-reason';
import { PassageDiff } from './diff';

interface Decide {
  busy: 'save' | 'approve' | 'reject' | null;
  onDecide: (decision: 'approve' | 'reject', reason?: string) => void;
  reasonError?: string;
}

/** Approve or reject a changed document held for review. */
function HeldDecision({ busy, onDecide, reasonError }: Decide) {
  const [reason, setReason] = React.useState('');
  return (
    <div className="flex flex-wrap items-center gap-3">
      <DecisionReason id="change-reason" value={reason} onChange={setReason} error={reasonError} />
      <div className="ml-auto flex flex-wrap justify-end gap-2">
        <LoadingButton variant="outline" className="text-destructive-text" isLoading={busy === 'reject'} disabled={!!busy} onClick={() => onDecide('reject', reason.trim() || undefined)} data-testid="change-reject">
          Reject
        </LoadingButton>
        <LoadingButton isLoading={busy === 'approve'} disabled={!!busy} onClick={() => onDecide('approve', reason.trim() || undefined)} data-testid="change-approve">
          Approve
        </LoadingButton>
      </div>
    </div>
  );
}

function Conflict({ conflict }: { conflict: NonNullable<KnowledgeChange['conflict']> }) {
  if (conflict.resolution)
    return (
      <Alert>
        <CheckCircle2 />
        <AlertTitle>Conflict resolved</AlertTitle>
        <AlertDescription>
          {conflict.resolution === 'supersede_other'
            ? `${conflict.documentTitle} is marked superseded once this change is approved.`
            : `Both are kept; agents follow this change where they disagree with ${conflict.documentTitle}.`}
        </AlertDescription>
      </Alert>
    );
  return (
    <Alert variant="destructive" data-testid="change-conflict">
      <AlertTriangle />
      <AlertTitle>Disagrees with {conflict.documentTitle}</AlertTitle>
      <AlertDescription>
        {conflict.sourceName}: “{conflict.passage}”
      </AlertDescription>
    </Alert>
  );
}

/** The workflows whose runs cited the changed text, shown only when there are any. */
function CitedBy({ workflows }: { workflows: KnowledgeChange['citedBy'] }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-sm font-medium">Cited by</h3>
      <ul className="divide-y rounded-md border">
        {workflows.map((w) => (
          <li key={w.workflowId} className="flex items-center gap-3 px-3 py-2 text-sm">
            <Route className="size-4 shrink-0 text-muted-foreground" />
            <Link href={`/build/workflows/${w.workflowId}?tab=tests`} className="min-w-0 flex-1 truncate hover:underline">
              {w.workflowName}
            </Link>
            <span className="text-xs whitespace-nowrap text-muted-foreground tabular-nums">{count(w.citations30d)} citations · 30 days</span>
            <Badge variant="secondary" className="font-normal whitespace-nowrap tabular-nums">
              <FlaskConical className="size-3" /> {plural(w.tests, 'test')}
            </Badge>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Decided({ change: c }: { change: KnowledgeChange }) {
  const kept = c.status === 'approved' || c.status === 'applied';
  return (
    <div className="flex items-start gap-2 text-sm" data-testid="change-decided">
      {kept ? <CheckCircle2 className="mt-0.5 size-4 text-success-text" /> : <XCircle className="mt-0.5 size-4 text-destructive-text" />}
      <div>
        <div>
          {statusWord(c.status)}
          {c.decidedBy ? ` by ${c.decidedBy}` : ''} · {dateTime(c.decidedAt ?? c.createdAt)}
        </div>
        {c.decisionReason && <p className="text-muted-foreground">“{c.decisionReason}”</p>}
        {c.retest && (
          <p className="mt-1 text-xs text-muted-foreground">
            Re-ran {plural(c.retest.tests, 'test')} in {c.retest.workflows.join(', ')}.
          </p>
        )}
      </div>
    </div>
  );
}

/** What changed and the decision on it first; how the change came about sits in a closed fold. */
export function ChangeDetailBody({ change: c, ...decide }: { change: KnowledgeChange } & Decide) {
  const docHref = c.kbs[0] ? `/data/knowledge/${c.kbs[0].id}?tab=documents&doc=${c.documentId}` : undefined;
  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-2">
        <PassageDiff before={c.before} after={c.after} />
        {docHref && (
          <Link href={docHref} className="w-fit text-sm text-muted-foreground hover:underline" data-testid="change-document">
            Open document
          </Link>
        )}
      </div>

      {c.conflict && <Conflict conflict={c.conflict} />}
      {c.citedBy.length > 0 && <CitedBy workflows={c.citedBy} />}

      {decidable(c) && <HeldDecision key={c.id} {...decide} />}
      {c.status === 'pending' && !c.canDecide && <p className="text-sm text-muted-foreground">Only the knowledge owner of {c.sourceName} decides this change.</p>}
      {c.status !== 'pending' && c.status !== 'source_changed' && <Decided change={c} />}

      <details className="text-sm" data-testid="change-why">
        <summary className="w-fit cursor-pointer text-muted-foreground">Where it came from</summary>
        <div className="flex flex-col gap-1 pt-2">
          <p>{c.rationale}</p>
          <p className="text-xs text-muted-foreground">
            {c.proposedBy} · {dateTime(c.createdAt)}
          </p>
          <p className="text-xs text-muted-foreground">Used in {c.kbs.map((k) => k.name).join(', ') || 'no knowledge base'}</p>
        </div>
      </details>
    </div>
  );
}
