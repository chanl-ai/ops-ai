'use client';

/** How the editor draws a chart and a picture, each with its Edit button while the document can be changed. */
import * as React from 'react';
import { NodeViewWrapper, ReactNodeViewRenderer, useEditorState, type ReactNodeViewProps } from '@tiptap/react';
import { ImageOff, Pencil } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { useFilePreviewUrl } from '@/hooks/extraction-queries';
import { cn } from '@/lib/utils';
import { chartOnly, type ChartData } from '@/lib/written/chart-data';
import { settingsOf } from '@/lib/written/drawn';
import { sized, type Side } from '@/lib/written/picture-size';
import type { BlockViews } from '@/lib/written/schema';

import { ChartMenu, TargetFields } from './chart-controls';
import { ChartDialog } from './chart-dialog';
import { ChartDrawing } from './chart-drawing';
import { PictureDialog } from './picture-dialog';
import { PictureMenu, ResizablePicture } from './picture-resize';

/** Marks the button Enter presses while the block is selected. */
export const EDIT_BLOCK = 'data-edit-block';

export function BlockFrame({ editor, selected, label, onEdit, tools, toolsClass, children }: Pick<ReactNodeViewProps, 'editor' | 'selected'> & { label: string; onEdit: () => void; /** More buttons beside Edit. */ tools?: React.ReactNode; toolsClass?: string; children: React.ReactNode }) {
  const editable = useEditorState({ editor, selector: ({ editor: e }) => e.isEditable });
  return (
    <NodeViewWrapper as="figure" contentEditable={false} className={cn('group relative my-3 rounded-md', selected && editable && 'ring-2 ring-ring')}>
      {/* One box, which the sheets move to the next page whole (lib/written/pages.ts). */}
      <div data-sheet-box>{children}</div>
      {editable && (
        <div data-block-tools="" className={cn('absolute top-2 right-2 flex gap-2 opacity-0 transition-opacity group-focus-within:opacity-100 group-hover:opacity-100 has-data-[state=open]:opacity-100 pointer-coarse:opacity-100', toolsClass)}>
          {tools}
          <Button type="button" variant="outline" size="sm" aria-label={label} onClick={onEdit} {...{ [EDIT_BLOCK]: '' }}>
            <Pencil aria-hidden /> Edit
          </Button>
        </div>
      )}
    </NodeViewWrapper>
  );
}

function ChartView({ node, editor, selected, updateAttributes, getPos }: ReactNodeViewProps) {
  const [editing, setEditing] = React.useState(false);
  const chart = node.attrs.data as ChartData | null;
  const editable = useEditorState({ editor, selector: ({ editor: e }) => e.isEditable });
  // Gone for a moment when the chart is deleted out of its block, before the block follows it.
  if (!chart) return <NodeViewWrapper />;
  const change = (next: Partial<ChartData>) => updateAttributes({ data: chartOnly({ ...chart, ...next }) });
  /** A click on the drawing selects the chart with its lines, so it can be moved, copied or deleted. */
  const select = () => {
    const at = getPos();
    if (editable && at !== undefined) editor.chain().setNodeSelection(editor.state.doc.resolve(at).before()).focus().run();
  };
  return (
    <BlockFrame editor={editor} selected={selected} label="Edit chart" onEdit={() => setEditing(true)} tools={<ChartMenu attrs={chart.attrs} onChange={(attrs) => change({ attrs: { ...chart.attrs, ...attrs } })} />}>
      <div onClick={select}>
        <ChartDrawing chart={chart} />
      </div>
      {editable && chart.type !== 'pie' && <TargetFields target={chart.target} onChange={(target) => change({ target })} />}
      <ChartDialog open={editing} onOpenChange={setEditing} chart={chart} onSave={change} />
    </BlockFrame>
  );
}

const TEXT_SIDE = { left: 'text-left', center: 'text-center', right: 'text-right' };

function PictureView({ node, editor, selected, updateAttributes, getPos }: ReactNodeViewProps) {
  const [editing, setEditing] = React.useState(false);
  const { fileId, alt } = node.attrs as { fileId: string; alt: string };
  // Saved with the picture and drawn as the Word file has them: a share of the text's width, the side, a caption.
  const { width, align = 'center', caption } = settingsOf<{ width: number; align: 'left' | 'center' | 'right'; caption: string }>(node);
  const { url, error, missing } = useFilePreviewUrl(fileId, !!fileId);
  const [broken, setBroken] = React.useState(false);
  const gone = missing || !!error || broken;
  const editable = useEditorState({ editor, selector: ({ editor: e }) => e.isEditable });
  const size = (change: { width?: number; align?: Side }) => {
    const at = getPos();
    if (at !== undefined) editor.view.dispatch(sized(editor.state, at, change));
  };
  return (
    // A picture can be smaller than its buttons, so they stand under it, clear of its handles, once it is chosen.
    <BlockFrame editor={editor} selected={selected} label="Edit picture" onEdit={() => setEditing(true)} tools={<PictureMenu width={width} align={align} onChange={size} />} toolsClass={selected ? 'top-full right-0 z-10 mt-4 opacity-100 pointer-coarse:mt-7' : 'hidden'}>
      {gone ? (
        <div className="flex items-center gap-2 rounded-md border border-dashed p-4 text-sm text-muted-foreground" data-testid="document-picture-missing">
          <ImageOff className="size-4 shrink-0" aria-hidden />
          <span className="min-w-0 break-words">{missing ? 'This picture’s file was deleted.' : 'This picture can’t be shown just now.'}{alt ? ` ${alt}` : ''}</span>
        </div>
      ) : url ? (
        <ResizablePicture src={url} alt={alt} width={width} align={align} handles={selected && editable} onWidth={(next) => size({ width: next })} onError={() => setBroken(true)} />
      ) : (
        <Skeleton className="h-48 w-full" />
      )}
      {caption && <figcaption className={cn('mt-1 text-xs text-muted-foreground', TEXT_SIDE[align])}>{caption}</figcaption>}
      <PictureDialog open={editing} onOpenChange={setEditing} picture={{ fileId, alt }} onSave={(next) => updateAttributes({ alt: next.alt })} />
    </BlockFrame>
  );
}

export const blockViews: BlockViews = { chart: ReactNodeViewRenderer(ChartView), picture: ReactNodeViewRenderer(PictureView) };
