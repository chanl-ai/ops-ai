'use client';

/** How the header or footer being typed in draws its picture: as the sheet does, with corners once it is chosen. */
import * as React from 'react';
import { NodeViewWrapper, ReactNodeViewRenderer, type ReactNodeViewProps } from '@tiptap/react';

import { draggedMm, fitZoneWidth, zonePictureStyle } from '@/lib/written/zone-picture';
import type { Side } from '@/lib/written/picture-size';
import { cn } from '@/lib/utils';

import { CornerHandles, type Grip } from './corner-handles';

/** What the box around it allows, in millimetres, and the place it stands in. */
export interface PictureRoom {
  textMm: number;
  tallMm: number;
  /** The widest a picture of this shape is still drawn larger. */
  placeMm: (shape: number) => number;
}
export const ZoneRoom = React.createContext<PictureRoom>({ textMm: 160, tallMm: 99, placeMm: () => Infinity });
export const ZoneSide = React.createContext<Side>('left');

const STEP_MM = 1;

/** A css string such as `width:94px;max-height:40px` as the object React takes. */
const styleOf = (css: string) => Object.fromEntries(css.split(';').map((rule) => rule.split(':')).map(([name, value]) => [name.replace(/-(\w)/g, (_, c: string) => c.toUpperCase()), value])) as React.CSSProperties;

function ZonePictureView({ node, editor, selected, getPos }: ReactNodeViewProps) {
  const { alt, widthMm, src } = node.attrs as { alt: string; widthMm: number; src: string };
  const room = React.useContext(ZoneRoom);
  const align = React.useContext(ZoneSide);
  const image = React.useRef<HTMLImageElement>(null);
  const [dragged, setDragged] = React.useState<number | null>(null);

  // The sheet may be drawn scaled down: what the picture takes on screen over what it takes on the page says by how much.
  const grip = (): Grip => {
    const picture = image.current!;
    const scale = picture.getBoundingClientRect().width / picture.offsetWidth || 1;
    const shape = picture.naturalHeight / picture.naturalWidth || 1;
    const limits = { textMm: room.textMm, tallMm: room.tallMm, placeMm: room.placeMm(shape), shape };
    // From what is drawn: a narrow third holds a wide picture in.
    const mm = fitZoneWidth(Math.min(widthMm, (picture.offsetWidth * 25.4) / 96), limits);
    return {
      dragged: (moved, corner) => fitZoneWidth(draggedMm({ mm, moved, scale, corner, align }), limits),
      stepped: (by) => fitZoneWidth(mm + by * STEP_MM, limits),
    };
  };

  // One attribute is set, not the node replaced, so the picture stays chosen and keeps its corners.
  const resize = (next: number) => {
    const at = getPos();
    if (at !== undefined) editor.view.dispatch(editor.state.tr.setNodeAttribute(at, 'widthMm', next));
  };

  // An inline picture is not chosen by the editor's own click handling, and only a chosen one has corners.
  const choose = () => {
    const at = getPos();
    if (at !== undefined) editor.chain().focus().setNodeSelection(at).run();
  };

  return (
    <NodeViewWrapper as="span" className={cn('relative inline-block max-w-full align-bottom', selected && 'ring-2 ring-ring')} data-testid="zone-picture">
      {src ? (
        // eslint-disable-next-line @next/next/no-img-element -- a stored file held in memory
        <img ref={image} src={src} alt={alt} draggable={false} onClick={choose} className="block"style={styleOf(zonePictureStyle(dragged ?? widthMm, align, 'var(--zone-picture-tall, 40px)'))} />
      ) : (
        <span className="rounded bg-muted px-1">{alt || 'Picture'}</span>
      )}
      {src && selected && <CornerHandles align={align} width={widthMm} dragged={dragged} onDrag={setDragged} grip={grip} onWidth={resize} />}
      {dragged !== null && (
        <span role="status" className="absolute top-full left-0 z-10 rounded-md bg-popover px-2 py-1 text-xs whitespace-nowrap text-popover-foreground tabular-nums shadow-md" data-testid="picture-resize-size">
          {dragged} mm wide
        </span>
      )}
    </NodeViewWrapper>
  );
}

export const zonePictureView = ReactNodeViewRenderer(ZonePictureView, { as: 'span' });
