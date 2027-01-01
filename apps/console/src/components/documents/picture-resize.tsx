'use client';

/** A picture in the text as the Word file sizes it, a share of the text's width, resized by its corners or its menu. */
import * as React from 'react';
import { SlidersHorizontal } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { draggedWidth, fitWidth, PICTURE_SIZES, type Side } from '@/lib/written/picture-size';
import { cn } from '@/lib/utils';

import { CornerHandles, type Grip } from './corner-handles';

const PLACE = { left: 'mr-auto', center: 'mx-auto', right: 'ml-auto' };
const SIDES: { id: Side; label: string }[] = [
  { id: 'left', label: 'Left' },
  { id: 'center', label: 'Centre' },
  { id: 'right', label: 'Right' },
];
const STEP = 5;

export function PictureMenu({ width, align, onChange }: { width: number | undefined; align: Side; onChange: (change: { width?: number; align?: Side }) => void }) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="outline" size="sm" aria-label="Picture options" data-testid="picture-options">
          <SlidersHorizontal aria-hidden /> Options
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>{width ? `Size, ${width}% of the text` : 'Size'}</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={PICTURE_SIZES.find((s) => s.width === width)?.id ?? ''} onValueChange={(id) => onChange({ width: PICTURE_SIZES.find((s) => s.id === id)!.width })}>
          {PICTURE_SIZES.map((size) => (
            <DropdownMenuRadioItem key={size.id} value={size.id} data-testid={`picture-size-${size.id}`}>
              {size.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuLabel>Position</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={align} onValueChange={(side) => onChange({ align: side as Side })}>
          {SIDES.map((side) => (
            <DropdownMenuRadioItem key={side.id} value={side.id} data-testid={`picture-side-${side.id}`}>
              {side.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function ResizablePicture({ src, alt, width, align, handles, onWidth, onError }: { src: string; alt: string; width: number | undefined; align: Side; /** The picture is chosen and may be changed. */ handles: boolean; onWidth: (width: number) => void; onError: () => void }) {
  const frame = React.useRef<HTMLDivElement>(null);
  const image = React.useRef<HTMLImageElement>(null);
  const [dragged, setDragged] = React.useState<number | null>(null);
  const shown = dragged ?? width;

  // Screen pixels throughout, so a sheet drawn scaled down still has its corner under the pointer.
  const grip = (): Grip => {
    const picture = image.current!.getBoundingClientRect();
    const column = frame.current!.parentElement!.getBoundingClientRect().width;
    const shape = picture.height / picture.width;
    return {
      dragged: (moved, corner) => draggedWidth({ width: picture.width, moved, corner, align, column, shape }),
      stepped: (by) => fitWidth((picture.width * 100) / column + by * STEP, shape),
    };
  };

  return (
    <div ref={frame} className={cn('relative max-w-full', PLACE[align], !shown && 'w-fit')} style={shown ? { width: `${shown}%` } : undefined}>
      {/* eslint-disable-next-line @next/next/no-img-element -- a stored file held in memory */}
      <img ref={image} src={src} alt={alt} draggable={false} className={cn('block h-auto max-w-full rounded-md', shown ? 'w-full' : 'max-h-[70vh]')} onError={onError} data-testid="document-picture-image" />
      {handles && <CornerHandles align={align} width={width} dragged={dragged} onDrag={setDragged} grip={grip} onWidth={onWidth} />}
      {dragged !== null && (
        <span role="status" className="absolute bottom-2 left-2 rounded-md bg-popover px-2 py-1 text-xs text-popover-foreground tabular-nums shadow-md" data-testid="picture-resize-size">
          {dragged}% of the text
        </span>
      )}
    </div>
  );
}
