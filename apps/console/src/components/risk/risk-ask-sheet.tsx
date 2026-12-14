'use client';

import * as React from 'react';
import Link from 'next/link';
import { MessageCircleQuestion, Send } from 'lucide-react';

import { follow, isLive, keepOpen, useKeptTurns, useReopenOnBack } from '@/components/knowledge/ask-memory';
import { documentHref } from '@/components/knowledge/document-sheet';
import { stepReason } from '@/components/knowledge/search-trace';
import { Working } from '@/components/knowledge/test-sheet';
import { LoadingButton } from '@/components/shared/loading-button';
import { Section } from '@/components/shared/surface';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { Textarea } from '@/components/ui/textarea';
import type { RiskAnswer } from '@/hooks/risk-queries';
import { ApiError } from '@/lib/api/contract';

/** The longest question the Ask routes take. */
export const QUESTION_MAX = 500;
/** The history-entry key a risk page reads to reopen its Ask when the person comes Back from a cited document. */
const REOPEN_ASK = 'riskAskOpen';

/** Reopens a page's Ask sheet when the person comes Back from a document it cited. */
export function useReopenAsk(open: () => void, dep?: unknown): void {
  useReopenOnBack(REOPEN_ASK, open, dep);
}

interface Turn {
  id: string;
  question: string;
  answer?: RiskAnswer;
  error?: string;
}

type Ask = { mutateAsync: (question: string) => Promise<RiskAnswer>; isPending: boolean };

/** Why nothing can be asked here yet, and where the person goes instead. The question box is off while it shows. */
export interface AskClosed {
  message: string;
  action: { label: string; href: string };
  testId: string;
}

/** The Policy library's Ask before the team has one: nothing to read yet, so the box points at where it is set up. */
export const LIBRARY_NONE: AskClosed = {
  message: 'Add your policies first. Ask reads the team’s Policy library, and there is none yet.',
  action: { label: 'Set up the Policy library', href: '/settings/team/risk' },
  testId: 'risk-ask-no-library',
};

/** The Policy library's Ask when its base answers 404 to this person. */
export const LIBRARY_UNREADABLE: AskClosed = {
  message: 'The Policy library could not be read: it was deleted in Knowledge, or your role cannot see it.',
  action: { label: 'Open AI Risk settings', href: '/settings/team/risk' },
  testId: 'risk-ask-library-unreadable',
};

/** The refusals of the Policy library's Ask that no retry can fix. */
export const LIBRARY_CLOSES: Record<string, AskClosed> = { corpus_not_set: LIBRARY_NONE, corpus_missing: LIBRARY_UNREADABLE };

/**
 * Ask questions of a project's documents and the Policy library, or of the library alone. Each answer comes from
 * platform-service's Ask route, which reads the bases as the person; citations say which base they came from. Nothing is
 * saved on the server; the turns live in the ask store (`ask-memory`) under `memoryKey`, which the Knowledge Test sheet
 * also uses, so an answer that arrives after the sheet closed or the person followed a citation is on its turn when the
 * sheet opens again.
 *
 * This is a sheet of its own rather than the Test sheet with parts hidden: the Test sheet asks one base through
 * kb-service's query route and an agent's test turn, with a collection picker and the search trace, while this asks
 * the risk answer route over two bases and labels each citation with its base. What the two must share (kept turns,
 * an answer landing after close, Try again, settling a reload) is in the one store both use.
 */
export function RiskAskSheet({
  open,
  onOpenChange,
  title,
  description,
  ask,
  memoryKey,
  testId,
  closed,
  closes,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  title: string;
  description: string;
  ask: Ask;
  memoryKey: string;
  testId: string;
  /** Known before asking (the page already read that the documents are gone): the box opens turned off. */
  closed?: AskClosed;
  /** A refusal code that turns the box off once the server answers it. */
  closes?: Record<string, AskClosed>;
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
        <div className="min-h-0 flex-1 overflow-y-auto p-4">{open && <AskPanel ask={ask} memoryKey={`risk-ask-turns:${memoryKey}`} closed={closed} closes={closes} />}</div>
      </SheetContent>
    </Sheet>
  );
}

/** A refused or failed ask, in the server's words when it gives a reason, else in plain words. */
function askFailure(e: unknown): string {
  if (e instanceof ApiError && e.status < 500 && e.message) return e.message;
  return 'The answer could not be fetched. Try again in a moment.';
}

