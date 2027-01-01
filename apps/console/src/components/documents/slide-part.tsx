'use client';

/** One part of a slide, typed where it stands: an editor of the document's own kind that holds a single block. */
import * as React from 'react';
import type { Editor, EditorOptions, JSONContent } from '@tiptap/core';
import { NodeSelection } from '@tiptap/pm/state';
import { EditorContent, ReactNodeViewRenderer, useEditor, useEditorState, type ReactNodeViewProps } from '@tiptap/react';
import { ImageOff } from 'lucide-react';
import { toast } from 'sonner';

import { Skeleton } from '@/components/ui/skeleton';
import { useFilePreviewUrl } from '@/hooks/extraction-queries';
import type { Piece } from '@/lib/types/written';
import { cn } from '@/lib/utils';
import { pasteWithin } from '@/lib/written/block-words';
import { samePart } from '@/lib/written/deck';
import { showFacts } from '@/lib/written/fact-view';
import type { Facts } from '@/lib/written/facts';
import { blockOf, pieceOf } from '@/lib/written/pieces';
import { settled } from '@/lib/written/places';
import { documentExtensions, type BlockViews } from '@/lib/written/schema';

import { BlockFrame, blockViews } from './block-views';
import { editBlock } from './document-actions';
import { BLOCK_WORDS_CLASS, FIELD_CLASS, PART_CLASS } from './part-class';
import { PictureDialog } from './picture-dialog';

/** The block, or blocks, a kind of part is typed as. */
const NODES: Record<string, string> = { text: 'paragraph', heading: 'heading', list: 'bulletList | orderedList', table: 'tableBlock', chart: 'chartBlock', image: 'picture', figures: 'figures', facts: 'facts' };

const cutNotice = (limit: number) => toast(`Cut to ${limit} characters`, { id: 'written-cut' });

/** A picture fills its place, whole; behind a title it is cut to cover the slide. */
function SlidePicture({ node, editor, selected, updateAttributes }: ReactNodeViewProps) {
  const [editing, setEditing] = React.useState(false);
  const { fileId, alt } = node.attrs as { fileId: string; alt: string };
  const { url, error, missing } = useFilePreviewUrl(fileId, !!fileId);
  const [broken, setBroken] = React.useState(false);
  return (
    <BlockFrame editor={editor} selected={selected} label="Edit picture" onEdit={() => setEditing(true)}>
      {missing || !!error || broken ? (
        <div className="flex h-full items-center justify-center gap-2 rounded-md border border-dashed p-4 text-sm text-muted-foreground" data-testid="slide-picture-missing">
          <ImageOff className="size-4 shrink-0" aria-hidden />
          <span className="min-w-0 break-words">{missing ? 'This picture’s file was deleted.' : 'This picture can’t be shown just now.'}</span>
        </div>
      ) : url ? (
        // eslint-disable-next-line @next/next/no-img-element -- a signed address of the files service, which next/image cannot fetch
        <img src={url} alt={alt} className="size-full object-contain in-data-behind:object-cover" draggable={false} onError={() => setBroken(true)} />
      ) : (
        <Skeleton className="size-full" />
      )}
      <PictureDialog open={editing} onOpenChange={setEditing} picture={{ fileId, alt }} onSave={(next) => updateAttributes({ alt: next.alt })} />
    </BlockFrame>
  );
}
const slideViews: BlockViews = { chart: blockViews.chart, picture: ReactNodeViewRenderer(SlidePicture) };

export interface SlidePartProps {
  /** The kinds of part that may stand here, the first being what an empty place is typed as. */
  kinds: string[];
  part: Piece | undefined;
  editable: boolean;
  facts: Facts;
  /** What the place is called. */
  label: string;
  testId: string;
  /** Takes the cursor once drawn. */
  autoFocus?: boolean;
  onChange?: (part: Piece) => void;
  /** The editor the bar acts on, while the cursor is in it. */
  onEditor?: (editor: Editor, here: boolean) => void;
  onFact?: (name: string, anchor: HTMLElement) => void;
}

const blank = (kind: string): Piece => (kind === 'heading' ? { kind: 'heading', level: 1, text: '' } : kind === 'list' ? { kind: 'list', ordered: false, items: [''] } : { kind: 'text', text: '' });
const docOf = (part: Piece): JSONContent => ({ type: 'doc', content: [blockOf(part, 'part')] });

