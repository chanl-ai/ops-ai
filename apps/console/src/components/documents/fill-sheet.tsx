'use client';

/**
 * Everything not filled in, as one form: a field for each missing value in the order of the document, saved together,
 * and under it a row for each place that is written on the page itself.
 */
import * as React from 'react';
import { CircleAlert } from 'lucide-react';

import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { ChatButton } from '@/components/shared/chat-button';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import type { WrittenRecord } from '@/lib/types/written';
import { exampleOf, unreadNote } from '@/lib/written/fact-save';

export type OpenItem = NonNullable<WrittenRecord['toFill']>['items'][number];
export interface FilledValue {
  name: string;
  value: string;
}

const NUMBERS = ['number', 'money', 'rate'];

/** The one button both frames show: how much is left, and the way into the form. */
export function ToFillButton({ count, onClick, small }: { count: number; onClick: (e: React.MouseEvent<HTMLButtonElement>) => void; /** In a title row. */ small?: boolean }) {
  const Press = small ? ChatButton : Button;
  return (
    // Yellow stands for what is missing, here and on the page.
    <Press variant="outline" className={small ? 'rounded-full border-warning/40 bg-warning/10 text-warning-text hover:bg-warning/20 hover:text-warning-text' : undefined} aria-label={`${count} left to fill in`} title="Left to fill in" onClick={onClick} data-testid="document-to-fill">
      {!small && <CircleAlert aria-hidden />}
      {/* One piece of text: apart, the button's own gap would stand between the number and the word. */}
      <span className="tabular-nums">
        {count}
        <span className={small ? undefined : 'hidden sm:inline'}> left</span>
      </span>
    </Press>
  );
}

/** What a row for a place on the page says. */
function placeWords(item: OpenItem): string {
  if (item.kind === 'note') return 'The note on page one';
  // In a table the bracket words ("item", "year") say nothing; the service names the table.
  if (item.table) return item.table;
  const words = (item.words ?? '').replace(/^\[|\]$/g, '');
  return item.kind === 'figures' ? `Figures: ${words}` : words;
}

interface FillSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  items: OpenItem[];
  info?: WrittenRecord['fieldInfo'];
  /** What the values hold now; one is held when its kind cannot read it. */
  held: Record<string, string>;
  /** How a picked date is written, as a header's date is. */
  writeDay: (day: Date) => string;
  /** Writes them all as one save. Null once written, else why not. */
  onSave: (values: FilledValue[]) => Promise<string | null>;
  onGo: (item: OpenItem) => void;
  /** The button it was opened from. */
  returnTo?: HTMLElement;
}

export function FillSheet({ open, onOpenChange, items, info, held, writeDay, onSave, onGo, returnTo }: FillSheetProps) {
  // What is typed stays while the form is shut, so closing it to look at the page loses nothing.
  const [typed, setTyped] = React.useState<Record<string, string>>({});
  const [saving, setSaving] = React.useState(false);
  const [problem, setProblem] = React.useState<string | null>(null);
  const save = React.useRef<HTMLButtonElement>(null);
  const going = React.useRef<OpenItem | null>(null);
  const facts = items.flatMap((i) => (i.kind === 'fact' && i.name ? [i.name] : []));
  const places = items.filter((i) => i.kind !== 'fact');
  const values = facts.flatMap((name) => {
    const given = typed[name]?.trim();
    if (!given) return [];
    const value = info?.[name]?.type === 'date' ? writeDay(new Date(`${given}T00:00`)) : given;
    return value === held[name] ? [] : [{ name, value }];
  });
  const set = (name: string, value: string) => setTyped((before) => ({ ...before, [name]: value }));
  const submit = async () => {
    setSaving(true);
    setProblem(null);
    const why = await onSave(values);
    setSaving(false);
    if (why) return setProblem(why);
    setTyped({});
    onOpenChange(false);
  };
  /** Enter goes on to the next field, as Tab does; on the last one it reaches Save. */
  const onward = (e: React.KeyboardEvent<HTMLFormElement>) => {
    if (e.key !== 'Enter' || !(e.target instanceof HTMLInputElement)) return;
    e.preventDefault();
    const fields = [...e.currentTarget.querySelectorAll<HTMLElement>('[data-fill]')];
    (fields[fields.indexOf(e.target) + 1] ?? save.current)?.focus();
  };
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        className="w-full gap-0 sm:max-w-md"
        data-testid="fill-sheet"
        onCloseAutoFocus={(e) => {
          // After the sheet has let go of the focus: to the place gone to, else back where it was opened from.
          e.preventDefault();
          const to = going.current;
          going.current = null;
          if (to) onGo(to);
          else if (returnTo?.isConnected) returnTo.focus();
        }}
      >
        <SheetHeader>
          <SheetTitle>Left to fill in</SheetTitle>
          <SheetDescription>Fill what you know. The rest stays marked.</SheetDescription>
        </SheetHeader>
        <form
          className="flex min-h-0 flex-1 flex-col"
          onKeyDown={onward}
          onSubmit={(e) => {
            e.preventDefault();
            if (values.length && !saving) void submit();
          }}
        >
          <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-4 pb-4">
            {facts.map((name) => {
              const fact = info?.[name];
              const kind = fact?.type ?? 'text';
              const choices = kind === 'boolean' ? ['Yes', 'No'] : kind === 'enum' ? (fact?.options ?? []) : null;
              const id = `fill-${name}`;
              return (
                <FormField key={name} id={id} label={fact?.label || name} hint={fact?.hint ?? undefined} error={fact?.unread ? unreadNote(kind) : undefined}>
                  {choices ? (
                    <Select value={typed[name] ?? ''} onValueChange={(next) => set(name, next)}>
                      <SelectTrigger id={id} className="w-full" data-fill data-testid={id}>
                        <SelectValue placeholder="Choose" />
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
                    <Input id={id} type={kind === 'date' ? 'date' : 'text'} inputMode={NUMBERS.includes(kind) ? 'decimal' : undefined} maxLength={500} placeholder={exampleOf(kind)} value={typed[name] ?? held[name] ?? ''} onChange={(e) => set(name, e.target.value)} data-fill data-testid={id} />
                  )}
                </FormField>
              );
            })}
            {places.length > 0 && (
              <div className="flex flex-col gap-1">
                <p className="text-sm font-medium">Written on the page</p>
                {places.map((item, i) => (
                  <Button
                    key={`${item.kind}-${item.pieceId ?? item.pieceIds?.join() ?? i}`}
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="justify-between gap-3"
                    onClick={() => {
                      going.current = item;
                      onOpenChange(false);
                    }}
                    data-testid="fill-go"
                  >
                    <span className="truncate">{placeWords(item)}</span>
                    <span className="text-muted-foreground">Go</span>
                  </Button>
                ))}
              </div>
            )}
          </div>
          <div className="flex flex-col gap-2 border-t p-4">
            {problem && (
              <p role="alert" className="text-sm text-destructive-text">
                {problem}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
                Close
              </Button>
              <LoadingButton ref={save} type="submit" isLoading={saving} loadingText="Saving…" disabled={!values.length} data-testid="fill-save">
                Save
              </LoadingButton>
            </div>
          </div>
        </form>
      </SheetContent>
    </Sheet>
  );
}
