'use client';

/** A notice that stays until closed and offers to take back what was just done, while there is no version list. */
import * as React from 'react';
import { toast } from 'sonner';

export function useUndoNotice() {
  const shown = React.useRef(new Set<string>());
  // The offer goes with the document it was for.
  React.useEffect(() => {
    const ids = shown.current;
    return () => ids.forEach((id) => toast.dismiss(id));
  }, []);
  /** Marks a notice as this document's, so that leaving closes it. */
  const own = (id: string) => (shown.current.add(id), id);
  return {
    own,
    /** One `id` holds one offer: a newer one takes its place. A `brief` one leaves after the usual time. */
    show: (id: string, said: string, onUndo: () => void, { brief = false } = {}) => {
      toast(said, { id: own(id), duration: brief ? undefined : Infinity, closeButton: true, action: { label: 'Undo', onClick: onUndo } });
    },
    drop: (id: string) => shown.current.has(id) && toast.dismiss(id),
  };
}
