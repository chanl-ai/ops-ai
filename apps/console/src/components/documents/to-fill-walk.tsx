'use client';

/** Going to a place that is not filled in yet, and taking the note off page one. */
import * as React from 'react';
import { NodeSelection, TextSelection } from '@tiptap/pm/state';
import { useEditorState, type Editor } from '@tiptap/react';

import { Button } from '@/components/ui/button';
import { Popover, PopoverAnchor, PopoverContent } from '@/components/ui/popover';
import { blockAt, placeRange } from '@/lib/written/go-to';
import { blocksOf } from '@/lib/written/pieces';
import { stops, type ToFill } from '@/lib/written/to-fill';
import type { StoredPiece, WrittenItem } from '@/lib/types/written';
import { EDIT_BLOCK } from './block-views';

/** The stored part a block is; see `useDocumentSaver`. */
type IdOf = (key: string) => string;

const noteIds = (toFill: WrittenItem['toFill']) => toFill?.items.flatMap((i) => (i.kind === 'note' ? (i.pieceIds ?? []) : [])) ?? [];

/** The block of the page that stores the part `id`. */
function blockOfPart(editor: Editor, id: string, idOf: IdOf) {
  const found = blocksOf(editor.state.doc).find((b) => idOf(b.key) === id);
  return found ? { key: found.key, block: blockAt(editor.state.doc, found.key) } : null;
}

/** Shows a stored part, with `words` in it selected, or the whole part where they are not found. */
export function useShowPart(editor: Editor | null, idOf: IdOf) {
  return (id: string, words: string) => {
    if (!editor) return;
    const found = blockOfPart(editor, id, idOf);
    if (!found?.block) return;
    const { pos } = found.block;
    const { tr, doc } = editor.state;
    (editor.view.nodeDOM(pos) as HTMLElement | null)?.scrollIntoView({ block: 'center' });
    // `$480,000` may be typed as `480,000`.
    const bare = words.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, '');
    const at = (text: string) => (text ? placeRange(doc, { kind: 'place', pieceId: found.key, words: text }) : null);
    const range = at(words) ?? at(bare);
    editor.view.dispatch(tr.setSelection(range ? TextSelection.create(doc, range.from, range.to) : NodeSelection.create(doc, pos)));
    editor.view.focus();
  };
}

/** Goes to one place: an empty chart opens its figures, and anything else is selected where it stands. */
export function useGoTo(editor: Editor | null, toFill: WrittenItem['toFill'], idOf: IdOf) {
  return (item: NonNullable<WrittenItem['toFill']>['items'][number]) => {
    if (!editor || !toFill) return;
    const pieces = blocksOf(editor.state.doc).map((b) => ({ ...b.piece, id: idOf(b.key) }) as StoredPiece);
    // A table gives a stop for each open cell; the first is gone to.
    const [stop] = stops({ count: 1, items: [item] } as ToFill, pieces);
    if (!stop || stop.kind === 'fact') return;
    const id = stop.kind === 'note' ? stop.pieceIds[0] : stop.pieceId;
    const found = id ? blockOfPart(editor, id, idOf) : null;
    if (!found?.block) return;
    const { pos } = found.block;
    const drawn = editor.view.nodeDOM(pos) as HTMLElement | null;
    drawn?.scrollIntoView({ block: 'center' });
    if (stop.kind === 'figures') return drawn?.querySelector<HTMLButtonElement>(`[${EDIT_BLOCK}]`)?.click();
    const range = stop.kind === 'place' ? placeRange(editor.state.doc, { ...stop, pieceId: found.key }) : null;
    const { tr, doc } = editor.state;
    editor.view.dispatch(tr.setSelection(range ? TextSelection.create(doc, range.from, range.to) : NodeSelection.create(doc, pos)));
    editor.view.focus();
  };
}

/** "Delete note", over the note while the person is in it. It takes every part the note was split into. */
export function NoteTools({ editor, toFill, idOf }: { editor: Editor; toFill: WrittenItem['toFill']; idOf: IdOf }) {
  const ids = noteIds(toFill);
  const pos = useEditorState({
    editor,
    selector: ({ editor: e }) => {
      const { from } = e.state.selection;
      for (const id of ids) {
        const block = blockOfPart(e, id, idOf)?.block;
        if (block && from >= block.pos && from < block.pos + block.node.nodeSize) return block.pos;
      }
      return null;
    },
  });
  const drawn = pos === null ? null : (editor.view.nodeDOM(pos) as HTMLElement | null);
  const anchor = React.useRef<HTMLElement | null>(null);
  anchor.current = drawn;
  if (!drawn) return null;
  const remove = () => {
    const found = ids.flatMap((id) => blockOfPart(editor, id, idOf)?.block ?? []).sort((a, b) => b.pos - a.pos);
    const tr = editor.state.tr;
    for (const { node, pos: at } of found) tr.delete(at, at + node.nodeSize);
    editor.view.dispatch(tr);
    editor.view.focus();
  };
  return (
    <Popover open>
      <PopoverAnchor virtualRef={anchor as React.RefObject<HTMLElement>} />
      {/* The caret stays in the note, so the words can still be changed. */}
      <PopoverContent side="top" align="end" className="w-auto p-1" onOpenAutoFocus={(e) => e.preventDefault()} onCloseAutoFocus={(e) => e.preventDefault()}>
        <Button variant="ghost" size="sm" onMouseDown={(e) => e.preventDefault()} onClick={remove} data-testid="document-note-delete">
          Delete note
        </Button>
      </PopoverContent>
    </Popover>
  );
}
