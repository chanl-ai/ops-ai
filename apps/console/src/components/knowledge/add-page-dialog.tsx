'use client';

import * as React from 'react';

import { PageFields } from '@/components/knowledge/page-fields';
import { DialogShell } from '@/components/shared/dialog-shell';
import { DiscardDialog } from '@/components/shared/discard-dialog';
import { LoadingButton } from '@/components/shared/loading-button';
import { Button } from '@/components/ui/button';

/**
 * Write a page: a title and its text, Markdown allowed (a `##` heading starts a section that citations name). Each
 * error sits under its own field and the text typed is kept; closing asks first only when something was typed.
 * `applies` is the line that says how the page is split and where to change that.
 */
export function AddPageDialog({
  open,
  onOpenChange,
  onSubmit,
  saving,
  title: heading = 'Write a page',
  applies,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSubmit: (input: { title: string; text: string }) => Promise<unknown>;
  saving: boolean;
  /** The dialog's title: the words of the control that opened it. */
  title?: string;
  applies?: React.ReactNode;
}) {
  const [title, setTitle] = React.useState('');
  const [text, setText] = React.useState('');
  const [tried, setTried] = React.useState(false);
  const [error, setError] = React.useState<string | undefined>();
  const [asking, setAsking] = React.useState(false);
  React.useEffect(() => {
    if (open) {
      setTitle('');
      setText('');
      setTried(false);
      setError(undefined);
      setAsking(false);
    }
  }, [open]);
  const titleError = tried && !title.trim() ? 'Give the page a title.' : undefined;
  const textError = tried && !text.trim() ? 'Write the page’s text.' : undefined;
  const submit = () => {
    setTried(true);
    setError(undefined);
    if (!title.trim() || !text.trim()) return;
    onSubmit({ title: title.trim(), text }).then(
      () => onOpenChange(false),
      (e: Error) => setError(e.message),
    );
  };
  const close = (o: boolean) => {
    if (o || saving) return;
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
            <Button type="button" variant="outline" onClick={() => close(false)} disabled={saving}>
              Cancel
            </Button>
            <LoadingButton type="submit" isLoading={saving} loadingText="Adding…" data-testid="page-submit">
              Add page
            </LoadingButton>
          </div>
        }
      >
        <div className="flex flex-col gap-4">
          <PageFields idPrefix="page" title={title} text={text} onTitle={setTitle} onText={setText} titleError={titleError} textError={textError} autoFocus />
          {applies}
        </div>
      </DialogShell>
      <DiscardDialog open={asking} onOpenChange={setAsking} title="Discard this page?" description="Nothing is saved until you add it. Closing now discards what you typed." onDiscard={() => onOpenChange(false)} testId="page-discard" />
    </>
  );
}
