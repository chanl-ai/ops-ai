'use client';

import * as React from 'react';

import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { cn } from '@/lib/utils';

/** Long enough that a pointer crossing the marker on its way elsewhere opens nothing, short enough to feel direct. */
const HOVER_DELAY_MS = 120;

/**
 * A small marker whose popup previews on mouse hover and on keyboard focus, and pins open on a click, Enter or tap
 * (focus then moves into the popup so its buttons are reachable; Escape or a click away closes it and focus returns to
 * the marker). Touch has no hover, so a tap is the pin. The popup keeps 8px clear of the viewport edge and narrows to
 * fit a phone, so it is never cut off. `trigger` is the one focusable element that carries the marker.
 */
export function HoverPopover({
  trigger,
  children,
  className,
  align = 'start',
}: {
  trigger: React.ReactElement;
  children: React.ReactNode;
  className?: string;
  align?: 'start' | 'center' | 'end';
}) {
  const [open, setOpen] = React.useState(false);
  const pinned = React.useRef(false);
  // Focus goes back to the marker only when a pinned popup closes; a preview closing must not take it from where the person is typing.
  const returnFocus = React.useRef(false);
  // The focus Radix hands back to the marker when a pinned popup closes is not a new reason to preview it again.
  const restoring = React.useRef(false);
  const timer = React.useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const content = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    return () => clearTimeout(timer.current);
  }, []);
  const later = (next: boolean) => {
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setOpen(next), HOVER_DELAY_MS);
  };
  const leave = () => {
    if (!pinned.current) later(false);
  };

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        clearTimeout(timer.current);
        if (!next) returnFocus.current = pinned.current;
        pinned.current = next;
        setOpen(next);
      }}
    >
      <PopoverTrigger
        asChild
        onPointerEnter={(e) => e.pointerType === 'mouse' && later(true)}
        onPointerLeave={(e) => e.pointerType === 'mouse' && leave()}
        // Only the keyboard's focus previews: a mouse press focuses the marker too, and the click that follows would then close it.
        onFocus={(e) => {
          if (restoring.current || !e.currentTarget.matches(':focus-visible')) return;
          clearTimeout(timer.current);
          setOpen(true);
        }}
        onBlur={(e) => {
          if (!content.current?.contains(e.relatedTarget as Node | null)) leave();
        }}
        onClick={(e) => {
          clearTimeout(timer.current);
          if (!open || pinned.current) return;
          // Already showing as a preview: the click keeps it and hands the keyboard to it, instead of toggling it shut.
          e.preventDefault();
          pinned.current = true;
          requestAnimationFrame(() => (content.current?.querySelector<HTMLElement>('a[href], button') ?? content.current)?.focus());
        }}
      >
        {trigger}
      </PopoverTrigger>
      <PopoverContent
        ref={content}
        align={align}
        collisionPadding={8}
        className={cn('max-w-(--radix-popover-content-available-width)', className)}
        onPointerEnter={() => clearTimeout(timer.current)}
        onPointerLeave={leave}
        onOpenAutoFocus={(e) => {
          if (!pinned.current) e.preventDefault();
        }}
        onCloseAutoFocus={(e) => {
          if (returnFocus.current) {
            restoring.current = true;
            setTimeout(() => (restoring.current = false), 0);
          } else e.preventDefault();
          returnFocus.current = false;
        }}
      >
        {children}
      </PopoverContent>
    </Popover>
  );
}
