'use client';

import * as React from 'react';

/** A popover opened from a menu item: it has no button of its own and hangs from the menu's. */
export interface MenuPanel {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  anchor: React.RefObject<HTMLButtonElement | null>;
}

/** Whether a popover is open: kept by the menu that opens it, else by the popover's own button. */
export function useMenuPanel(panel?: MenuPanel) {
  const [open, setOpen] = React.useState(false);
  return {
    open: panel?.open ?? open,
    setOpen: panel?.onOpenChange ?? setOpen,
    // Radix gives focus back to a trigger only. A press elsewhere has moved the focus already, and it stays there.
    onCloseAutoFocus: panel && ((e: Event) => {
      e.preventDefault();
      if (!document.activeElement || document.activeElement === document.body) panel.anchor.current?.focus();
    }),
  };
}
