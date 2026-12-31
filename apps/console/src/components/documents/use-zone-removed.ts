'use client';

/** The notice after a header or footer is removed. */
import type { Zone } from '@/lib/types/written';
import type { ZoneName } from '@/lib/written/zones';

import { useUndoNotice } from './use-undo-notice';

const idOf = (name: ZoneName) => `written-zone-removed-${name}`;

export function useZoneRemoved(putBack: (name: ZoneName, before: Zone) => void) {
  const notice = useUndoNotice();
  return {
    removed: (name: ZoneName, title: string, before: Zone, onUndo: () => void) => notice.show(idOf(name), `${title} removed`, () => (onUndo(), putBack(name, before))),
    /** Something new was typed there, which Undo would replace. */
    typed: (name: ZoneName) => notice.drop(idOf(name)),
  };
}
