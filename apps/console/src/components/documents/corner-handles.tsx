'use client';

/**
 * A handle at each corner of a chosen picture that moves. The picture's owner draws the width a drag passes through and
 * stores it once, when the drag ends; what a width means (a share of the text, millimetres) is the owner's too.
 */
import * as React from 'react';

import type { Side } from '@/lib/written/picture-size';
import { cn } from '@/lib/utils';

/** The corners that move: the side a picture is held against stays where it is. */
const CORNERS: Record<Side, ('left' | 'right')[]> = { left: ['right'], center: ['left', 'right'], right: ['left'] };

/** The picture as it stands on screen when a drag or a key starts. */
export interface Grip {
  /** The width after the corner has gone `moved` screen pixels to the right. */
  dragged: (moved: number, corner: 'left' | 'right') => number;
  /** The width one arrow key wider or narrower. */
  stepped: (by: 1 | -1) => number;
}

export function CornerHandles({ align, width, dragged, onDrag, grip, onWidth }: { align: Side; width: number | undefined; /** The width the running drag is at. */ dragged: number | null; onDrag: (width: number | null) => void; grip: () => Grip; onWidth: (width: number) => void }) {
  // `back`: what had the keyboard before the press, the text as a rule.
  const drag = React.useRef<{ x: number; grip: Grip; back: Element | null } | null>(null);
  const end = (keep: boolean) => {
    drag.current = null;
    if (keep && dragged !== null && dragged !== width) onWidth(dragged);
    onDrag(null);
  };
  return CORNERS[align].flatMap((corner) =>
    (['top', 'bottom'] as const).map((edge) => (
      <button
        key={`${edge}-${corner}`}
        type="button"
        aria-label={`Resize picture, ${edge} ${corner} corner. Left and right arrow keys change its width.`}
        // A finger's target is larger than the square drawn.
        className={cn('absolute flex size-6 touch-none items-center justify-center rounded-sm outline-hidden focus-visible:ring-2 focus-visible:ring-ring pointer-coarse:size-11', edge === 'top' ? 'top-0 -translate-y-1/2' : 'bottom-0 translate-y-1/2', corner === 'left' ? 'left-0 -translate-x-1/2' : 'right-0 translate-x-1/2', (edge === 'top') === (corner === 'left') ? 'cursor-nwse-resize' : 'cursor-nesw-resize')}
        data-testid={`picture-resize-${edge}-${corner}`}
        onPointerDown={(e) => {
          if (e.button !== 0) return;
          // The editor would take this as a click in the text.
          e.preventDefault();
          e.stopPropagation();
          const back = document.activeElement;
          // The handle has the keyboard while dragging, so that Escape reaches it.
          e.currentTarget.focus();
          e.currentTarget.setPointerCapture(e.pointerId);
          drag.current = { x: e.clientX, grip: grip(), back };
        }}
        onPointerMove={(e) => {
          const from = drag.current;
          if (from) onDrag(from.grip.dragged(e.clientX - from.x, corner));
        }}
        onPointerUp={(e) => {
          const back = drag.current?.back;
          end(true);
          // A finger has no keys to steer with, and the focus outline would stay on the corner. A mouse gives the
          // keyboard back, so that Undo straight after reaches the text.
          if (e.pointerType === 'touch') e.currentTarget.blur();
          else if (back instanceof HTMLElement && back !== document.body) back.focus({ preventScroll: true });
        }}
        onPointerCancel={() => end(false)}
        onKeyDown={(e) => {
          if (e.key === 'Escape' && drag.current) {
            // Ends the drag only: a header or footer around the picture stays open.
            e.preventDefault();
            e.stopPropagation();
            return end(false);
          }
          if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
          e.preventDefault();
          e.stopPropagation();
          const next = grip().stepped(e.key === 'ArrowRight' ? 1 : -1);
          if (next !== width) onWidth(next);
        }}
      >
        <span className="size-2.5 rounded-xs border border-ring bg-background" aria-hidden />
      </button>
    )),
  );
}
