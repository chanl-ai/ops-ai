'use client';

import * as React from 'react';
import { Plus, Undo2 } from 'lucide-react';

import { FormField } from '@/components/shared/form-field';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';

/** The texts a person left out of a source, each with a way to put it back, and a field to leave out another. */
export function LeftOutTexts({ value, onChange, changed }: { value: string[]; onChange: (v: string[]) => void; changed?: React.ReactNode }) {
  const [typed, setTyped] = React.useState('');
  const text = typed.trim();
  return (
    <FormField id="set-left-out" label="Left out" action={changed} hint="A paragraph, list item or table with these words is skipped in every document of this source.">
      <div className="flex flex-col gap-2">
        {value.map((t) => (
          <div key={t} className="flex items-start gap-2 rounded-md border bg-background px-3 py-2" data-testid="left-out-text">
            <span className="line-clamp-3 min-w-0 flex-1 text-sm wrap-break-word whitespace-pre-line">{t}</span>
            <Button type="button" variant="ghost" size="sm" onClick={() => onChange(value.filter((x) => x !== t))} data-testid="left-out-put-back">
              <Undo2 className="size-3.5" /> Put back
            </Button>
          </div>
        ))}
        <div className="flex items-start gap-2">
          <Textarea id="set-left-out" rows={2} className="min-w-0 flex-1 bg-background" value={typed} placeholder="e.g. Rated 4.8 by our customers" onChange={(e) => setTyped(e.target.value)} data-testid="left-out-new" />
          <Button
            type="button"
            variant="outline"
            disabled={!text || value.includes(text)}
            onClick={() => {
              onChange([...value, text]);
              setTyped('');
            }}
            data-testid="left-out-add"
          >
            <Plus className="size-3.5" /> Add text
          </Button>
        </div>
      </div>
    </FormField>
  );
}