function AskPanel({ ask, memoryKey, closed, closes }: { ask: Ask; memoryKey: string; closed?: AskClosed; closes?: Record<string, AskClosed> }) {
  const [input, setInput] = React.useState('');
  const [refused, setRefused] = React.useState<AskClosed>();
  const shut = closed ?? refused;
  const [turns, setTurns, key] = useKeptTurns<Turn>(memoryKey);
  const endRef = React.useRef<HTMLDivElement>(null);
  const tooLong = input.trim().length > QUESTION_MAX;
  React.useEffect(() => {
    if (turns.length > 1) endRef.current?.scrollIntoView({ block: 'end' });
  }, [turns]);
  // Writes go to the store, not this panel's state, so they land after the sheet has closed.
  const patch = (id: string, p: Partial<Turn>) => setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, ...p } : t)));

  async function send(text: string, retry?: string) {
    const question = text.trim();
    if (!question || question.length > QUESTION_MAX || ask.isPending || shut) return;
    // Try again answers on the failed turn itself, so the person does not hunt for the question in the box.
    const id = retry ?? `q_${Date.now()}`;
    if (retry) patch(id, { error: undefined, answer: undefined });
    else {
      setTurns((ts) => [...ts, { id, question }]);
      setInput('');
    }
    try {
      patch(id, { answer: await follow(key, id, ask.mutateAsync(question)) });
    } catch (e) {
      const stop = e instanceof ApiError && e.code ? closes?.[e.code] : undefined;
      // A refusal that no retry can fix turns the box off and says what to do instead; the turn shows no Try again.
      if (stop) {
        setRefused(stop);
        setTurns((ts) => ts.filter((t) => t.id !== id));
      } else patch(id, { error: askFailure(e) });
    }
  }

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="risk-ask">
      {shut && (
        <Alert data-testid={shut.testId}>
          <AlertDescription className="flex flex-col items-start gap-2">
            {shut.message}
            <Button asChild size="sm" variant="outline">
              <Link href={shut.action.href}>{shut.action.label}</Link>
            </Button>
          </AlertDescription>
        </Alert>
      )}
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
        <Textarea
          id="risk-ask-question"
          rows={2}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              void send(input);
            }
          }}
          placeholder="e.g. which policy covers vendor model changes?"
          disabled={!!shut}
          aria-invalid={tooLong}
          aria-describedby={tooLong ? 'risk-ask-too-long' : undefined}
          data-testid="risk-ask-question"
        />
        {tooLong && (
          <p id="risk-ask-too-long" className="text-xs text-destructive-text">
            A question can be up to {QUESTION_MAX} characters.
          </p>
        )}
        <LoadingButton type="submit" className="self-start" disabled={!input.trim() || tooLong || !!shut} isLoading={ask.isPending} loadingText="Asking…" data-testid="risk-ask-send">
          <Send className="size-4" aria-hidden /> Ask
        </LoadingButton>
      </form>

      {/* Answers and failures arrive after the button is pressed, so they are announced as they land. */}
      <div className="flex flex-col gap-4" aria-live="polite" data-testid="risk-ask-turns">
        {turns.map((t) => {
          // Sent before a reload: no request is running for it any more, so its answer will not come.
          const error = t.error ?? (!t.answer && !isLive(key, t.id) ? 'The answer did not arrive before the page was reloaded.' : undefined);
          return (
          <div key={t.id} className="flex flex-col gap-3" data-testid="risk-ask-turn">
            <p className="text-sm font-medium">{t.question}</p>
            {error ? (
              <Alert variant="destructive" data-testid="risk-ask-failed">
                <AlertDescription className="flex flex-col items-start gap-2">
                  {error}
                  <Button size="sm" variant="outline" disabled={ask.isPending} data-testid="risk-ask-try-again" onClick={() => void send(t.question, t.id)}>
                    Try again
                  </Button>
                </AlertDescription>
              </Alert>
            ) : !t.answer ? (
              <Working>Reading the documents…</Working>
            ) : (
              <AnswerView answer={t.answer} />
            )}
          </div>
          );
        })}
      </div>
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
        {!a.noAnswer && a.answerSkipped && (
          <Alert data-testid="risk-ask-answer-skipped">
            <AlertDescription>No answer was written, so the passages are shown: {stepReason(a.answerSkipped)}.</AlertDescription>
          </Alert>
        )}
        {(written || a.noAnswer) && <p className="text-sm leading-relaxed whitespace-pre-wrap">{a.answer}</p>}
        {shown.length > 0 && (
          <ol className="flex flex-col gap-1.5 text-xs" data-testid="risk-ask-citations">
            {shown.map((c) => (
              <li key={c.n} className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <Link href={documentHref(c.documentId, c.page ?? undefined)} onClick={() => keepOpen(REOPEN_ASK)} className="underline underline-offset-4" data-testid="risk-ask-citation">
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
