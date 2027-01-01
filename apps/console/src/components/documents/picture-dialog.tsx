'use client';

import * as React from 'react';

import { DialogShell } from '@/components/shared/dialog-shell';
import { FileUpload, type UploadItem, uploadsBlocker, uploadsReady } from '@/components/shared/file-upload';
import { FormField } from '@/components/shared/form-field';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { CHANGED_ELSEWHERE, onApply } from '@/lib/written/filled-box';
import { pictureWords } from '@/lib/written/picture-words';

export interface PictureData {
  fileId: string;
  alt: string;
}

/** Adds a picture from a file, or changes the words of one that is there. A web address is never asked for. */
export function PictureDialog({ open, onOpenChange, onCloseAutoFocus, picture, cover, onSave }: { open: boolean; onOpenChange: (open: boolean) => void; onCloseAutoFocus?: (event: Event) => void;/** Null to add one. */ picture: PictureData | null; /** A file for a cover, which keeps no words about it. */ cover?: 'picture' | 'logo'; onSave: (picture: PictureData) => void }) {
  const named = cover === 'logo' ? { title: 'Logo', add: 'Add logo' } : { title: cover ? 'Cover picture' : 'Add picture', add: 'Add picture' };
  const [items, setItems] = React.useState<UploadItem[]>([]);
  const [alt, setAlt] = React.useState('');
  const [error, setError] = React.useState<string>();
  const start = React.useRef(picture);
  start.current = picture;
  // What the box showed, which the picture's own words may have left since.
  const shown = React.useRef('');
  React.useEffect(() => {
    if (!open) return;
    shown.current = start.current?.alt ?? '';
    setItems([]);
    setAlt(shown.current);
    setError(undefined);
  }, [open]);

  const submit = () => {
    const fileId = picture?.fileId ?? (uploadsReady(items) ? items[0].fileId : undefined);
    if (!fileId) return setError(uploadsBlocker(items) ?? 'Choose a picture.');
    const does = picture ? onApply(shown.current, alt.trim(), picture.alt) : 'write';
    if (does === 'changedElsewhere') {
      shown.current = picture!.alt;
      return setError(CHANGED_ELSEWHERE);
    }
    // A picture being added and given no words is described by its file's name, where that says something.
    if (does === 'write') onSave({ fileId, alt: alt.trim() || (picture ? '' : pictureWords(items[0].name)) });
    onOpenChange(false);
  };

  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      onCloseAutoFocus={onCloseAutoFocus}
      size="md"
      title={picture ? 'Edit picture' : named.title}
      description={picture ? 'The words a screen reader reads in place of the picture.' : 'Only you can see this picture.'}
      onSubmit={submit}
      footer={
        <div className="flex w-full items-center justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" disabled={!picture && !uploadsReady(items)} data-testid="picture-save">
            {picture ? 'Apply' : named.add}
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-4" data-testid="picture-form">
        {!picture && (
          <FormField id="document-picture" label={cover === 'logo' ? 'Logo' : 'Picture'} error={error}>
            <FileUpload
              purpose="written_picture"
              title={cover === 'logo' ? 'Choose a logo' : 'Choose a picture'}
              id="document-picture"
              testId="document-picture"
              onChange={(next) => {
                setItems(next);
                setError(undefined);
              }}
            />
          </FormField>
        )}
        {!cover && (
          <FormField id="picture-alt" label="Description" optional error={picture ? error : undefined} hint="Read out to people who can’t see the picture.">
            <Input id="picture-alt" value={alt} onChange={(e) => setAlt(e.target.value)} placeholder="e.g. The north entrance after the repair" maxLength={500} data-testid="picture-alt" />
          </FormField>
        )}
      </div>
    </DialogShell>
  );
}
