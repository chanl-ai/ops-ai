'use client';

import { Controller, type Control, type FieldPath, type FieldValues } from 'react-hook-form';

import { FormField } from '@/components/shared/form-field';
import { Slider } from '@/components/ui/slider';

import { NumberBox } from './number-box';
import { heldShare } from './typed-share';

/** A share from 0 to 1 as a slider with its number beside it, for a form field: a weight, a floor. */
export function NumberSlider<V extends FieldValues>({ control, name, id, label, hint, error }: { control: Control<V>; name: FieldPath<V>; id: string; label: string; hint: string; error?: string }) {
  return (
    <FormField id={id} label={label} hint={hint} error={error}>
      <Controller control={control} name={name} render={({ field }) => (
        <div className="flex items-center gap-3">
          <Slider className="max-w-80" value={[field.value as number]} min={0} max={1} step={0.01} onValueChange={([x]) => field.onChange(x)} aria-label={label} />
          {/* The form holds the typed share, or with none, the share the box had when typing began. */}
          <NumberBox id={id} inputMode="decimal" className="w-24 bg-background text-right tabular-nums" value={field.value as number} held={(text, from) => heldShare(text, from)} onChange={field.onChange} onBlur={field.onBlur} aria-invalid={!!error} />
        </div>
      )} />
    </FormField>
  );
}
