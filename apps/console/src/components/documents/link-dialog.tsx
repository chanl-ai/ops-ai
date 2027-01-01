'use client';

import * as React from 'react';
import type { Editor } from '@tiptap/core';

import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { CHANGED_ELSEWHERE, onApplyLink } from '@/lib/written/filled-box';
import { linkAddress } from '@/lib/written/inline';

/** Links the selected words, or changes or removes the link the cursor is in. */
export function LinkDialog({ editor, open, onOpenChange, onCloseAutoFocus }: { editor: Editor; open: boolean; onOpenChange: (open: boolean) => void; onCloseAutoFocus?: (event: Event) => void }) {
  const [address, setAddress] = React.useState('');
  const [error, setError] = React.useState<string>();
  const current = open ? ((editor.getAttributes('link').href as string | undefined) ?? '') : '';
  // What the box showed, which the link itself may have left since.
  const shown = React.useRef('');
  React.useEffect(() => {
    if (!open) return;
    shown.current = (editor.getAttributes('link').href as string | undefined) ?? '';
    setAddress(shown.current);
    setError(undefined);
  }, [open, editor]);

  const submit = () => {
    const typed = address.trim();
    const href = linkAddress(typed) ?? (/^[^\s:/@]+\.[^\s:@]+$/.test(typed) ? linkAddress(`https://${typed}`) : undefined);
    if (!href) return setError('Use an address that starts with https://, http:// or mailto:.');
    const stored = (editor.getAttributes('link').href as string | undefined) ?? '';
    // Addresses are compared, not what was typed: a.test reads as https://a.test.
    const does = onApplyLink(shown.current, href, stored, !editor.state.selection.empty);
    if (does === 'changedElsewhere') {
      shown.current = stored;
      return setError(CHANGED_ELSEWHERE);
    }
    onOpenChange(false);
    if (does === 'nothing') return;
    const chain = editor.chain().focus().extendMarkRange('link');
    // With nothing selected the address itself becomes the linked words.
    if (editor.state.selection.empty && !current) chain.insertContent({ type: 'text', text: typed, marks: [{ type: 'link', attrs: { href } }] }).run();
    else chain.setLink({ href }).run();
  };

  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      onCloseAutoFocus={onCloseAutoFocus}
      size="sm"
      title={current ? 'Edit link' : 'Add link'}
      onSubmit={submit}
      footer={
        <div className="flex w-full items-center justify-end gap-2">
          {current && (
            <Button
              type="button"
              variant="outline"
              className="mr-auto"
              onClick={() => {
                onOpenChange(false);
                editor.chain().focus().extendMarkRange('link').unsetLink().run();
              }}
            >
              Remove link
            </Button>
          )}
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" data-testid="link-save">
            Apply
          </Button>
        </div>
      }
    >
      <FormField id="document-link" label="Address" error={error}>
        <Input
          id="document-link"
          value={address}
          autoFocus
          aria-invalid={!!error}
          placeholder="https://"
          onChange={(e) => {
            setAddress(e.target.value);
            setError(undefined);
          }}
          data-testid="link-address"
        />
      </FormField>
    </DialogShell>
  );
}
