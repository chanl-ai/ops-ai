'use client';

import * as React from 'react';
import { CalendarDays } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Calendar } from '@/components/ui/calendar';
import { Input } from '@/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { dateOnly } from '@/lib/format';
import { inputShown } from '@/lib/masked-values';

export interface AnswerFieldProps {
  type: 'text' | 'textarea' | 'number' | 'date' | 'select';
  id?: string;
  testId?: string;
  value: string;
  onChange: (value: string) => void;
  options?: string[];
  placeholder?: string;
  disabled?: boolean;
  invalid?: boolean;
  rows?: number;
  /** A number kept as digits and read with thousands separators once the person leaves it. */
  grouped?: boolean;
  /** A date picked from a calendar, not typed. */
  calendar?: boolean;
  onBlur?: () => void;
  onKeyDown?: (e: React.KeyboardEvent) => void;
  'aria-labelledby'?: string;
}

const digits = (typed: string) => typed.replace(/[^\d.-]/g, '');
const separated = (value: string) => value.replace(/^(-?)(\d+)/, (_, sign: string, whole: string) => sign + whole.replace(/\B(?=(\d{3})+$)/g, ','));
const pad = (n: number) => String(n).padStart(2, '0');

/** One answer's input, by its kind: what an app's form and an agent's question are filled in with. Every value is a string. */
export function AnswerField({ type, id, testId, value, onChange, options, placeholder, disabled, invalid, rows = 3, grouped, calendar, onBlur, onKeyDown, ...rest }: AnswerFieldProps) {
  const [focused, setFocused] = React.useState(false);
  const [picking, setPicking] = React.useState(false);
  // A masked prefill draws as "Hidden" while the value keeps its token, so a submit still says it was masked.
  const typed = inputShown(value);
  const shared = { id, 'data-testid': testId, disabled, 'aria-invalid': invalid || undefined, 'aria-labelledby': rest['aria-labelledby'] };
  if (type === 'select')
    return (
      <Select value={value} onValueChange={onChange} onOpenChange={(open) => !open && onBlur?.()} disabled={disabled}>
        <SelectTrigger {...shared} className="w-full">
          <SelectValue placeholder={placeholder ?? 'Choose…'} />
        </SelectTrigger>
        <SelectContent>
          {options?.map((o) => (
            <SelectItem key={o} value={o}>
              {o}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    );
  if (type === 'textarea')
    return <Textarea {...shared} rows={rows} value={typed.value} placeholder={typed.placeholder ?? placeholder} onChange={(e) => onChange(e.target.value)} onBlur={onBlur} onKeyDown={onKeyDown} />;
  if (type === 'date' && calendar) {
    const day = /^\d{4}-\d{2}-\d{2}$/.test(value) ? new Date(`${value}T12:00:00`) : undefined;
    return (
      <Popover open={picking} onOpenChange={setPicking}>
        <PopoverTrigger asChild>
          <Button {...shared} type="button" variant="outline" className="w-full justify-start font-normal sm:w-60">
            <CalendarDays className="size-4" aria-hidden />
            {value ? dateOnly(value) : (placeholder ?? 'Pick a date')}
          </Button>
        </PopoverTrigger>
        <PopoverContent align="start" className="w-auto p-0">
          <Calendar
            mode="single"
            autoFocus
            captionLayout="dropdown"
            // With the drop-downs the calendar ends at this December unless told otherwise, and an answer is often a date to come.
            endMonth={new Date(new Date().getFullYear() + 10, 11)}
            defaultMonth={day}
            selected={day}
            onSelect={(picked) => {
              if (picked) onChange(`${picked.getFullYear()}-${pad(picked.getMonth() + 1)}-${pad(picked.getDate())}`);
              setPicking(false);
            }}
          />
        </PopoverContent>
      </Popover>
    );
  }
  const number = type === 'number';
  return (
    <Input
      {...shared}
      type={type === 'date' ? 'date' : 'text'}
      inputMode={number ? 'decimal' : undefined}
      value={number && grouped && !focused ? separated(typed.value) : typed.value}
      placeholder={typed.placeholder ?? placeholder}
      onChange={(e) => onChange(number && grouped ? digits(e.target.value) : e.target.value)}
      onFocus={() => setFocused(true)}
      onBlur={() => {
        setFocused(false);
        onBlur?.();
      }}
      onKeyDown={onKeyDown}
    />
  );
}
