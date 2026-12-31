'use client';

import * as React from 'react';
import { toast } from 'sonner';

import { ConfirmActionDialog } from '@/components/shared/confirm-action-dialog';
import { useLeaveOutText, useSource } from '@/hooks/knowledge-queries';
import { useCan } from '@/hooks/me-queries';

/** What a document's text offers a person who may change its source: leave a block out of the source, or put it back. */
export interface LeaveOut {
  ask: (text: string) => void;
  putBack: (text: string) => void;
  busy: boolean;
}

/**
 * Leaving a block's text out of every document of a source, from the text of one of them. `offer` is null for a person
 * who may not change the source, and `dialog` asks before a block is left out, since every document that holds it changes.
 */
export function useLeaveOut(sourceId: string | undefined): { offer: LeaveOut | null; dialog: React.ReactNode } {
  const may = useCan('knowledge', 'edit') === true;
  const source = useSource(sourceId ?? '', may && !!sourceId);
  const save = useLeaveOutText(sourceId ?? '');
  const [asked, setAsked] = React.useState<string | null>(null);
  if (!may || !source.data || source.data.canEdit === false) return { offer: null, dialog: null };

  const putBack = (text: string) =>
    save.mutate(
      { remove: text },
      {
        onSuccess: () => toast.success('Text put back', { description: 'The source’s chunks are rebuilt in the background.' }),
        onError: (e) => toast.error('Couldn’t put the text back', { description: e.message }),
      },
    );
  return {
    offer: { ask: setAsked, putBack, busy: save.isPending },
    dialog: (
      <ConfirmActionDialog
        open={asked !== null}
        onOpenChange={(o) => !o && setAsked(null)}
        title="Leave this text out?"
        consequence={`Search and answers stop using it in every document of ${source.data.name}, now and after each sync.`}
        note="The files do not change. You can put the text back in the source’s settings."
        runsNow
        confirmLabel="Leave out"
        isPending={save.isPending}
        onConfirm={async () => {
          await save.mutateAsync({ add: asked ?? '' });
          toast.success('Text left out', { description: 'The source’s chunks are rebuilt in the background.' });
        }}
      >
        <blockquote className="max-h-40 overflow-y-auto rounded-md border bg-muted/40 p-3 text-sm wrap-break-word whitespace-pre-line" data-testid="leave-out-text">
          {asked}
        </blockquote>
      </ConfirmActionDialog>
    ),
  };
}
