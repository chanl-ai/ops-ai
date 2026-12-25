'use client';

import * as React from 'react';
import Link from 'next/link';
import { AlertTriangle, BookOpen, CheckCircle2, FlaskConical, Route, XCircle } from 'lucide-react';

import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Textarea } from '@/components/ui/textarea';
import { count, dateTime, plural } from '@/lib/format';
import type { KnowledgeChange } from '@/lib/types/knowledge-changes';

import { statusWord } from './change-chips';
import { decidable } from './change-decisions';
import { PassageDiff } from './diff';

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">{title}</h3>
      {children}
    </section>
  );
}

interface Decide {
  busy: 'save' | 'approve' | 'reject' | null;
  onDecide: (decision: 'approve' | 'reject', reason?: string) => void;
  reasonError?: string;
}

/** Approve or reject a changed document held for review, with the reason kept beside the decision. */
function HeldDecision({ busy, onDecide, reasonError }: Decide) {
  const [reason, setReason] = React.useState('');
  return (
    <div className="flex flex-col gap-4">
      <FormField id="change-reason" label="Reason (optional)" hint="Shown with the decision." error={reasonError}>
        <Textarea id="change-reason" value={reason} onChange={(e) => setReason(e.target.value)} rows={2} maxLength={500} data-testid="change-reason" />
      </FormField>
      <div className="flex flex-wrap justify-end gap-2 border-t pt-4">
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

/** What changed, why, what it disagrees with, which workflows depend on it, and the decision while one is open. */
export function ChangeDetailBody({ change: c, ...decide }: { change: KnowledgeChange } & Decide) {
  const docHref = c.kbs[0] ? `/data/knowledge/${c.kbs[0].id}?tab=documents&doc=${c.documentId}` : undefined;
  return (
    <div className="flex flex-col gap-6">
      <Section title="Why">
        <p className="text-sm">{c.rationale}</p>
        <p className="text-xs text-muted-foreground">
          Proposed by {c.proposedBy} · {dateTime(c.createdAt)}
        </p>
      </Section>

      <Section title="Change">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
          <BookOpen className="size-4 text-muted-foreground" />
          {docHref ? (
            <Link href={docHref} className="font-medium hover:underline">
              {c.documentTitle}
            </Link>
          ) : (
            <span className="font-medium">{c.documentTitle}</span>
          )}
          <span className="text-muted-foreground">· {c.section}</span>
          <Badge variant="outline" className="font-mono font-normal">
            {c.fromVersion} → {c.toVersion}
          </Badge>
        </div>
        <PassageDiff before={c.before} after={c.after} />
        <p className="text-xs text-muted-foreground">
          {c.sourceName} · in {c.kbs.map((k) => k.name).join(', ') || 'no knowledge base'}
        </p>
      </Section>

      {c.conflict && (
        <Section title="Conflict">
          {c.conflict.resolution ? (
            <Alert>
              <CheckCircle2 />
              <AlertTitle>Resolved</AlertTitle>
              <AlertDescription>
                {c.conflict.resolution === 'supersede_other'
                  ? `${c.conflict.documentTitle} is marked superseded once this change is approved.`
                  : `Both are kept; agents follow this change where they disagree with ${c.conflict.documentTitle}.`}
              </AlertDescription>
            </Alert>
          ) : (
            <Alert variant="destructive" data-testid="change-conflict">
              <AlertTriangle />
              <AlertTitle>Disagrees with {c.conflict.documentTitle}</AlertTitle>
              <AlertDescription>
                {c.conflict.sourceName}: “{c.conflict.passage}”
              </AlertDescription>
            </Alert>
          )}
        </Section>
      )}

      <Section title="Cited by">
        {c.citedBy.length ? (
          <ul className="divide-y rounded-md border">
            {c.citedBy.map((w) => (
              <li key={w.workflowId} className="flex items-center gap-3 px-3 py-2 text-sm">
                <Route className="size-4 shrink-0 text-muted-foreground" />
                <Link href={`/build/workflows/${w.workflowId}?tab=tests`} className="min-w-0 flex-1 truncate hover:underline">
                  {w.workflowName}
                </Link>
                <span className="text-xs whitespace-nowrap text-muted-foreground tabular-nums">
                  {count(w.citations30d)} citations · 30 days
                </span>
                <Badge variant="secondary" className="font-normal whitespace-nowrap tabular-nums">
                  <FlaskConical className="size-3" /> {plural(w.tests, 'test')}
                </Badge>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-sm text-muted-foreground">No workflow has cited this passage in the last 30 days.</p>
        )}
      </Section>

      {decidable(c) && <HeldDecision key={c.id} {...decide} />}
      {c.status === 'pending' && !c.canDecide && <p className="text-sm text-muted-foreground">Only the knowledge owner of {c.sourceName} decides this change.</p>}

      {c.status !== 'pending' && c.status !== 'source_changed' && (
        <Section title="Decision">
          <div className="flex items-start gap-2 text-sm">
            {c.status === 'approved' || c.status === 'applied' ? <CheckCircle2 className="mt-0.5 size-4 text-success-text" /> : <XCircle className="mt-0.5 size-4 text-destructive-text" />}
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
        </Section>
      )}
    </div>
  );
}
