'use client';

import type { Editor } from '@tiptap/core';
import { useEditorState } from '@tiptap/react';
import { Users } from 'lucide-react';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import type { Piece } from '@/lib/types/written';
import { showBlock } from '@/lib/written/commands';
import { goesWithTheirs, type Conflict } from '@/lib/written/merge';
import { blocksOf, linesOf } from '@/lib/written/pieces';

function Version({ title, piece }: { title: string; piece: Piece | null }) {
  return (
    <div className="min-w-0 flex-1 basis-60">
      <p className="text-xs font-medium text-foreground">{title}</p>
      <p className="mt-1 max-h-32 overflow-y-auto text-sm whitespace-pre-wrap wrap-break-word" tabIndex={0} role="group" aria-label={title}>
        {piece ? linesOf(piece).join('\n') : 'Deleted'}
      </p>
    </div>
  );
}

/** Parts changed here and by someone else: both versions, and the person's choice. The page keeps theirs until then. */
export function ConflictPanel({ editor, conflicts, onChoose }: { editor: Editor; conflicts: Conflict[]; onChoose: (key: string, which: 'mine' | 'theirs') => void }) {
  const mine = useEditorState({ editor, selector: ({ editor: e }) => (!conflicts.length ? {} : Object.fromEntries(blocksOf(e.state.doc).map((b) => [b.key, b.piece]))) });
  const goes = useEditorState({ editor, selector: ({ editor: e }) => Object.fromEntries(conflicts.map((c) => [c.key, goesWithTheirs(e.state.doc, c)])) });
  if (!conflicts.length) return null;
  return (
    <div className="max-h-[40vh] overflow-y-auto border-b bg-card p-3" data-testid="document-conflicts">
      {conflicts.map((c) => (
        <Alert key={c.key} className="not-first:mt-3" data-testid="document-conflict">
          <Users className="size-4" aria-hidden />
          <AlertTitle className="line-clamp-none">Someone else changed this part too</AlertTitle>
          <AlertDescription className="flex w-full flex-col gap-3">
            <div className="flex w-full flex-wrap gap-4">
              <Version title="Yours, on the page" piece={mine[c.key] ?? null} />
              <Version title="Theirs, saved" piece={c.theirs} />
            </div>
            {goes[c.key] && (
              <p className="text-sm font-medium text-foreground" data-testid="conflict-goes">
                {goes[c.key]}
              </p>
            )}
            <div className="flex flex-wrap gap-2">
              <Button type="button" size="sm" onClick={() => onChoose(c.key, 'mine')} data-testid="conflict-mine">
                Keep mine
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => onChoose(c.key, 'theirs')} data-testid="conflict-theirs">
                Use theirs
              </Button>
              <Button type="button" size="sm" variant="ghost" onClick={() => showBlock(editor, c.key)}>
                Show part
              </Button>
            </div>
          </AlertDescription>
        </Alert>
      ))}
    </div>
  );
}
