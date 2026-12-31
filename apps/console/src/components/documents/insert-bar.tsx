'use client';

import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { useEditorState } from '@tiptap/react';
import { ArrowDown, ArrowUp, Bold, ChevronDown, Ellipsis, Hash, Italic, LayoutTemplate, Link2, List, ListOrdered, Palette, PanelBottom, PanelTop, Plus, Redo2, Sparkles, Table2, Trash2, Undo2, type LucideIcon } from 'lucide-react';
import { Toolbar } from 'radix-ui';

import { DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { toggleVariants } from '@/components/ui/toggle';
import { deleteBlock, moveBlock } from '@/lib/written/commands';
import { cn } from '@/lib/utils';

import type { Asking } from './ask-box';
import { BLOCK_ACTIONS, columnActions, OPENS_DIALOG,PART_ACTIONS,standing, STYLES, TABLE_ADDS, TABLE_DELETES, type Action, type Adding } from './document-actions';

export const barItem = cn(toggleVariants({ variant: 'default', size: 'sm' }), 'shrink-0');
/** The cursor stays where it is in the text while a button is pressed. */
const keepCursor = (e: React.MouseEvent) => e.preventDefault();
/** Below this width of its own the bar keeps the formatting in "More". */
const ALL_FITS = 600;

export function Tool({ icon: Icon, label, keys, words, active, ...rest }: { icon: LucideIcon; label: string; keys?: string; /** Shows the label beside the icon. */ words?: boolean; active?: boolean; disabled?: boolean; onClick: () => void; 'data-testid': string }) {
  return (
    <Toolbar.Button type="button" aria-label={label} aria-pressed={active} data-state={active === undefined ? undefined : active ? 'on' : 'off'} title={keys ? `${label} (${keys})` : label} className={barItem} onMouseDown={keepCursor} {...rest}>
      <Icon aria-hidden /> {words && <span className="hidden @min-[54rem]/bar:inline">{label}</span>}
    </Toolbar.Button>
  );
}

/**
 * A menu of the bar. After a choice the cursor goes back to the text, unless the choice opened a dialog; closed without
 * one (Escape), the focus stays on the button.
 */
export function BarMenu({ editor, zone, trigger, children, ...rest }: { editor: Editor | null; zone?: Editor | null;trigger: React.ReactNode; disabled?: boolean; 'aria-label'?: string; title?: string; 'data-testid': string; children: (choose: (run: () => void, dialog?: boolean) => () => void) => React.ReactNode }) {
  const chosen = React.useRef<'text' | 'dialog' | null>(null);
  const latest = React.useRef(zone);
  latest.current = zone;
  const choose = (run: () => void, dialog?: boolean) => () => {
    chosen.current = dialog ? 'dialog' : 'text';
    run();
  };
  return (
    <DropdownMenu onOpenChange={(open) => open && (chosen.current = null)}>
      <Toolbar.Button asChild>
        <DropdownMenuTrigger className={barItem} {...rest}>
          {trigger}
        </DropdownMenuTrigger>
      </Toolbar.Button>
      <DropdownMenuContent
        align="start"
        onCloseAutoFocus={(e) => {
          if (!chosen.current) return;
          e.preventDefault();
          if (chosen.current === 'text') (latest.current ?? editor)?.commands.focus();
        }}
      >
        {children(choose)}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** True while the element is narrower than `width`. */
export function useNarrowerThan(width: number) {
  const [node, setNode] = React.useState<HTMLDivElement | null>(null);
  const [narrow, setNarrow] = React.useState(false);
  React.useEffect(() => {
    if (!node) return;
    const watch = new ResizeObserver(() => setNarrow(node.clientWidth < width));
    watch.observe(node);
    return () => watch.disconnect();
  }, [node, width]);
  return [narrow, setNode] as const;
}

export const Divide = () => <Toolbar.Separator className="mx-1 h-5 w-px shrink-0 bg-border" />;

/**
 * What a person can add to a document and do to the block they are in. A Radix toolbar: Tab enters it once and the
 * arrow keys move along it. It never scrolls: the words beside the icons go first, then the formatting moves into
 * "More". Undo and Redo always show.
 */
export function InsertBar({ editor, asking, onAdd, onLink, zone = null, onPage, onTheme, onTemplate, ref }: { editor: Editor; asking?: Asking; onAdd: (what: Adding) => void; onLink: () => void; /** The header or footer being typed in: Bold and Italic act on it. */ zone?: Editor | null; /** Offers the header and footer under "Add"; absent where they are not offered. */ onPage?: (what: 'header' | 'footer' | 'pageNumber') => void; /** Opens the document's fonts and colours, from "More". */ onTheme: () => void; /** Offers "Save template" under "More". */ onTemplate?: () => void; ref?: React.RefObject<HTMLDivElement | null> }) {
  const on = useEditorState({
    editor,
    selector: ({ editor: e }) => standing(e),
  });
  const inZone = useEditorState({ editor: zone, selector: ({ editor: e }) => (e ? { bold: e.isActive('bold'), italic: e.isActive('italic') } : null) });
  const [folded, measure] = useNarrowerThan(ALL_FITS);
  const attach = React.useCallback(
    (node: HTMLDivElement | null) => {
      if (ref) ref.current = node;
      measure(node);
    },
    [ref, measure],
  );
  const style = on.level ? `Heading ${on.level}` : 'Text';
  const run = () => editor.chain().focus();
  const formats: { key: string; label: string; keys?: string; icon: LucideIcon; active: boolean; off: boolean; dialog?: boolean; run: () => void }[] = [
    { key: 'bold', label: 'Bold', icon: Bold, active: on.bold, off: !on.words, run: () => run().toggleBold().run() },
    { key: 'italic', label: 'Italic', icon: Italic, active: on.italic, off: !on.words, run: () => run().toggleItalic().run() },
    { key: 'link-button', label: 'Link', keys: 'Ctrl or ⌘+Shift+K', icon: Link2, active: on.link, off: !on.words, dialog: true, run: onLink },
    { key: 'bullets', label: 'Bulleted list', icon: List, active: on.bullets, off: !on.words || on.table || !!on.part, run: () => run().toggleBulletList().run() },
    { key: 'numbers', label: 'Numbered list', icon: ListOrdered, active: on.numbers, off: !on.words || on.table || !!on.part, run: () => run().toggleOrderedList().run() },
  ];
  // In a header or footer only its words can be made bold or italic; the rest belongs to the text.
  if (zone) {
    for (const f of formats) {
      if (f.key === 'bold') Object.assign(f, { active: !!inZone?.bold, off: false, run: () => zone.chain().focus().toggleBold().run() });
      else if (f.key === 'italic') Object.assign(f, { active: !!inZone?.italic, off: false, run: () => zone.chain().focus().toggleItalic().run() });
      else f.off = true;
    }
  }
  const rows = (actions: Action[], choose: (run: () => void, dialog?: boolean) => () => void) =>
    // "Cover" is off the menu while the document has one.
    actions.filter((a) => !(a.key === 'cover' && on.cover)).map((a) => (
      <DropdownMenuItem key={a.key} disabled={!!zone || a.disabled?.(on)} onSelect={choose(() => a.run(editor, onAdd), OPENS_DIALOG.includes(a.key))} data-testid={`document-add-${a.key}`}>
        {a.icon && <a.icon aria-hidden />} {a.label}
      </DropdownMenuItem>
    ));
  const tableRows = (choose: (run: () => void, dialog?: boolean) => () => void) => (
    <>
      <DropdownMenuLabel>Table</DropdownMenuLabel>
      {rows(TABLE_ADDS, choose)}
      {rows(TABLE_DELETES, choose)}
    </>
  );

  const inPart = on.part ? PART_ACTIONS[on.part] : null;

  return (
    <Toolbar.Root ref={attach} aria-label="Document tools" className="@container/bar flex items-center gap-1 bg-card py-0.5" data-testid="document-bar">
      {asking && (
        <>
          <Tool icon={Sparkles} label="Ask" keys="Ctrl or ⌘+J" words disabled={asking.busy} onClick={asking.open} data-testid="document-bar-ask" />
          <Divide />
        </>
      )}
      <BarMenu editor={editor} disabled={!!zone || !on.words || on.table || !!on.part} aria-label={`Text style: ${style}`} data-testid="document-style" trigger={<>{style} <ChevronDown aria-hidden /></>}>
        {(choose) => rows(STYLES, choose)}
      </BarMenu>
      {!folded && formats.map((f) => <Tool key={f.key} icon={f.icon} label={f.label} keys={f.keys} active={f.active} disabled={f.off} onClick={f.run} data-testid={`document-${f.key}`} />)}
      <Divide />
      <BarMenu editor={editor} aria-label="Add" title="Add" data-testid="document-add" trigger={<><Plus aria-hidden /> <span className="hidden @min-[30rem]/bar:inline">Add</span></>}>
        {(choose) => (
          <>
            {rows(BLOCK_ACTIONS, choose)}
            {onPage && (
              <>
                <DropdownMenuSeparator />
                {(
                  [
                    ['header', 'Header', PanelTop],
                    ['footer', 'Footer', PanelBottom],
                    ['pageNumber', 'Page number', Hash],
                  ] as const
                ).map(([what, label, Icon]) => (
                  // Focus goes to what opens, so it is not sent back to the text.
                  <DropdownMenuItem key={what} onSelect={choose(() => onPage(what), true)} data-testid={`document-add-${what}`}>
                    <Icon aria-hidden /> {label}
                  </DropdownMenuItem>
                ))}
              </>
            )}
          </>
        )}
      </BarMenu>
      {on.table && !folded && (
        <BarMenu editor={editor} data-testid="document-table-menu" trigger={<><Table2 aria-hidden /> Table <ChevronDown aria-hidden /></>}>
          {tableRows}
        </BarMenu>
      )}
      {inPart && !folded && (
        <BarMenu editor={editor} data-testid="document-part-menu" trigger={<>{inPart.name} <ChevronDown aria-hidden /></>}>
          {(choose) => rows(inPart.actions, choose)}
        </BarMenu>
      )}
      <BarMenu editor={editor} zone={zone} aria-label="More" title="More" data-testid="document-more" trigger={<Ellipsis aria-hidden />}>
        {(choose) => (
          <>
            {folded && (
              <>
                {formats.map((f) => (
                  <DropdownMenuCheckboxItem key={f.key} checked={f.active} disabled={f.off} onSelect={choose(f.run, f.dialog)} data-testid={`document-${f.key}`}>
                    <f.icon aria-hidden /> {f.label}
                  </DropdownMenuCheckboxItem>
                ))}
                <DropdownMenuSeparator />
                {on.table && (
                  <>
                    {tableRows(choose)}
                    <DropdownMenuSeparator />
                  </>
                )}
                {inPart && (
                  <>
                    <DropdownMenuLabel>{inPart.name}</DropdownMenuLabel>
                    {rows(inPart.actions, choose)}
                    <DropdownMenuSeparator />
                  </>
                )}
              </>
            )}
            {columnActions(on).length > 0 && (
              <>
                {rows(columnActions(on), choose)}
                <DropdownMenuSeparator />
              </>
            )}
            <DropdownMenuItem disabled={on.first} onSelect={choose(() => moveBlock(editor, -1))} data-testid="document-move-up">
              <ArrowUp aria-hidden /> Move up
            </DropdownMenuItem>
            <DropdownMenuItem disabled={on.last} onSelect={choose(() => moveBlock(editor, 1))} data-testid="document-move-down">
              <ArrowDown aria-hidden /> Move down
            </DropdownMenuItem>
            {/* A cover is taken off by "Remove cover", which offers Undo. */}
            {on.part !== 'cover' && (
              <DropdownMenuItem variant="destructive" onSelect={choose(() => deleteBlock(editor))} data-testid="document-delete-block">
                <Trash2 aria-hidden /> Delete block
              </DropdownMenuItem>
            )}
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={choose(onTheme, true)} data-testid="document-theme">
              <Palette aria-hidden /> Theme
            </DropdownMenuItem>
            {onTemplate && (
              <DropdownMenuItem onSelect={choose(onTemplate, true)} data-testid="document-save-as-template">
                <LayoutTemplate aria-hidden /> Save template
              </DropdownMenuItem>
            )}
          </>
        )}
      </BarMenu>
      <div className="ml-auto flex shrink-0 items-center gap-1">
        <Tool icon={Undo2} label="Undo" disabled={!on.undo} onClick={() => run().undo().run()} data-testid="document-undo" />
        <Tool icon={Redo2} label="Redo" disabled={!on.redo} onClick={() => run().redo().run()} data-testid="document-redo" />
      </div>
    </Toolbar.Root>
  );
}
