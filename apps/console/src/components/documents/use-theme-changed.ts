'use client';

/** The notice after a document's theme is changed. Its Undo leaves a theme changed since alone. */
import { toast } from 'sonner';

import type { ThemeChange, WrittenRecord } from '@/lib/types/written';
import { themeNotSaved, undoTheme } from '@/lib/written/theme-form';

import { useUndoNotice } from './use-undo-notice';

interface ThemeCalls {
  read: () => Promise<Pick<WrittenRecord, 'revision' | 'theme'>>;
  set: (input: { theme: ThemeChange | null; seen: number }) => Promise<unknown>;
}

export function useThemeChanged({ read, set }: ThemeCalls, id: string) {
  const notice = useUndoNotice();
  const shown = `written-theme-${id}`;
  // What follows an Undo has its own id: the click closes the notice, and one under the same id would close with it.
  const after = `${shown}-after-undo`;

  const since = 'The theme was changed since, so nothing was undone.';

  const undo = async (change: { saved: NonNullable<WrittenRecord['theme']> | null; back: ThemeChange | null }) => {
    try {
      const done = await undoTheme({ read, write: (theme, seen) => set({ theme, seen }) }, change);
      if (!done) toast.error(since, { id: notice.own(after) });
    } catch (error) {
      // Changed between the read and the write: there is no "Save" here to press again.
      const { why, seen } = themeNotSaved(error);
      toast.error(seen === undefined ? why : since, { id: notice.own(after) });
    }
  };

  /** `saved` is what the document holds now, `back` what Undo sends. */
  return (saved: NonNullable<WrittenRecord['theme']> | null, back: ThemeChange | null) => {
    notice.drop(after);
    notice.show(shown, 'Theme changed', () => void undo({ saved, back }));
  };
}
