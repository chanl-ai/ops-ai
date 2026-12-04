'use client';

import * as React from 'react';
import { Check, ChevronsUpDown, X } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from '@/components/ui/command';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { cn } from '@/lib/utils';

export interface PickerOption {
  value: string;
  label: string;
  hint?: string;
}

function List({ options, selected, onPick, noun, testId }: { options: PickerOption[]; selected: string[]; onPick: (v: string) => void; noun: string; testId?: string }) {
  return (
    <Command>
      <CommandInput placeholder={`Search ${noun}…`} data-testid={testId ? `${testId}-search` : undefined} />
      <CommandList>
        <CommandEmpty>No {noun} found.</CommandEmpty>
        <CommandGroup>
          {options.map((o) => (
            <CommandItem key={o.value} value={`${o.label} ${o.hint ?? ''}`} onSelect={() => onPick(o.value)} data-testid={testId ? `${testId}-option-${o.value}` : undefined}>
              <Check className={cn('size-4', selected.includes(o.value) ? 'opacity-100' : 'opacity-0')} />
              <span className="flex-1">{o.label}</span>
              {o.hint && <span className="text-xs text-muted-foreground">{o.hint}</span>}
            </CommandItem>
          ))}
        </CommandGroup>
      </CommandList>
    </Command>
  );
}

/**
 * Pick one of many by searching: a team, an agent, a model alias. A combobox takes no name from its text, so `label`
 * names it unless `id` ties it to a visible <label>.
 */
export function Combobox({ options, value, onChange, noun, placeholder, id, label, className, disabled, testId, invalid, onOpenChange }: { options: PickerOption[]; value: string | null; onChange: (v: string) => void; noun: string; placeholder?: string; id?: string; label?: string; className?: string; disabled?: boolean; testId?: string; invalid?: boolean; onOpenChange?: (open: boolean) => void }) {
  const [open, setOpen] = React.useState(false);
  const current = options.find((o) => o.value === value);
  return (
    <Popover open={open} onOpenChange={(o) => (setOpen(o), onOpenChange?.(o))}>
      <PopoverTrigger asChild>
        <Button id={id} type="button" variant="outline" role="combobox" aria-expanded={open} aria-label={id ? undefined : (label ?? `Choose ${noun}`)} aria-invalid={invalid || undefined} disabled={disabled} data-testid={testId} className={cn('w-full justify-between bg-card font-normal', className)}>
          <span className={cn('truncate', !current && 'text-muted-foreground')}>{current?.label ?? placeholder ?? `Choose ${noun}`}</span>
          <ChevronsUpDown className="size-4 shrink-0 opacity-50" />
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-(--radix-popover-trigger-width) p-0" align="start">
        <List
          options={options}
          selected={value ? [value] : []}
          noun={noun}
          testId={testId}
          onPick={(v) => {
            onChange(v);
            setOpen(false);
          }}
        />
      </PopoverContent>
    </Popover>
  );
}

/** Pick several by searching; the choices show as removable chips under the field. `label` names it, as for Combobox. */
export function MultiSelect({ options, value, onChange, noun, placeholder, label }: { options: PickerOption[]; value: string[]; onChange: (v: string[]) => void; noun: string; placeholder?: string; label?: string }) {
  const [open, setOpen] = React.useState(false);
  const toggle = (v: string) => onChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v]);
  return (
    <div className="flex flex-col gap-2">
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button type="button" variant="outline" role="combobox" aria-expanded={open} aria-label={label ?? `Choose ${noun}`} className="w-full justify-between bg-card font-normal">
            <span className={cn('truncate', !value.length && 'text-muted-foreground')}>{value.length ? `${value.length} selected` : (placeholder ?? `Choose ${noun}`)}</span>
            <ChevronsUpDown className="size-4 shrink-0 opacity-50" />
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-(--radix-popover-trigger-width) p-0" align="start">
          <List options={options} selected={value} noun={noun} onPick={toggle} />
        </PopoverContent>
      </Popover>
      {value.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {value.map((v) => (
            <Badge key={v} variant="secondary" className="gap-1 font-normal">
              {options.find((o) => o.value === v)?.label ?? v}
              <button type="button" aria-label={`Remove ${options.find((o) => o.value === v)?.label ?? v}`} onClick={() => toggle(v)} className="rounded-sm hover:text-foreground">
                <X className="size-3" />
              </button>
            </Badge>
          ))}
        </div>
      )}
    </div>
  );
}
