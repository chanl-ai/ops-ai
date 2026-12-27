'use client';

import * as React from 'react';

import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { dateTime } from '@/lib/format';
import type { KnowledgeChange } from '@/lib/types/knowledge-changes';

import { FaqCheck, statusWord } from './change-chips';
import { editable as canEdit } from './change-decisions';

type Act = 'save' | 'approve' | 'reject';

/**
 * An FAQ draft opened for review: its question and answer editable, the passage it quotes read only. Approve saves an
 * edit first, so what is approved is what was read here. A draft already decided shows read only.
 */
export function FaqDraftEditor({ change: c, busy, onAct, reasonError }: { change: KnowledgeChange; busy: Act | null; onAct: (act: Act, pair: { question: string; answer: string }, reason?: string) => void; reasonError?: string }) {
  const [question, setQuestion] = React.useState(c.faq?.question ?? '');
  const [answer, setAnswer] = React.useState(c.faq?.answer ?? '');
  React.useEffect(() => {
    setQuestion(c.faq?.question ?? '');
    setAnswer(c.faq?.answer ?? '');
  }, [c.id, c.faq?.question, c.faq?.answer]);
  const [reason, setReason] = React.useState('');
  React.useEffect(() => {
    setReason('');
  }, [c.id]);
  const editable = canEdit(c);
  const edited = question.trim() !== (c.faq?.question ?? '') || answer.trim() !== (c.faq?.answer ?? '');
  const missing = !question.trim() ? 'Write the question.' : !answer.trim() ? 'Write the answer.' : undefined;
  const pair = { question: question.trim(), answer: answer.trim() };

  return (
    <div className="flex flex-col gap-5" data-testid="faq-draft-editor">
      <FormField id="faq-question" label="Question" error={!question.trim() ? missing : undefined}>
        <Input id="faq-question" value={question} onChange={(e) => setQuestion(e.target.value)} disabled={!editable} maxLength={300} />
      </FormField>
      <FormField id="faq-answer" label="Answer" hint="Only what the chunk says. The citation points at the chunk." error={question.trim() && !answer.trim() ? missing : undefined}>
        <Textarea id="faq-answer" value={answer} onChange={(e) => setAnswer(e.target.value)} disabled={!editable} rows={4} />
      </FormField>
      <div className="flex flex-col gap-1.5">
        <p className="text-sm font-medium">Source chunk</p>
        <blockquote className="rounded-md border bg-muted/30 p-3 text-sm">“{c.before}”</blockquote>
        <p className="text-xs text-muted-foreground">
          {c.faq?.sectionPath.length ? c.faq.sectionPath.join(' › ') : `${c.documentTitle} › ${c.section}`} · {c.sourceName} · {c.toVersion}
        </p>
      </div>
      <div className="flex flex-col gap-1.5">
        <p className="text-sm font-medium">Check</p>
        <FaqCheck change={c} />
      </div>
      {editable && (
        <FormField id="faq-reason" label="Reason (optional)" hint="Shown with the decision." error={reasonError}>
          <Textarea id="faq-reason" value={reason} onChange={(e) => setReason(e.target.value)} rows={2} maxLength={500} data-testid="faq-reason" />
        </FormField>
      )}
      {editable ? (
        <div className="flex flex-wrap justify-end gap-2 border-t pt-4">
          <LoadingButton variant="outline" className="text-destructive-text" isLoading={busy === 'reject'} disabled={!!busy} onClick={() => onAct('reject', pair, reason.trim() || undefined)} data-testid="faq-reject">
            Reject
          </LoadingButton>
          <LoadingButton variant="outline" isLoading={busy === 'save'} disabled={!!busy || !edited || !!missing} onClick={() => onAct('save', pair)} data-testid="faq-save">
            Save edit
          </LoadingButton>
          <LoadingButton isLoading={busy === 'approve'} disabled={!!busy || !!missing} onClick={() => onAct('approve', pair, reason.trim() || undefined)} data-testid="faq-approve">
            {edited ? 'Save and approve' : 'Approve'}
          </LoadingButton>
        </div>
      ) : (
        <div className="flex flex-col gap-1">
          <p className="text-sm text-muted-foreground" data-testid="faq-decided">
            {/* `canDecide` is false for a decided draft too, so the status says which of the two it is. */}
            {c.status === 'pending' || c.status === 'source_changed'
              ? `Only the knowledge owner of ${c.sourceName} decides this draft.`
              : `${statusWord(c.status)}${c.decidedBy ? ` by ${c.decidedBy}` : ''}${c.decidedAt ? ` · ${dateTime(c.decidedAt)}` : ''}`}
          </p>
          {c.decisionReason && <p className="text-sm" data-testid="faq-decision-reason">Reason: “{c.decisionReason}”</p>}
        </div>
      )}
    </div>
  );
}

/** Whether approving `pair` must save it first: the person changed the question or the answer. */
export const needsSave = (c: KnowledgeChange, pair: { question: string; answer: string }) => pair.question !== (c.faq?.question ?? '') || pair.answer !== (c.faq?.answer ?? '');
