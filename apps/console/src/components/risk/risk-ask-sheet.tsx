'use client';

import * as React from 'react';
import Link from 'next/link';
import { Loader2, MessageCircleQuestion, Send } from 'lucide-react';

import { documentHref } from '@/components/knowledge/document-sheet';
import { LoadingButton } from '@/components/shared/loading-button';
import { Section } from '@/components/shared/surface';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import type { RiskAnswer } from '@/hooks/risk-queries';
import { ApiError } from '@/lib/api/contract';

/** The longest question the Ask routes take. */
export const QUESTION_MAX = 500;

interface Turn {
  id: string;
  question: string;
  answer?: RiskAnswer;
  error?: string;
}

/**
 * Ask questions of a project's documents and the team corpus, or of the corpus alone from the Risk home. Each answer
 * comes from platform-service's Ask route, which reads both bases as the person; citations say which base they came
 * from. Nothing is saved, and the questions go when the sheet closes.
 */
export function RiskAskSheet({
  open,
  onOpenChange,
  title,
  description,
  ask,
  testId,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  title: string;
  description: string;
  ask: { mutateAsync: (question: string) => Promise<RiskAnswer>; isPending: boolean };
  testId: string;
}) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full gap-0 sm:max-w-2xl" data-testid={testId}>
        <SheetHeader className="border-b">
          <SheetTitle className="flex items-center gap-2">
            <MessageCircleQuestion className="size-4" aria-hidden /> {title}
          </SheetTitle>
          <SheetDescription>{description}</SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 overflow-y-auto p-4">{open && <AskPanel ask={ask} />}</div>
      </SheetContent>
    </Sheet>
  );
}

/** A refused or failed ask, in the server's words when it gives a reason, else in plain words. */
function askFailure(e: unknown): string {
  if (e instanceof ApiError && e.status < 500 && e.message) return e.message;
  return 'The answer could not be fetched. Try again in a moment.';
}

function AskPanel({ ask }: { ask: { mutateAsync: (question: string) => Promise<RiskAnswer>; isPending: boolean } }) {
  const [input, setInput] = React.useState('');
  const [turns, setTurns] = React.useState<Turn[]>([]);
  const endRef = React.useRef<HTMLDivElement>(null);
  const tooLong = input.trim().length > QUESTION_MAX;
  React.useEffect(() => {
    if (turns.length > 1) endRef.current?.scrollIntoView({ block: 'end' });
  }, [turns]);

  async function send(text: string) {
    const question = text.trim();
    if (!question || question.length > QUESTION_MAX || ask.isPending) return;
    const id = `q_${Date.now()}`;
    setTurns((ts) => [...ts, { id, question }]);
    setInput('');
    try {
      const answer = await ask.mutateAsync(question);
      setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, answer } : t)));
    } catch (e) {
      setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, error: askFailure(e) } : t)));
      // The question goes back in the box so it can be sent again without retyping.
      setInput((cur) => cur || question);
    }
  }

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="risk-ask">
      <form
        className="flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void send(input);
        }}
      >
        <label htmlFor="risk-ask-question" className="text-xs text-muted-foreground">
          Question
        </label>
        <Input
          id="risk-ask-question"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="e.g. which policy covers vendor model changes?"
          aria-invalid={tooLong}
          aria-describedby={tooLong ? 'risk-ask-too-long' : undefined}
          data-testid="risk-ask-question"
        />
        {tooLong && (
          <p id="risk-ask-too-long" className="text-xs text-destructive-text">
            A question can be up to {QUESTION_MAX} characters.
          </p>
        )}
        <LoadingButton type="submit" className="self-start" disabled={!input.trim() || tooLong} isLoading={ask.isPending} loadingText="Asking…" data-testid="risk-ask-send">
          <Send className="size-4" aria-hidden /> Ask
        </LoadingButton>
      </form>

      {turns.map((t) => (
        <div key={t.id} className="flex flex-col gap-3" data-testid="risk-ask-turn">
          <p className="text-sm font-medium">{t.question}</p>
          {t.error ? (
            <Alert variant="destructive" data-testid="risk-ask-failed">
              <AlertDescription>{t.error}</AlertDescription>
            </Alert>
          ) : !t.answer ? (
            <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden /> Reading the documents…
            </p>
          ) : (
            <AnswerView answer={t.answer} />
          )}
        </div>
      ))}
      <div ref={endRef} />
    </div>
  );
}

function AnswerView({ answer: a }: { answer: RiskAnswer }) {
  // A written answer lists only the passages it cites; when no answer was written, every matched passage is the result.
  const written = a.shape === 'answer_with_citations';
  const cited = new Set([...a.answer.matchAll(/\[(\d{1,2})\]/g)].map((m) => Number(m[1])));
  const shown = written ? a.citations.filter((c) => cited.has(c.n)) : a.citations;
  const noun = written ? 'cited passage' : 'matching passage';
  return (
    <Section title="Answer" description={a.noAnswer ? 'Nothing in the documents answers this' : shown.length ? `${shown.length} ${noun}${shown.length === 1 ? '' : 's'}` : undefined}>
      <div className="flex flex-col gap-3" data-testid={a.noAnswer ? 'risk-ask-no-answer' : 'risk-ask-answer'}>
        {a.notice && (
          <Alert data-testid="risk-ask-notice">
            <AlertDescription>{a.notice}</AlertDescription>
          </Alert>
        )}
        <p className="text-sm leading-relaxed whitespace-pre-wrap">{a.answer}</p>
        {shown.length > 0 && (
          <ol className="flex flex-col gap-1.5 text-xs" data-testid="risk-ask-citations">
            {shown.map((c) => (
              <li key={c.n} className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <Link href={documentHref(c.documentId, c.page ?? undefined)} className="underline underline-offset-4" data-testid="risk-ask-citation">
                  <span className="font-mono">[{c.n}]</span> {c.title} › {c.section}
                  {c.page ? ` · page ${c.page}` : ''}
                </Link>
                <Badge variant="outline" className="font-normal">
                  {c.label}
                </Badge>
                {!written && <span className="basis-full text-muted-foreground">“{c.snippet}”</span>}
              </li>
            ))}
          </ol>
        )}
      </div>
    </Section>
  );
}
