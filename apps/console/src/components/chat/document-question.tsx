'use client';

import * as React from 'react';
import { Check } from 'lucide-react';

import { ChatButton } from '@/components/shared/chat-button';
import { Card } from '@/components/ui/card';
import { isMocked, isOffered } from '@/hooks/written-queries';
import type { DocumentQuestion } from '@/lib/types/chat';

/**
 * A reply's "which one?": a button for each match, sent at once. The message box stays usable for a typed answer.
 * Where a send cannot carry an answer yet, the matches are listed and typing is the way.
 */
export function DocumentQuestionCard({ question, sending, onAnswer }: { question: DocumentQuestion; /** A message of the chat is on its way. */ sending: boolean; /** Absent in a chat that takes no messages. */ onAnswer?: (choiceId: string, label: string) => void }) {
  const [sent, setSent] = React.useState<string | null>(null);
  // A send that ended without an answer failed, so the choice can be pressed again.
  React.useEffect(() => {
    if (!sending) setSent(null);
  }, [sending]);
  const answer = question.answer;
  const taken = question.choices.find((c) => c.id === answer?.choiceId);
  const offered = isOffered('answer');
  return (
    <Card role="group" aria-label={question.text} className="w-full gap-2 rounded-lg border-border px-3 py-2.5 shadow-none" data-testid="document-question">
      <p className="text-sm font-medium" role="status">{question.text}</p>
      {offered ? (
        <div className="flex flex-col gap-1.5">
          {question.choices.map((c) => (
            <ChatButton
              key={c.id}
              variant={taken?.id === c.id ? 'secondary' : 'outline'}
              // The words that tell two choices apart are at the end of a label, so it wraps and is never cut.
              className="h-auto min-h-7 justify-start py-1 text-left whitespace-normal"
              disabled={!!answer || !!sent || !onAnswer || c.unavailable === 'gone'}
              onClick={() => {
                setSent(c.id);
                onAnswer?.(c.id, c.label);
              }}
              data-testid={`question-choice-${c.id}`}
            >
              {taken?.id === c.id && <Check aria-hidden />}
              <span className="min-w-0 wrap-break-word">{c.label}</span>
              {c.unavailable === 'gone' && <span className="ml-auto text-muted-foreground">Deleted</span>}
            </ChatButton>
          ))}
        </div>
      ) : (
        <ul className="list-disc pl-5 text-sm">
          {question.choices.map((c) => (
            <li key={c.id}>{c.label}</li>
          ))}
        </ul>
      )}
      {(answer || sent) && (
        <p className="text-xs text-muted-foreground" role="status">
          {!answer ? 'Sending…' : taken ? `You chose ${taken.label}` : `You wrote: ${answer.text ?? ''}`}
        </p>
      )}
      {isMocked('answer') && <p className="text-xs text-muted-foreground">Mocked. Nothing saved.</p>}
    </Card>
  );
}
