/** The two fields of a look: a colour and a choice from a fixed list. The Theme dialog and the Brand page both use them. */
import * as React from 'react';

import { FormField } from '@/components/shared/form-field';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { hexOf } from '@/lib/written/theme-form';

/** A colour as six hex digits, beside the browser's own picker. `error` is a refusal of the service's. */
export function ColourField({ id, label, value, onChange, disabled, error, children }: { id: string; label: string; value: string; onChange: (value: string) => void; disabled?: boolean; error?: string; children?: React.ReactNode }) {
  const hex = hexOf(value);
  return (
    <FormField id={id} label={label} error={hex ? error : 'Six digits, 0 to 9 and A to F.'}>
      <div className="flex items-center gap-2">
        <Input id={id} value={value} placeholder="e.g. 1B8060" maxLength={7} disabled={disabled} className="font-mono" aria-invalid={!hex || !!error} onChange={(e) => onChange(e.target.value)} data-testid={id} />
        <Input type="color" aria-label={`${label}, picker`} value={`#${hex ?? '000000'}`} disabled={disabled} className="w-14 shrink-0 cursor-pointer p-1" onChange={(e) => onChange(e.target.value.slice(1).toUpperCase())} data-testid={`${id}-picker`} />
        {children}
      </div>
    </FormField>
  );
}

export function ChoiceField({ id, label, value, options, onChange, disabled, error }: { id: string; label: string; value: string; options: string[]; onChange: (value: string) => void; disabled?: boolean; error?: string }) {
  return (
    <FormField id={id} label={label} error={error}>
      <Select value={value} onValueChange={onChange} disabled={disabled}>
        <SelectTrigger id={id} className="w-full" data-testid={id}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {options.map((o) => <SelectItem key={o} value={o}>{o}</SelectItem>)}
        </SelectContent>
      </Select>
    </FormField>
  );
}