export function SlidePart({ kinds, part, editable, facts, label, testId, autoFocus, onChange, onEditor, onFact }: SlidePartProps) {
  const empty = blank(kinds[0]);
  const latest = React.useRef({ onChange, onEditor, onFact });
  React.useEffect(() => {
    latest.current = { onChange, onEditor, onFact };
  });
  /** What the page holds of this part, so a change that came from here is not put back into it. */
  const held = React.useRef(part);
  // One of a kind this console cannot draw stands as a locked block.
  const [extensions] = React.useState(() => documentExtensions({ views: slideViews, full: cutNotice, one: [...kinds.map((k) => NODES[k]).filter(Boolean), 'unknownPiece'].join(' | ') }));
  const [content] = React.useState(() => docOf(part ?? empty));
  const own = React.useRef<Editor | null>(null);
  // Made once: `useEditor` puts its options on the editor again whenever one of them is a new object.
  const [editorProps] = React.useState<EditorOptions['editorProps']>(() => {
    const fact = (view: Editor['view'], pos: number) => {
      const node = view.state.doc.nodeAt(pos);
      if (node?.type.name === 'field' && view.editable) latest.current.onFact?.(node.attrs.name as string, view.nodeDOM(pos) as HTMLElement);
    };
    return {
      attributes: { role: 'textbox', 'aria-multiline': 'true', 'aria-label': label, 'data-testid': testId },
      handlePaste: (view, event, slice) => {
        const text = event.clipboardData?.getData('text/plain') ?? '';
        if (!text) {
          if (event.clipboardData?.files.length) toast('Add a picture from an empty place on the slide.', { id: 'written-no-picture' });
          return !!event.clipboardData?.files.length;
        }
        const cut = pasteWithin(view.state, slice);
        if (cut) {
          view.dispatch(cut.tr);
          cutNotice(cut.limit);
          return true;
        }
        // A place holds one paragraph, so the lines of a longer paste stay in it as lines.
        const { $from, $to } = view.state.selection;
        if ($from.depth !== 1 || !$from.sameParent($to) || !$from.parent.isTextblock || slice.content.childCount < 2) return false;
        const lines = text.split(/\r\n|[\r\n]/).filter((line) => line.trim());
        const editor = own.current;
        if ($from.parent.type.name === 'heading') editor?.commands.insertContent({ type: 'text', text: lines.join(' ') });
        else editor?.commands.insertContent(lines.flatMap((line, i) => [...(i ? [{ type: 'hardBreak' }] : []), { type: 'text', text: line }]));
        return true;
      },
      // The browser would open a dropped file in place of the page.
      handleDrop: (_view, event) => {
        if (!event.dataTransfer?.files.length) return false;
        event.preventDefault();
        toast('Add a picture from an empty place on the slide.', { id: 'written-no-picture' });
        return true;
      },
      handleKeyDown: (view, event) => {
        if (event.key !== 'Enter' || !view.editable || event.isComposing) return false;
        const { selection } = view.state;
        if (selection instanceof NodeSelection) {
          if (selection.node.type.name === 'field') fact(view, selection.from);
          else if (own.current) editBlock(own.current);
          return true;
        }
        // The words of a place are one paragraph: Enter starts a new line in it, and a title is one line.
        if (selection.$from.depth !== 1) return false;
        if (selection.$from.parent.type.name === 'paragraph') own.current?.commands.setHardBreak();
        return true;
      },
      handleClickOn: (view, _pos, node, nodePos) => {
        if (node.type.name === 'field') fact(view, nodePos);
        return false;
      },
    };
  });
  const editor = useEditor({ immediatelyRender: false, shouldRerenderOnTransaction: false, extensions, content, editable, editorProps });
  own.current = editor;

  React.useEffect(() => {
    if (!editor) return;
    const typed = () => {
      const next = settled(pieceOf(editor.state.doc.firstChild!));
      if (samePart(next, held.current)) return;
      held.current = next;
      latest.current.onChange?.(next);
    };
    const here = () => latest.current.onEditor?.(editor, true);
    editor.on('update', typed);
    editor.on('focus', here);
    return () => {
      editor.off('update', typed);
      editor.off('focus', here);
      latest.current.onEditor?.(editor, false);
    };
  }, [editor]);

  // An undo, or another person's change.
  React.useEffect(() => {
    if (!editor || editor.isDestroyed || part === held.current) return;
    const same = samePart(part, held.current);
    held.current = part;
    if (same) return;
    const { from, to } = editor.state.selection;
    editor.commands.setContent(docOf(part ?? empty), { emitUpdate: false });
    if (editor.isFocused) editor.commands.setTextSelection({ from: Math.min(from, editor.state.doc.content.size), to: Math.min(to, editor.state.doc.content.size) });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `empty` is the same for as long as the place is
  }, [editor, part]);

  const factsSaid = JSON.stringify(facts);
  React.useEffect(() => {
    if (editor && !editor.isDestroyed) showFacts(editor.view, JSON.parse(factsSaid) as Facts);
  }, [editor, factsSaid]);
  React.useEffect(() => {
    editor?.setEditable(editable, false);
  }, [editor, editable]);
  React.useEffect(() => {
    if (editor && autoFocus) editor.commands.focus('start');
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only as it is first drawn
  }, [editor]);

  const isEmpty = useEditorState({ editor, selector: ({ editor: e }) => !e || (!e.state.doc.textContent && e.state.doc.firstChild?.isTextblock !== false && !e.state.doc.firstChild?.childCount) });
  const emptyList = useEditorState({ editor, selector: ({ editor: e }) => !!e && /List$/.test(e.state.doc.firstChild?.type.name ?? '') && e.state.doc.firstChild!.childCount === 1 && !e.state.doc.textContent && e.state.doc.firstChild!.firstChild!.content.size <= 2 });
  return (
    <div data-slide-text="" className={cn(PART_CLASS, FIELD_CLASS, BLOCK_WORDS_CLASS)}>
      {editable && (isEmpty || emptyList) && (
        <span data-slide-hint="" aria-hidden className={cn(emptyList && 'pl-6')}>
          {label}
        </span>
      )}
      <EditorContent editor={editor} />
    </div>
  );
}
