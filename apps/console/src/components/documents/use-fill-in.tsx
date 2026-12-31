'use client';

/** Filling a document's or a deck's facts: one where it stands, or everything still open as one form. */
import * as React from 'react';

import { useSetFact } from '@/hooks/written-queries';
import type { WrittenItem } from '@/lib/types/written';
import { factNotSaved } from '@/lib/written/fact-save';
import { factsOf } from '@/lib/written/facts';
import { savedDay } from '@/lib/written/zones';

import { FactBox } from './fact-box';
import { FillSheet, type FilledValue, type OpenItem } from './fill-sheet';
import { useFactChanged, useValuesFilled } from './use-fact-changed';

/** `item` is the newest one read; `save` stores what is typed, which goes first: it may be the words that name a fact. */
export function useFillIn(item: WrittenItem, save: () => Promise<boolean>) {
  const setFact = useSetFact(item.id);
  const facts = factsOf(item);
  const factChanged = useFactChanged(setFact, save);
  const valuesFilled = useValuesFilled(setFact, save);
  // `seen` is the revision the form was opened at, which a save is judged against.
  const [form, setForm] = React.useState<{ open: boolean; seen: number; from?: HTMLElement }>({ open: false, seen: 0 });
  // The fact whose box is open: the revision the person saw it at, and, after a clash, the value written meanwhile,
  // which keeping mine replaces.
  const [held, setHeld] = React.useState<{ of: object; seen: number; was?: string } | null>(null);
  const writeDay = (day: Date) => savedDay(day.toISOString(), item.page?.size ?? 'A4');

  const fillAll = async (values: FilledValue[]) => {
    await save();
    const before = facts.values;
    try {
      const read = await setFact.setMany({ values, seen: form.seen });
      valuesFilled(values.map(({ name }) => ({ name, from: read.fields?.[name] ?? '', to: before[name] ?? '' })));
      // One its kind cannot read is kept, and the form stays to say so.
      const unread = values.find(({ name }) => read.fieldInfo?.[name]?.unread);
      if (!unread) return null;
      setForm((was) => ({ ...was, seen: read.revision }));
      return `${read.fieldInfo?.[unread.name]?.label || unread.name} is not read as it is. It is kept as typed.`;
    } catch (e) {
      const not = factNotSaved(e, values[0].name);
      if ('why' in not) return not.why;
      // Read again, so a value filled meanwhile shows as filled and the next Save is judged against what is there.
      const now = await setFact.read();
      setForm((was) => ({ ...was, seen: now.revision }));
      return 'Someone else changed a value meanwhile. Look, then Save again.';
    }
  };

  /** The box of one fact, under `anchor`. `of` is the opening it belongs to: a new one starts from the newest revision. */
  const box = ({ name, anchor, of, seen, onClose }: { name: string; anchor: HTMLElement; of: object; seen: number; onClose: () => void }) => {
    const at = held?.of === of ? held : { of, seen, was: undefined };
    return (
      <FactBox
        key={name}
        name={name}
        info={item.fieldInfo?.[name]}
        value={facts.values[name] ?? ''}
        anchor={anchor}
        writeDay={writeDay}
        saving={setFact.saving}
        onClose={onClose}
        onTheirs={() => void setFact.read().finally(onClose)}
        onSave={async (value, over = at.seen) => {
          await save();
          const before = at.was ?? facts.values[name] ?? '';
          try {
            const read = await setFact.set({ name, value, seen: over });
            factChanged(name, read.fields?.[name] ?? '', before);
            // One its kind cannot read stays open, with the note.
            if (!read.fieldInfo?.[name]?.unread) onClose();
            else setHeld({ of, seen: read.revision });
            return null;
          } catch (e) {
            const not = factNotSaved(e, name);
            if ('theirs' in not) setHeld({ ...at, was: not.theirs });
            return not;
          }
        }}
      />
    );
  };

  return {
    setFact,
    facts,
    box,
    openForm: (from?: HTMLElement) => setForm({ open: true, seen: item.revision, from }),
    form: (onGo: (item: OpenItem) => void) => (
      <FillSheet open={form.open} onOpenChange={(open) => setForm((was) => ({ ...was, open }))} returnTo={form.from} items={item.toFill?.items ?? []} info={item.fieldInfo} held={facts.values} writeDay={writeDay} onSave={fillAll} onGo={onGo} />
    ),
  };
}
