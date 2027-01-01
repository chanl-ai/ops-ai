'use client';

import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { useEditorState } from '@tiptap/react';
import { ArrowDown, ArrowUp, ClipboardPaste, Copy, CopyPlus, Link2, Pencil, Plus, Scissors, Sparkles, Trash2, Type } from 'lucide-react';
import { toast } from 'sonner';

import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuSeparator, ContextMenuShortcut, ContextMenuSub, ContextMenuSubContent, ContextMenuSubTrigger, ContextMenuTrigger } from '@/components/ui/context-menu';
import { deleteBlock, duplicateBlock, moveBlock } from '@/lib/written/commands';

import { ASKS, type Asking } from './ask-box';
import { aimAt, BLOCK_ACTIONS, columnActions, editBlock,LISTS, OPENS_DIALOG, PART_ACTIONS,pasteFromClipboard, standing, STYLES, TABLE_ADDS, TABLE_DELETES, type Action, type Adding } from './document-actions';

/** Copies or cuts what is selected; the browser reads it from the text, so the text has the focus first. */
const clip = (editor: Editor, how: 'copy' | 'cut') => {
  editor.view.focus();
  document.execCommand(how);
};
const paste = async (editor: Editor) => {
  if (!(await pasteFromClipboard(editor))) toast('Your browser does not let this menu paste. Press Ctrl or ⌘+V instead.');
};

/** The right-click menu of a document's sheet (`children`, one element): what can be done to the block under the pointer. */
export function BlockMenu({ editor, asking, onAdd, onLink, children }: { editor: Editor; asking?: Asking; onAdd: (what: Adding) => void; onLink: () => void; children: React.ReactElement }) {
  // A dialog opened from the menu keeps the focus; after anything else it goes back to the text.
  const away = React.useRef(false);
  const leave = (open: () => void) => () => {
    away.current = true;
    open();
  };
  const add = (what: Adding) => (OPENS_DIALOG.includes(what) ? leave(() => onAdd(what))() : onAdd(what));
  return (
    <ContextMenu modal={false} onOpenChange={(open) => open && (away.current = false)}>
      <ContextMenuTrigger asChild style={{ WebkitTouchCallout: 'default' }} onContextMenu={(e) => aimAt(editor, e)}>
        {children}
      </ContextMenuTrigger>
      <ContextMenuContent
        className="w-64"
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          if (!away.current) editor.view.focus();
        }}
        data-testid="document-menu"
      >
        <Items editor={editor} asking={asking && { ...asking, open: leave(asking.open) }} add={add} link={leave(onLink)} edit={leave(() => editBlock(editor))} />
      </ContextMenuContent>
    </ContextMenu>
  );
}

function Items({ editor, asking, add, link, edit }: { editor: Editor; asking?: Asking; add: (what: Adding) => void; link: () => void; edit: () => void }) {
  const on = useEditorState({ editor, selector: ({ editor: e }) => standing(e) });
  const rows = (actions: Action[]) =>
    actions.map((a) => (
      <ContextMenuItem key={a.key} disabled={a.disabled?.(on)} onSelect={() => a.run(editor, add)} data-testid={`document-menu-${a.key}`}>
        {a.icon && <a.icon aria-hidden />} {a.label}
      </ContextMenuItem>
    ));
  return (
    <>
      {asking && (
        <>
          <ContextMenuSub>
            <ContextMenuSubTrigger disabled={asking.busy} className="data-[disabled]:opacity-50" data-testid="document-menu-ask">
              <Sparkles aria-hidden /> Ask
            </ContextMenuSubTrigger>
            <ContextMenuSubContent>
              <ContextMenuItem onSelect={asking.open} data-testid="document-menu-ask-own">
                Ask for a change…
              </ContextMenuItem>
              <ContextMenuSeparator />
              {ASKS.map((a) => (
                <ContextMenuItem key={a.key} onSelect={() => asking.send(a.request)} data-testid={`document-menu-${a.key}`}>
                  {a.label}
                </ContextMenuItem>
              ))}
            </ContextMenuSubContent>
          </ContextMenuSub>
          <ContextMenuSeparator />
        </>
      )}
      <ContextMenuItem disabled={!on.selected} onSelect={() => clip(editor, 'cut')}>
        <Scissors aria-hidden /> Cut
      </ContextMenuItem>
      <ContextMenuItem disabled={!on.selected} onSelect={() => clip(editor, 'copy')}>
        <Copy aria-hidden /> Copy
      </ContextMenuItem>
      <ContextMenuItem onSelect={() => void paste(editor)}>
        <ClipboardPaste aria-hidden /> Paste
      </ContextMenuItem>
      <ContextMenuSeparator />
      {on.editable && (
        <ContextMenuItem onSelect={edit} data-testid="document-menu-edit">
          <Pencil aria-hidden /> Edit
        </ContextMenuItem>
      )}
      {on.words && (
        <ContextMenuItem onSelect={link}>
          <Link2 aria-hidden /> Link
        </ContextMenuItem>
      )}
      {on.words && !on.table && !on.part && (
        <ContextMenuSub>
          <ContextMenuSubTrigger data-testid="document-menu-style">
            <Type aria-hidden /> Turn into
          </ContextMenuSubTrigger>
          <ContextMenuSubContent>{rows([...STYLES, ...LISTS])}</ContextMenuSubContent>
        </ContextMenuSub>
      )}
      <ContextMenuSub>
        <ContextMenuSubTrigger data-testid="document-menu-add">
          <Plus aria-hidden /> Add below
        </ContextMenuSubTrigger>
        <ContextMenuSubContent>{rows(BLOCK_ACTIONS.filter((a) => a.key !== 'field' && a.key !== 'cover'))}</ContextMenuSubContent>
      </ContextMenuSub>
      {on.table && (
        <>
          <ContextMenuSeparator />
          {rows(TABLE_ADDS)}
          {rows(TABLE_DELETES)}
        </>
      )}
      {on.part && (
        <>
          <ContextMenuSeparator />
          {rows(PART_ACTIONS[on.part].actions)}
        </>
      )}
      {columnActions(on).length > 0 && (
        <>
          <ContextMenuSeparator />
          {rows(columnActions(on))}
        </>
      )}
      <ContextMenuSeparator />
      {on.part !== 'cover' && (
        <ContextMenuItem onSelect={() => duplicateBlock(editor)} data-testid="document-menu-duplicate">
          <CopyPlus aria-hidden /> Duplicate
        </ContextMenuItem>
      )}
      <ContextMenuItem disabled={on.first} onSelect={() => moveBlock(editor, -1)}>
        <ArrowUp aria-hidden /> Move up <ContextMenuShortcut>Alt+Shift+↑</ContextMenuShortcut>
      </ContextMenuItem>
      <ContextMenuItem disabled={on.last} onSelect={() => moveBlock(editor, 1)}>
        <ArrowDown aria-hidden /> Move down <ContextMenuShortcut>Alt+Shift+↓</ContextMenuShortcut>
      </ContextMenuItem>
      {/* A cover is taken off by "Remove cover", above, which offers Undo. */}
      {on.part !== 'cover' && (
        <ContextMenuItem variant="destructive" onSelect={() => deleteBlock(editor)} data-testid="document-menu-delete">
          <Trash2 aria-hidden /> {on.table ? 'Delete table' : 'Delete block'}
        </ContextMenuItem>
      )}
    </>
  );
}
