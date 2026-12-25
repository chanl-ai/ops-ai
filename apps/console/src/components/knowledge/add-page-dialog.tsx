'use client';

import * as React from 'react';

import { PageFields } from '@/components/knowledge/page-fields';
import { DialogShell } from '@/components/shared/dialog-shell';
import { DiscardDialog } from '@/components/shared/discard-dialog';
import { LoadingButton } from '@/components/shared/loading-button';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';

/**
 * Write a page: a title and its text, Markdown allowed (a `##` heading starts a section that citations name). Each
 * error sits under its own field and the text typed is kept; closing asks first only when something was typed. A
 * title the base already has is said before anything is saved: Replace, or change the title.
 * `applies` is the line that says how the page is split and where to change that.
 */
export function AddPageDialog({
  open,
  onOpenChange,
  onSubmit,
  saving,
  title: heading = 'Write a page',
  applies,
  findTitle,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** `replaces` is true when the person chose to replace the page that has this title. */
  onSubmit: (input: { title: string; text: string }, replaces: boolean) => Promise<unknown>;
  saving: boolean;
  /** Looks for the title among the documents already there; left out, nothing is asked before saving. */
  findTitle?: (title: string) => Promise<'page' | 'document' | null>;
  /** The dialog's title: the words of the control that opened it. */
  title?: string;
  applies?: React.ReactNode;
}) {
  const [title, setTitle] = React.useState('');
  const [text, setText] = React.useState('');
  const [tried, setTried] = React.useState(false);
  const [error, setError] = React.useState<string | undefined>();
  const [asking, setAsking] = React.useState(false);
  // The title a clash was found for, and with what; typing another title withdraws it.
  const [clash, setClash] = React.useState<{ title: string; with: 'page' | 'document' } | null>(null);
  const [looking, setLooking] = React.useState(false);
  React.useEffect(() => {
    if (open) {
      setClash(null);
      setLooking(false);
      setTitle('');
      setText('');
      setTried(false);
      setError(undefined);
      setAsking(false);
    }
  }, [open]);
  const titleError = tried && !title.trim() ? 'Give the page a title.' : undefined;
  const textError = tried && !text.trim() ? 'Write the page’s text.' : undefined;
  const warned = clash?.title === title.trim() ? clash : null;
  const submit = async () => {
    setTried(true);
    setError(undefined);
    const named = title.trim();
    if (!named || !text.trim()) return;
    try {
      if (findTitle && !warned) {
        setLooking(true);
        const found = await findTitle(named).finally(() => setLooking(false));
        if (found) return setClash({ title: named, with: found });
      }
      await onSubmit({ title: named, text }, warned?.with === 'page');
      onOpenChange(false);
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const busy = saving || looking;
  const close = (o: boolean) => {
    if (o || busy) return;
    if (title.trim() || text.trim()) return setAsking(true);
    onOpenChange(false);
  };
  return (
    <>
      <DialogShell
        open={open}
        onSubmit={submit}
        onOpenChange={close}
        size="md"
        title={heading}
        description="It is indexed when you add it and cited like any document."
        footer={
          <div className="flex w-full items-center justify-end gap-2">
            {error && (
              <p role="alert" className="mr-auto text-xs text-destructive-text" data-testid="page-error">
                {error}
              </p>
            )}
            <Button type="button" variant="outline" onClick={() => close(false)} disabled={busy}>
              Cancel
            </Button>
            <LoadingButton type="submit" isLoading={busy} loadingText={looking ? 'Checking the title…' : 'Adding…'} data-testid="page-submit">
              {warned?.with === 'page' ? 'Replace page' : warned ? 'Add anyway' : 'Add page'}
            </LoadingButton>
          </div>
        }
      >
        <div className="flex flex-col gap-4">
          <PageFields idPrefix="page" title={title} text={text} onTitle={setTitle} onText={setText} titleError={titleError} textError={textError} autoFocus />
          {warned && (
            <Alert data-testid="page-title-taken">
              <AlertTitle>{warned.with === 'page' ? `A page titled ${warned.title} is already here` : `A document titled ${warned.title} is already here`}</AlertTitle>
              <AlertDescription>
                {warned.with === 'page'
                  ? 'Replace it with this text, which becomes its next version, or change the title to add a new page.'
                  : 'It is not a page, so it stays as it is and this page is added beside it. Change the title to tell them apart.'}
              </AlertDescription>
            </Alert>
          )}
          {applies}
        </div>
      </DialogShell>
      <DiscardDialog open={asking} onOpenChange={setAsking} title="Discard this page?" description="Nothing is saved until you add it. Closing now discards what you typed." onDiscard={() => onOpenChange(false)} testId="page-discard" />
    </>
  );
}
