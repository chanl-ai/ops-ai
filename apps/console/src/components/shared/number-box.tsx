'use client';

import * as React from 'react';

import { Input } from '@/components/ui/input';

type InputProps = Omit<React.ComponentProps<typeof Input>, 'value' | 'onChange' | 'type'>;

/**
 * A box a number is typed into. While it has focus it shows exactly what is typed, so a number can be typed through
 * another one ("0" on the way to "0.7", "1" on the way to "12") and an emptied box stays empty. `held` says what the
 * form holds for the typed text (`heldShare`, `heldWhole`): the typed number, or with none, the number the box had
 * when typing began. Nothing is written while that is no number.
 */
export function NumberBox({ value, held, onChange, onFocus, onBlur, inputMode = 'numeric', ...input }: InputProps & { value: number | null | undefined; held: (text: string, from: number | undefined) => number | undefined; onChange: (value: number) => void }) {
  const [typing, setTyping] = React.useState<{ text: string; from: number | undefined } | null>(null);
  const shown = value == null || Number.isNaN(value) ? '' : String(value);
  return (
    <Input
      {...input}
      inputMode={inputMode}
      value={typing ? typing.text : shown}
      onFocus={(e) => {
        setTyping({ text: shown, from: shown === '' ? undefined : (value ?? undefined) });
        onFocus?.(e);
      }}
      onChange={(e) => {
        const from = typing ? typing.from : shown === '' ? undefined : (value ?? undefined);
        setTyping({ text: e.target.value, from });
        const next = held(e.target.value, from);
        if (next !== undefined) onChange(next);
      }}
      onBlur={(e) => {
        setTyping(null);
        onBlur?.(e);
      }}
    />
  );
}
