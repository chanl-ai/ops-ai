'use client';

import { useState } from 'react';
import { Info, MessageCircleQuestion } from 'lucide-react';

import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { DialogShell } from '@/components/shared/dialog-shell';
import { LoadingButton } from '@/components/shared/loading-button';
import { LockedReason } from '@/components/shared/locked-reason';
import { SaveProblem } from '@/components/shared/save-problem';
import { useCanInTeam } from '@/hooks/me-queries';
import type { RiskAnswer, RiskCitation } from '@/hooks/risk-queries';

export const QUESTION_MAX = 500;
export const INSTRUCTION_MAX = 1000;

/** Where a citation points: title, section and page, as "Model risk policy · 4.3 Changes, p.12". */
export const citedAt = (c: RiskCitation) => `${c.title} · ${c.section}${c.page ? `, p.${c.page}` : ''}`;

/** Says an action ran on the sample source, which keeps nothing: the draft reads the same after a reload. */
export function NotSavedNotice({ testId = 'risk-not-saved' }: { testId?: string }) {
  return (
    <Alert data-testid={testId}>
      <Info className="size-4" />
      <AlertDescription>Not saved on sample data. The draft reads the same after a reload.</AlertDescription>
    </Alert>
  );
}

/** An answer with its cited passages; every [n] in the text is one of them. */
export function CitedAnswer({ answer, testId = 'risk-answer' }: { answer: RiskAnswer; testId?: string }) {
  return (
    <div className="space-y-3" data-testid={testId}>
      <p className="text-sm whitespace-pre-line">{answer.answer}</p>
      {answer.citations.length > 0 && (
        <ol className="space-y-2" data-testid={`${testId}-citations`}>
          {answer.citations.map((c) => (
            <li key={c.n} className="flex min-w-0 gap-2 text-sm">
              <Badge variant="outline" className="h-5 shrink-0 tabular-nums">
                {c.n}
              </Badge>
              <div className="min-w-0">
                <p className="font-medium break-words">{citedAt(c)}</p>
                <p className="text-muted-foreground break-words">{c.snippet}</p>
              </div>
            </li>
          ))}
        </ol>
      )}
      {answer.source === 'sample' && <p className="text-xs text-muted-foreground">Answered from the sample knowledge.</p>}
    </div>
  );
}

/**
 * A question box: asks with the caller's risk.run cell in the acting team (as the service checks it), shows the cited
 * answer below, and keeps nothing. Without the cell the button is locked and says who grants it.
 */
export function AskBox({
  label,
  placeholder,
  ask,
  testId,
  initial,
}: {
  label: string;
  placeholder: string;
  ask: { mutate: (q: string) => void; data?: RiskAnswer; error: unknown; isPending: boolean };
  testId: string;
  /** Text to start from, focused so the person can edit it before asking. */
  initial?: string;
}) {
  const can = useCanInTeam('risk', 'run');
  const [question, setQuestion] = useState(initial ?? '');
  const trimmed = question.trim();
  const tooLong = question.length > QUESTION_MAX;
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (trimmed && !tooLong) ask.mutate(trimmed);
  };
  return (
    <form className="space-y-3" onSubmit={submit} data-testid={testId}>
      <Label htmlFor={`${testId}-input`}>{label}</Label>
      <Textarea
        id={`${testId}-input`}
        value={question}
        onChange={(e) => setQuestion(e.target.value)}
        placeholder={placeholder}
        rows={2}
        autoFocus={Boolean(initial)}
        aria-invalid={tooLong || undefined}
        aria-describedby={`${testId}-count`}
        data-testid={`${testId}-input`}
      />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span id={`${testId}-count`} className={tooLong ? 'text-xs text-destructive' : 'text-xs text-muted-foreground'}>
          {question.length} of {QUESTION_MAX} characters
        </span>
        {can === false ? (
          <LockedReason area="risk" action="run" label="Ask" size="sm" />
        ) : (
          <LoadingButton type="submit" size="sm" isLoading={ask.isPending} loadingText="Asking…" disabled={!trimmed || tooLong || can !== true} data-testid={`${testId}-submit`}>
            <MessageCircleQuestion className="size-4" />
            Ask
          </LoadingButton>
        )}
      </div>
      <SaveProblem error={ask.error} />
      {ask.data && <CitedAnswer answer={ask.data} testId={`${testId}-answer`} />}
    </form>
  );
}

/** How to rewrite one drafted risk, 1 to 1000 characters; the rewritten risk shows in place, not saved on sample data. */
export function RewriteDialog({
  open,
  onOpenChange,
  riskTitle,
  pending,
  error,
  onRewrite,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  riskTitle: string;
  pending: boolean;
  error: unknown;
  onRewrite: (instruction: string) => void;
}) {
  const [instruction, setInstruction] = useState('');
  const trimmed = instruction.trim();
  const tooLong = instruction.length > INSTRUCTION_MAX;
  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      size="md"
      title="Rewrite this risk"
      description={riskTitle}
      footer={
        <div className="flex w-full justify-end gap-2">
          <Button variant="outline" onClick={() => onOpenChange(false)} data-testid="risk-rewrite-cancel">
            Cancel
          </Button>
          <LoadingButton isLoading={pending} loadingText="Rewriting…" disabled={!trimmed || tooLong} onClick={() => onRewrite(trimmed)} data-testid="risk-rewrite-submit">
            Rewrite
          </LoadingButton>
        </div>
      }
    >
      <div className="space-y-2">
        <Label htmlFor="risk-rewrite-instruction">How should it change?</Label>
        <Textarea
          id="risk-rewrite-instruction"
          value={instruction}
          onChange={(e) => setInstruction(e.target.value)}
          placeholder="Name the vendor and say how long the outage lasts"
          rows={4}
          aria-invalid={tooLong || undefined}
          data-testid="risk-rewrite-instruction"
        />
        <p className={tooLong ? 'text-xs text-destructive' : 'text-xs text-muted-foreground'}>
          {instruction.length} of {INSTRUCTION_MAX} characters
        </p>
        <SaveProblem error={error} />
      </div>
    </DialogShell>
  );
}
