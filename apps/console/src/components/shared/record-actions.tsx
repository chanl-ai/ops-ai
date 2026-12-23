'use client';

import type { ReactNode } from 'react';

import { LoadingButton } from '@/components/shared/loading-button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { comboLabel, useShortcut } from '@/hooks/use-shortcut';

export const SAVE_COMBO = 'mod+s';

/**
 * The header actions of a record's edit page, in the one order every such page uses: save state, Save, Test, the
 * primary action, the overflow menu. Pass them to `PageLayout`'s `actions`; a page cannot reorder them. Save also
 * answers Cmd/Ctrl+S, listed in the command menu. `primary` is the only filled button; the others are outlines.
 */
export function RecordActions({
  status,
  save,
  test,
  primary,
  menu,
  compact = false,
}: {
  /** The page's SaveState (or null when the person cannot edit). */
  status?: ReactNode;
  /** `hidden` leaves the button out while the save state offers Retry, which does the same; Cmd/Ctrl+S still answers. */
  save?: { onSave: () => void; disabled?: boolean; saving?: boolean; hidden?: boolean; testId?: string };
  test?: ReactNode;
  primary?: ReactNode;
  menu?: ReactNode;
  /** For PageLayout's compact header: Save is the small size, and on a phone it leaves the row for the page's `menu`. */
  compact?: boolean;
}) {
  useShortcut({ id: 'save', label: 'Save', combo: SAVE_COMBO, run: () => save && !save.disabled && !save.saving && save.onSave() }, !!save);
  return (
    <>
      {status}
      {save && !save.hidden && (
        <Tooltip>
          <TooltipTrigger asChild>
            <span className={compact ? 'max-sm:hidden' : undefined}>
              <LoadingButton type="button" variant="outline" size={compact ? 'sm' : undefined} isLoading={!!save.saving} disabled={save.disabled} onClick={save.onSave} data-testid={save.testId ?? 'record-save'}>
                Save
              </LoadingButton>
            </span>
          </TooltipTrigger>
          <TooltipContent>
            Save <kbd className="ml-1 font-mono text-xs">{comboLabel(SAVE_COMBO)}</kbd>
          </TooltipContent>
        </Tooltip>
      )}
      {test}
      {primary}
      {menu}
    </>
  );
}

