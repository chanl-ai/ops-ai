'use client';

import * as React from 'react';
import type { Editor } from '@tiptap/core';

import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { fieldNames, withField } from '@/lib/written/commands';
import { newFact, type Facts } from '@/lib/written/facts';

export interface FieldDialogProps {
  editor: Editor;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCloseAutoFocus?: (event: Event) => void;
  /** The facts the document holds, as last read. */
  info: Facts['info'];
  /** Stores a new fact; a sentence where it was not stored. */
  onAdd: (fact: { name: string; label: string; value: string }) => Promise<string | null>;
}

/** Puts a fact at the cursor: one the document already has, or a new one with its label and, if known, its value. */
export function FieldDialog({ editor, open, onOpenChange, onCloseAutoFocus, info,onAdd }: FieldDialogProps) {
  const [label, setLabel] = React.useState('');
  const [value, setValue] = React.useState('');
  const [error, setError] = React.useState<string>();
  const [adding, setAdding] = React.useState(false);
  React.useEffect(() => {
    if (!open) return;
    setLabel('');
    setValue('');
    setError(undefined);
  }, [open]);

  const names = open ? [...new Set([...fieldNames(editor.state.doc), ...Object.keys(info)])] : [];
  const have = Object.fromEntries(names.map((name) => [name, (Object.hasOwn(info, name) && info[name].label) || name]));

  const put = (name: string) => {
    onOpenChange(false);
    const tr = withField(editor.state, name);
    if (tr) editor.view.dispatch(tr);
    editor.commands.focus();
  };
  const add = async () => {
    const wanted = label.trim();
    if (!wanted) return setError('Give it a label.');
    const made = newFact(wanted, have);
    if ('why' in made) return setError(made.why);
    setAdding(true);
    const why = await onAdd({ name: made.name, label: wanted, value: value.trim() }).finally(() => setAdding(false));
    if (why) return setError(why);
    put(made.name);
  };

  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      onCloseAutoFocus={onCloseAutoFocus}
      size="sm"
      title="Add field"
      onSubmit={() => void add()}
      footer={
        <div className="flex w-full items-center justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" disabled={adding} data-testid="field-save">
            Insert
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-3">
        <FormField id="document-field" label="Label" error={error}>
          <Input
            id="document-field"
            value={label}
              placeholder="e.g. Loan amount"
            maxLength={80}
            autoFocus
            aria-invalid={!!error}
            onChange={(e) => {
              setLabel(e.target.value);
              setError(undefined);
            }}
            data-testid="field-label"
          />
        </FormField>
        <FormField id="document-field-value" label="Value">
          <Input id="document-field-value" value={value} placeholder="e.g. $250,000" maxLength={500} onChange={(e) => setValue(e.target.value)} data-testid="field-value" />
        </FormField>
        {names.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {names.map((name) => (
              <Button key={name} type="button" variant="outline" size="sm" className="max-w-full" onClick={() => put(name)} data-testid={`field-used-${name}`}>
                <span className="truncate">{have[name]}</span>
              </Button>
            ))}
          </div>
        )}
      </div>
    </DialogShell>
  );
}
