'use client';

import * as React from 'react';

import { useWide } from '@/hooks/use-wide';
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from '@/components/ui/resizable';

const KEY = 'ops.split.';

/**
 * Two columns with a drag handle, a minimum on each side and a remembered split (this browser only; the page works
 * when storage is unavailable).
 */
export function SplitView({
  id,
  left,
  right,
  leftMin = '25',
  rightMin = '25',
  defaultLeft = 50,
  bare,
  fill,
  rightFirstWhenStacked,
}: {
  id: string;
  left: React.ReactNode;
  /** With `fill` it may be absent: the left side then has the whole width, and keeps its state when the right opens. */
  right?: React.ReactNode;
  leftMin?: string;
  rightMin?: string;
  defaultLeft?: number;
  /** Page columns: no border or padding, panels as tall as their content; the preview keeps its own sticky. */
  bare?: boolean;
  /** Fills its flex parent with no border or padding; each side lays out and scrolls its own content, at any width. */
  fill?: boolean;
  /** Stacked on a narrow screen, the right column comes first: a record's main content before its side rail. */
  rightFirstWhenStacked?: boolean;
}) {
  const [layout, setLayout] = React.useState<{ [k: string]: number } | undefined>();
  const [ready, setReady] = React.useState(false);
  const wide = useWide();
  React.useEffect(() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(KEY + id) ?? 'null');
      if (saved && typeof saved.left === 'number' && typeof saved.right === 'number') setLayout(saved);
    } catch {
      // No storage or an unreadable value: the default split applies.
    }
    setReady(true);
  }, [id]);
  if (!ready) return null;
  // Below the large breakpoint a side-by-side split has no room, so the columns stack.
  if (!wide && !fill)
    return rightFirstWhenStacked ? (
      <div className="flex flex-col gap-4">
        {right}
        {left}
      </div>
    ) : (
      <div className="flex flex-col gap-4">
        {left}
        {right}
      </div>
    );
  return (
    <ResizablePanelGroup
      orientation="horizontal"
      defaultLayout={fill && !right ? undefined : (layout ?? { left: defaultLeft, right: 100 - defaultLeft })}
      onLayoutChanged={(l) => {
        // One side alone is not a split to remember.
        if (!right || !l.right) return;
        if (fill) setLayout(l);
        try {
          window.localStorage.setItem(KEY + id, JSON.stringify(l));
        } catch {
          // Not remembered.
        }
      }}
      className={fill ? 'min-h-0 flex-1' : bare ? 'h-auto' : 'min-h-96 rounded-lg border bg-card'}
      // Page columns are not clipped, so a sticky panel in one of them sticks to the page's scroll.
      style={bare ? { overflow: 'visible' } : undefined}
    >
      <ResizablePanel id="left" minSize={`${leftMin}%`} style={bare ? { overflow: 'visible' } : undefined}>
        <div className={fill ? 'flex h-full min-h-0 flex-col' : bare ? 'h-full pr-3' : 'h-full overflow-auto p-4'}>{left}</div>
      </ResizablePanel>
      {right && (
        <>
          <ResizableHandle withHandle className={bare ? 'self-stretch' : undefined} />
          <ResizablePanel id="right" defaultSize={fill ? `${layout?.right ?? 100 - defaultLeft}%` : undefined} minSize={`${rightMin}%`} style={bare ? { overflow: 'visible' } : undefined}>
            <div className={fill ? 'flex h-full min-h-0 flex-col' : bare ? 'h-full pl-3' : 'h-full overflow-auto p-4'}>{right}</div>
          </ResizablePanel>
        </>
      )}
    </ResizablePanelGroup>
  );
}
