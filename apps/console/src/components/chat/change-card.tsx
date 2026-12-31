'use client';

import * as React from 'react';

import { PassageDiff } from '@/components/knowledge/changes/diff';
import { LoadingButton } from '@/components/shared/loading-button';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { isOffered, useRedo, useTurnChanges, useUndo } from '@/hooks/written-queries';
import type { PartChange, Piece, ReplyChange } from '@/lib/types/written';
import { linesOf } from '@/lib/written/pieces';

import type { DocumentLine } from './document-card';
import { FinishedLine } from './finished-line';

const KIND = { same: 'Unchanged', changed: 'Changed', added: 'Added', removed: 'Removed', moved: 'Moved' } as const;

const words = (part: PartChange['before']) => (part ? linesOf(part as Piece).join('\n') : '');

/** One part's words, what went struck through and what came underlined; a part that only moved reads as it is. */
function Words({ change }: { change: PartChange }) {
  const before = words(change.before);
  const after = words(change.after);
  if (before === after) return <p className="text-sm whitespace-pre-wrap wrap-break-word">{after}</p>;
  return <PassageDiff before={before} after={after} className="border-0 bg-transparent p-0 font-sans text-sm" />;
}

function Changes({ documentId, turnId }: { documentId: string; turnId: string }) {
  const query = useTurnChanges(documentId, turnId, true);
  if (query.isPending)
    return (
      <div className="flex flex-col gap-2" role="status" aria-label="Loading changes">
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-4/5" />
      </div>
    );
  if (!query.data)
    return (
      <p className="flex items-center gap-2 text-sm text-destructive-text">
        Couldn’t load the changes
        <Button variant="outline" size="sm" onClick={() => void query.refetch()}>
          Retry
        </Button>
      </p>
    );
  return (
    <ul className="flex flex-col gap-3" data-testid="change-parts">
      {query.data.changes.map((c) => (
        <li key={c.pieceId} className="flex flex-col gap-1.5 rounded-md bg-muted p-3">
          <p className="text-xs font-medium">{KIND[c.change]}</p>
          <Words change={c} />
        </li>
      ))}
    </ul>
  );
}

/** Undo of a reply's change, or once undone, Put it back: the button, and why it cannot be or did not work. */
function useTurnWay(change: ReplyChange, onUndone: () => void) {
  const undo = useUndo();
  const redo = useRedo();
  const way = change.undone ? ({ call: 'redo', act: redo, label: 'Put it back', busy: 'Putting it back…', failed: 'Couldn’t put it back.' } as const) : ({ call: 'undo', act: undo, label: 'Undo', busy: 'Undoing…', failed: 'Couldn’t undo.' } as const);
  // Whether it may be done, and why not, as the service says.
  const allowed = change[way.call];
  // A new document has nothing to go back to; it can be deleted instead.
  const offered = change.unavailable !== 'deleted' && !change.made && isOffered(way.call);
  const run = () => way.act.mutate({ documentId: change.documentId, turnId: change.turnId }, { onSuccess: onUndone });
  return {
    button: offered && (
      <LoadingButton variant="ghost" size="sm" className="-my-1.5" isLoading={way.act.isPending} loadingText={way.busy} disabled={!allowed.ok} onClick={(e) => { if (e.detail < 2) run(); /* the second click of a double one */ }} data-testid={`change-${way.call}`}>
        {way.label}
      </LoadingButton>
    ),
    notes: (
      <>
        {offered && !allowed.ok && allowed.reason && <p className="text-xs text-muted-foreground">{allowed.reason}</p>}
        {way.act.isError && allowed.ok && (
          <p className="flex flex-wrap items-center gap-2 text-sm text-destructive-text" role="alert">
            {way.failed} {way.act.error.message}
            <Button variant="outline" size="sm" onClick={run}>
              Retry
            </Button>
          </p>
        )}
      </>
    ),
  };
}

/** Where the document covers the chat, as on a phone: what the chat's last reply did to it, and Undo. */
export function ChangeStrip({ change }: { change: ReplyChange }) {
  const way = useTurnWay(change, () => {});
  return (
    <div className="flex shrink-0 flex-col gap-1 border-t bg-card px-3 py-2" data-testid="change-strip">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 text-sm wrap-break-word">{change.undone ? 'Chat: undone' : `Chat: ${change.line}`}</p>
        {way.button}
      </div>
      {way.notes}
    </div>
  );
}

/**
 * A reply's change to a document, as one line with Undo, or once undone, Put it back. Pressed, it shows the version and
 * the old and new words. What still needs the person's eye stays under the line.
 */
export function ChangeDetail({ change, line }: { change: ReplyChange; line: DocumentLine }) {
  const way = useTurnWay(change, line.onUndone);
  const parts = !change.made && isOffered('turnChanges');
  return (
    <div className="flex flex-col gap-1.5">
      <FinishedLine
        icon={line.icon}
        // Only a chat with several documents has to say which one.
        line={`${change.undone ? 'Undone: ' : ''}${change.number > 0 ? `${line.title}: ` : ''}${change.line}`}
        action={
          <span className="flex shrink-0 items-center">
            {line.open}
            {way.button}
          </span>
        }
        testId="change-show"
      >
        <div className="flex flex-col gap-2 pl-6">
          <p className="text-xs text-muted-foreground">{[line.title, line.version].filter(Boolean).join(' · ')}</p>
          {parts && <Changes documentId={change.documentId} turnId={change.turnId} />}
        </div>
      </FinishedLine>
      {!!change.leftovers?.length && <p className="pl-6 text-sm text-warning-text">The old words are still in: {change.leftovers.map((l) => l.text).join(' · ')}</p>}
      {way.notes}
    </div>
  );
}
