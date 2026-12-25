'use client';

import * as React from 'react';
import { Controller, type Control, type FieldPath, type FieldValues } from 'react-hook-form';

import { FormField } from '@/components/shared/form-field';
import { Input } from '@/components/ui/input';
import { Slider } from '@/components/ui/slider';

import { typedShare } from './typed-share';

/**
 * The number box. While it has focus it shows exactly what is typed, so a number can be typed through another one
 * ("0" on the way to "0.7") and an emptied box stays empty; the form holds the typed number, or with none, the number
 * the box had when typing began.
 */
function ShareBox({ id, value, invalid, onChange, onBlur }: { id: string; value: number; invalid: boolean; onChange: (value: number) => void; onBlur: () => void }) {
  const [typing, setTyping] = React.useState<{ text: string; from: number } | null>(null);
  return (
    <Input
      id={id}
      inputMode="decimal"
      className="w-24 bg-background text-right tabular-nums"
      value={typing ? typing.text : String(value)}
      onFocus={() => setTyping({ text: String(value), from: value })}
      onChange={(e) => {
        const from = typing ? typing.from : value;
        setTyping({ text: e.target.value, from });
        onChange(typedShare(e.target.value) ?? from);
      }}
      onBlur={() => {
        setTyping(null);
        onBlur();
      }}
      aria-invalid={invalid}
    />
  );
}

/** A share from 0 to 1 as a slider with its number beside it, for a form field: a weight, a floor. */
export function NumberSlider<V extends FieldValues>({ control, name, id, label, hint, error }: { control: Control<V>; name: FieldPath<V>; id: string; label: string; hint: string; error?: string }) {
  return (
    <FormField id={id} label={label} hint={hint} error={error}>
      <Controller control={control} name={name} render={({ field }) => (
        <div className="flex items-center gap-3">
          <Slider className="max-w-80" value={[field.value as number]} min={0} max={1} step={0.01} onValueChange={([x]) => field.onChange(x)} aria-label={label} />
          <ShareBox id={id} value={field.value as number} invalid={!!error} onChange={field.onChange} onBlur={field.onBlur} />
        </div>
      )} />
    </FormField>
  );
}
