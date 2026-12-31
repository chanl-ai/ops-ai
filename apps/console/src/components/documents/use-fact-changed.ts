'use client';

/** The notice after a fact's value is changed. Its Undo asks where someone else has changed the value since. */
import { toast } from 'sonner';

import { plural } from '@/lib/format';
import { factNotSaved, undoFact } from '@/lib/written/fact-save';

import { useUndoNotice } from './use-undo-notice';

interface FactCalls {
  read: () => Promise<{ revision: number; fields?: Record<string, string> }>;
  set: (input: { name: string; value: string; seen: number }) => Promise<unknown>;
}

export function useFactChanged({ read, set }: FactCalls, save: () => Promise<unknown>) {
  const notice = useUndoNotice();
  const idOf = (name: string) => `written-fact-${name}`;
  // What follows an Undo has its own id: the click closes the notice, and one under the same id would close with it.
  const afterId = (name: string) => `${idOf(name)}-after-undo`;

  const ask = (name: string, mine: string, { theirs, seen }: { theirs: string; seen: number }) =>
    toast('Someone else changed this value too', {
      id: notice.own(afterId(name)),
      closeButton: true,
      duration: Infinity,
      description: `Yours: ${mine || 'No value'} · Theirs: ${theirs || 'No value'}`,
      action: { label: 'Keep mine', onClick: () => void set({ name, value: mine, seen }).catch((error) => failed(name, mine, error)) },
      // The newest value is already on the page.
      cancel: { label: 'Use theirs', onClick: () => {} },
    });

  const failed = (name: string, mine: string, error: unknown) => {
    const why = factNotSaved(error, name);
    if ('why' in why) toast.error(why.why, { id: notice.own(afterId(name)) });
    else ask(name, mine, why);
  };

  const undo = async (name: string, from: string, to: string) => {
    try {
      // What was just typed goes first.
      await save();
      const theirs = await undoFact({ read, write: (value, seen) => set({ name, value, seen }) }, { name, from, to });
      if (theirs) ask(name, to, theirs);
    } catch (error) {
      failed(name, to, error);
    }
  };

  /** `from` is what the fact holds now, `to` what it held before. */
  return (name: string, from: string, to: string) => {
    notice.drop(afterId(name));
    if (from !== to) notice.show(idOf(name), 'Value changed', () => void undo(name, from, to), { brief: true });
  };
}

/** A value saved with others: what it holds now, and what it held before. */
export interface Filled {
  name: string;
  from: string;
  to: string;
}

/** The notice after several values are saved as one. Its Undo takes them back as one, and keeps any written since. */
export function useValuesFilled({ read, setMany }: { read: FactCalls['read']; setMany: (input: { values: { name: string; value: string }[]; seen: number }) => Promise<unknown> }, save: () => Promise<unknown>) {
  const notice = useUndoNotice();
  const id = 'written-values';
  const after = `${id}-after-undo`;
  const undo = async (filled: Filled[]) => {
    try {
      // What was just typed goes first.
      await save();
      const now = await read();
      const back = filled.filter((v) => (now.fields?.[v.name] ?? '') === v.from);
      if (back.length) await setMany({ values: back.map((v) => ({ name: v.name, value: v.to })), seen: now.revision });
      if (back.length < filled.length) toast('Values changed since are kept', { id: notice.own(after), closeButton: true });
    } catch (error) {
      const why = factNotSaved(error, filled[0].name);
      toast.error('why' in why ? why.why : 'The document changed meanwhile. Choose Undo again.', { id: notice.own(after), action: { label: 'Undo', onClick: () => void undo(filled) } });
    }
  };
  return (filled: Filled[]) => {
    notice.drop(after);
    const changed = filled.filter((v) => v.from !== v.to);
    // It covers the page's lower corner, and the version list takes the save back later too.
    if (changed.length) notice.show(id, `${plural(changed.length, 'value')} filled in`, () => void undo(changed), { brief: true });
  };
}
