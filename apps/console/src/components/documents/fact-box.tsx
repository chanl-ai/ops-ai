'use client';

import * as React from 'react';

import { Button } from '@/components/ui/button';
import { Calendar } from '@/components/ui/calendar';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Popover, PopoverAnchor, PopoverContent } from '@/components/ui/popover';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import type { WrittenRecord } from '@/lib/types/written';
import { exampleOf, unreadNote, type FactNotSaved } from '@/lib/written/fact-save';

export type FactKind = NonNullable<WrittenRecord['fieldInfo']>[string];

export interface FactBoxProps {
  name: string;
  /** What is known of the fact; absent for one the document only names. */
  info: FactKind | undefined;
  value: string;
  /** The fact on the page, which the box hangs from. */
  anchor: HTMLElement;
  /** How a picked date is written, as a header's date is. */
  writeDay: (day: Date) => string;
  saving: boolean;
  /** Writes the value over revision `seen`, or the one the box opened on. Null once saved. */
  onSave: (value: string, seen?: number) => Promise<FactNotSaved | null>;
  /** Takes what was written meanwhile. */
  onTheirs: () => void;
  /** `back` is false when the person clicked somewhere else. */
  onClose: () => void;
}

const NUMBERS = ['number', 'money', 'rate'];

/** Fills one fact where it stands: one input of its kind, and Enter saves. Emptied, its mark comes back. */
export function FactBox({ name, info, value, anchor, writeDay, saving, onSave, onTheirs, onClose }: FactBoxProps) {
  const [typed, setTyped] = React.useState(value);
  const [mine, setMine] = React.useState(value);
  const [problem, setProblem] = React.useState<FactNotSaved | null>(null);
  const save = async (next: string, seen?: number) => {
    setMine(next);
    setProblem(await onSave(next, seen));
  };
  const id = React.useId();
  const at = React.useRef(anchor);
  at.current = anchor;
  const kind = info?.type ?? 'text';
  const label = info?.label || name;
  const choices = kind === 'boolean' ? ['Yes', 'No'] : kind === 'enum' ? (info?.options ?? []) : null;
  const day = kind === 'date' && value && !Number.isNaN(Date.parse(value)) ? new Date(value) : undefined;
  return (
    <Popover open onOpenChange={(open) => !open && onClose()}>
      <PopoverAnchor virtualRef={at} />
      <PopoverContent align="start" collisionPadding={12} className="w-72 max-w-[calc(100vw-1.5rem)] p-3" aria-label={label} data-testid="fact-box">
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (typed.trim() !== value) void save(typed.trim());
          }}
        >
          <Label htmlFor={id}>{label}</Label>
          {info?.hint && <p className="text-xs text-muted-foreground">{info.hint}</p>}
          {kind === 'date' ? (
            <>
              {value && <p className="text-sm" data-testid="fact-box-now">{value}</p>}
              <Calendar id={id} mode="single" autoFocus defaultMonth={day} selected={day} onSelect={(picked) => picked && void save(writeDay(picked))} />
            </>
          ) : choices ? (
            <Select value={choices.includes(value) ? value : ''} onValueChange={(next) => void save(next)} disabled={saving}>
              <SelectTrigger id={id} className="w-full" data-testid="fact-box-choice">
                <SelectValue placeholder={value || 'Choose'} />
              </SelectTrigger>
              <SelectContent>
                {choices.map((choice) => (
                  <SelectItem key={choice} value={choice}>
                    {choice}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          ) : (
            <Input id={id} value={typed} placeholder={exampleOf(kind)} onChange={(e) => setTyped(e.target.value)} maxLength={500} inputMode={NUMBERS.includes(kind) ? 'decimal' : undefined} autoFocus data-testid="fact-box-value" />
          )}
          {info?.unread && value && !problem && (
            <p role="status" className="text-xs text-muted-foreground" data-testid="fact-box-unread">
              {unreadNote(kind)}
            </p>
          )}
          {problem && 'why' in problem && (
            <p role="alert" className="text-xs text-destructive" data-testid="fact-box-problem">
              {problem.why}
            </p>
          )}
          {problem && 'theirs' in problem && (
            <div role="alert" className="flex flex-col gap-2 text-xs" data-testid="fact-box-conflict">
              <p className="font-medium">Someone else changed this value too</p>
              <p className="break-words">Yours: {mine || 'No value'}</p>
              <p className="break-words">Theirs: {problem.theirs || 'No value'}</p>
              <div className="flex gap-2">
                <Button type="button" variant="outline" size="sm" disabled={saving} onClick={() => void save(mine, problem.seen)} data-testid="fact-box-mine">
                  Keep mine
                </Button>
                <Button type="button" variant="outline" size="sm" disabled={saving} onClick={onTheirs} data-testid="fact-box-theirs">
                  Use theirs
                </Button>
              </div>
            </div>
          )}
          <div className="flex justify-end gap-2">
            {(kind === 'date' || choices) && value ? (
              <Button type="button" variant="outline" size="sm" disabled={saving} onClick={() => void save('')} data-testid="fact-box-clear">
                Clear
              </Button>
            ) : null}
            {kind !== 'date' && !choices && !(problem && 'theirs' in problem) && (
              <Button type="submit" size="sm" disabled={saving || typed.trim() === value} data-testid="fact-box-save">
                Save
              </Button>
            )}
          </div>
        </form>
      </PopoverContent>
    </Popover>
  );
}
