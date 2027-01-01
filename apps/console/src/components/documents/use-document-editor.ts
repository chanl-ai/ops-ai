'use client';

/** The editor of a written document, with no layout: the page decides what stands around it. */
import * as React from 'react';
import type { Editor, EditorOptions } from '@tiptap/core';
import { NodeSelection, TextSelection } from '@tiptap/pm/state';
import { Selection } from '@tiptap/extensions';
import { useEditor } from '@tiptap/react';
import { toast } from 'sonner';

import { SlashMenu, type MenuBridge } from '@/components/shared/rich-text-editor/extensions';
import type { WrittenItem } from '@/lib/types/written';
import { pasteWithin } from '@/lib/written/block-words';
import { moveBlock } from '@/lib/written/commands';
import { contentOf } from '@/lib/written/pieces';
import { Fresh } from '@/lib/written/fresh';
import { Pages } from '@/lib/written/pages';
import { IncomingPictures, picturesIn } from '@/lib/written/incoming';
import { documentExtensions } from '@/lib/written/schema';
import { cn } from '@/lib/utils';

import { blockViews } from './block-views';
import { editBlock } from './document-actions';
import { BLOCK_WORDS_CLASS, FIELD_CLASS, PART_CLASS } from './part-class';

const DOCUMENT_CLASS = cn(
  'min-h-[50vh] flex-1 px-4 py-6 text-base leading-[calc(1.75rem*var(--doc-scale,1))] whitespace-pre-wrap wrap-break-word outline-hidden sm:px-10 sm:py-10',
  '[&_:is(h1,h2,h3,h4,h5,h6)]:text-(--doc-brand) [&_h1]:font-(family-name:--doc-heading-font)',
  '[&>p]:my-3 [&_h1]:mt-8 [&_h1]:mb-3 [&_h1]:text-2xl [&_h1]:font-semibold [&_h2]:mt-6 [&_h2]:mb-2 [&_h2]:text-xl [&_h2]:font-semibold [&_h3]:mt-4 [&_h3]:mb-2 [&_h3]:text-lg [&_h3]:font-semibold [&_:is(h4,h5,h6)]:mt-4 [&_:is(h4,h5,h6)]:mb-1 [&_:is(h4,h5,h6)]:font-semibold',
  // A list's numbers and levels are drawn from `data-mark` and `data-level` (app/sheet.css).
  '[&_ul]:my-3 [&_ul]:list-none [&_ul]:pl-6 [&_ol]:my-3 [&_ol]:list-none [&_ol]:pl-6 [&_li]:my-1',
  '[&_a]:text-(--doc-link,var(--primary)) [&_a]:underline[&_a]:underline-offset-4',
  PART_CLASS,
  FIELD_CLASS,
  BLOCK_WORDS_CLASS,
  // A part the service will not store, and why.
  '[&_[data-refused]]:ring-2 [&_[data-refused]]:ring-destructive [&_[data-refused]]:after:block [&_[data-refused]]:after:text-xs [&_[data-refused]]:after:text-destructive-text [&_[data-refused]]:after:content-[attr(data-refused)]',
  // A wide table scrolls on its own, so the page never does.
  '[&_.tableWrapper]:my-4 [&_.tableWrapper]:overflow-x-auto [&_table]:w-full [&_table]:border-collapse [&_table]:text-sm [&_:is(td,th)]:relative [&_:is(td,th)]:min-w-20 sm:[&_:is(td,th)]:min-w-28 [&_:is(td,th)]:border-y [&_:is(td,th)]:border-(--doc-line) [&_th]:border-(--doc-brand) [&_:is(td,th)]:px-3 [&_:is(td,th)]:py-2 [&_:is(td,th)]:text-left [&_:is(td,th)]:align-top [&_th]:bg-(--doc-brand) [&_th]:font-semibold [&_th]:text-(--doc-onBrand) [&_th_a]:text-(--doc-onBrand) [&_td.selectedCell]:bg-accent [&_th.selectedCell]:bg-(--doc-brand)/80',
  '[&_td[data-total]]:border-y-(--doc-brand) [&_td[data-total]]:bg-(--doc-tint) [&_td[data-total]]:font-semibold [&_td[data-total]]:text-(--doc-brand)',
  // A paragraph's saved style and alignment (lib/written/drawn.ts). On sheets a styled one moves to the next page whole.
  '[&_p[data-style=callout]]:border-l-4 [&_p[data-style=callout]]:border-(--doc-accent) [&_p[data-style=callout]]:bg-(--doc-tint) [&_p[data-style=callout]]:px-4 [&_p[data-style=callout]]:py-3',
  '[&_p[data-style=quote]]:border-l-2 [&_p[data-style=quote]]:border-(--doc-line) [&_p[data-style=quote]]:pl-4 [&_p[data-style=quote]]:text-(--doc-muted) [&_p[data-style=quote]]:italic [&[data-paged]_p[data-style]]:inline-block [&[data-paged]_p[data-style]]:w-full',
  '[&_[data-align=center]]:text-center [&_[data-align=left]]:text-left [&_[data-align=right]]:text-right',
  '[&_hr]:my-6 [&_hr]:border-t-2 [&_hr]:border-dashed [&_hr.ProseMirror-selectednode]:border-ring',
  '[&_[data-unknown]]:my-3 [&_[data-unknown]]:rounded-md [&_[data-unknown]]:border [&_[data-unknown]]:border-dashed [&_[data-unknown]]:p-4 [&_[data-unknown]]:text-sm [&_[data-unknown]]:text-muted-foreground',
  '[&_.is-editor-empty]:before:pointer-events-none [&_.is-editor-empty]:before:float-left [&_.is-editor-empty]:before:h-0 [&_.is-editor-empty]:before:text-muted-foreground [&_.is-editor-empty]:before:content-[attr(data-placeholder)]',
  // On sheets (lib/written/pages.ts) a table row, a chart and a picture are each one line box, so they move past a page
  // boundary whole. A row is a table of its own, which keeps its cells one height and its columns equal.
  'relative [&[data-paged]_:is(.tableWrapper,table,tbody)]:contents [&[data-paged]_colgroup]:hidden [&[data-paged]_tr]:inline-table [&[data-paged]_tr]:w-full [&[data-paged]_tr]:table-fixed [&[data-paged]_tr]:border-collapse [&[data-paged]_tr]:align-top [&[data-paged]_:is(td,th)]:wrap-anywhere [&[data-paged]_tr~tr>*]:border-t-0',
  '[&[data-paged]_:is(td,th)]:min-w-0 [&[data-paged]_[data-sheet-box]]:inline-block [&[data-paged]_[data-sheet-box]]:w-full [&[data-paged]_[data-sheet-box]]:align-top [&[data-paged]_[data-sheet-box]_img]:max-h-(--page-content)',
  '[&[data-paged]_[data-head]]:before:-mx-3 [&[data-paged]_[data-head]]:before:-mt-2 [&[data-paged]_[data-head]]:before:mb-2 [&[data-paged]_[data-head]]:before:block [&[data-paged]_[data-head]]:before:border-b [&[data-paged]_[data-head]]:before:border-(--doc-line) [&[data-paged]_[data-head]]:before:bg-(--doc-brand) [&[data-paged]_[data-head]]:before:px-3 [&[data-paged]_[data-head]]:before:py-2 [&[data-paged]_[data-head]]:before:font-semibold [&[data-paged]_[data-head]]:before:text-(--doc-onBrand) [&[data-paged]_[data-head]]:before:content-[attr(data-head)]',
);

// One notice however many keys are pressed against the limit.
const cutNotice = (limit: number) => toast(`Cut to ${limit} characters`, { id: 'written-cut' });
// One notice however often it is tried.
const leftOut = (why: string) => toast(why, { id: 'written-no-picture' });

export function useDocumentEditor(opened: WrittenItem, { mayEdit, slash, onAsk, onLink, onToolbar, onPictures, onFact }: { /** A click or Enter on a fact, where the document can be changed. */ onFact?: (pos: number) => void; /** Picture files pasted or dropped, and where. */ onPictures: (files: File[], pos: number) => void; /** Mod+J. */ onAsk?: () => void; mayEdit: boolean; /** The menu a typed `/` opens. */ slash: React.RefObject<MenuBridge | null>; /** Mod+Shift+K: the console search holds Mod+K on every page. */ onLink: () => void; /** Alt+F10. */ onToolbar: () => void }) {
  const [extensions] = React.useState(() => [...documentExtensions({ views: blockViews, placeholder: opened.mayEdit ? 'Start typing, or type / to add something' : 'Nothing is written here yet', full: cutNotice }),Fresh, Pages, IncomingPictures, SlashMenu(() => slash.current), Selection.configure({ className: 'in-data-asking:bg-primary/20' })]);
  const [content] = React.useState(() => contentOf(opened.pieces));
  const latest = React.useRef({ onAsk, onLink, onToolbar, onPictures, onFact });
  latest.current = { onAsk, onLink, onToolbar, onPictures, onFact };

  const own = React.useRef<Editor | null>(null);
  // Made once: `useEditor` puts its options on the editor again whenever one of them is a new object.
  const [editorProps] = React.useState<EditorOptions['editorProps']>(() => ({
    attributes: { role: 'textbox', 'aria-multiline': 'true', 'aria-label': `${opened.title}, document text`, 'data-testid': 'document-text', class: DOCUMENT_CLASS },
    // The rest of a paste is read by the document's own rules, which hold no HTML and no web pictures.
    handlePaste: (view, event, slice) => {
      const data = event.clipboardData;
      const text = data?.getData('text/plain') ?? '';
      const files = data ? picturesIn(data.files, text) : [];
      if (files.length) {
        latest.current.onPictures(files, view.state.selection.from);
        return true;
      }
      // Said before a long paste is cut, which returns early.
      // A copied cell brings a picture of itself as a file, which is no loss; one inside the text is.
      if (text && /<img\b/i.test(data?.getData('text/html') ?? '')) leftOut('Pictures in what you pasted were left out. Paste a picture on its own to add it.');
      const cut = pasteWithin(view.state, slice);
      if (cut) {
        view.dispatch(cut.tr);
        cutNotice(cut.limit);
        return true;
      }
      if (text) return false;
      if (data?.files.length) leftOut('Only pictures can be added here.');
      else if (/<img\b/i.test(data?.getData('text/html') ?? '')) leftOut('A picture on a web page isn’t fetched. Save it, then drop it here.');
      return !!data?.files.length;
    },
    // The cursor is kept clear of the header that stays over the top of the page.
    scrollThreshold: { top: 120, bottom: 40, left: 0, right: 0 },
    scrollMargin: { top: 120, bottom: 40, left: 0, right: 0 },
    // The browser would open a dropped file in place of the page.
    handleDrop: (view, event) => {
      if (!event.dataTransfer?.files.length) return false;
      event.preventDefault();
      const files = picturesIn(event.dataTransfer.files);
      if (!view.editable) return true;
      if (files.length) latest.current.onPictures(files, view.posAtCoords({ left: event.clientX, top: event.clientY })?.pos ?? view.state.selection.from);
      if (files.length < event.dataTransfer.files.length) leftOut('Only pictures can be added here.');
      return true;
    },
    handleKeyDown: (view, event) => {
      const editor = own.current;
      if (!editor || !view.editable) return false;
      if (event.altKey && event.shiftKey && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
        moveBlock(editor, event.key === 'ArrowUp' ? -1 : 1);
        return true;
      }
      if ((event.metaKey || event.ctrlKey) && event.shiftKey && !event.altKey && event.key.toLowerCase() === 'k') {
        latest.current.onLink();
        return true;
      }
      if ((event.metaKey || event.ctrlKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === 'j' && latest.current.onAsk) {
        event.preventDefault();
        latest.current.onAsk();
        return true;
      }
      if (event.altKey && event.key === 'F10') {
        latest.current.onToolbar();
        return true;
      }
      const { selection } = view.state;
      if (event.key !== 'Enter' || !(selection instanceof NodeSelection)) return false;
      if (selection.node.type.name !== 'field') return editBlock(editor);
      latest.current.onFact?.(selection.from);
      return true;
    },
    handleClickOn: (view, _pos, node, nodePos) => {
      if (node.type.name === 'field' && view.editable) latest.current.onFact?.(nodePos);
      return false;
    },
  }));

  const editor = useEditor({ immediatelyRender: false, shouldRerenderOnTransaction: false, extensions, content, editable: mayEdit, editorProps });
  own.current = editor;

  // A document that starts with a picture or a chart would open with it selected: the cursor goes to the first words.
  React.useEffect(() => {
    if (!editor || !(editor.state.selection instanceof NodeSelection)) return;
    const words = TextSelection.findFrom(editor.state.doc.resolve(0), 1, true);
    if (words) editor.view.dispatch(editor.state.tr.setSelection(words).setMeta('addToHistory', false));
  }, [editor]);

  React.useEffect(() => {
    editor?.setEditable(mayEdit, false);
  }, [editor, mayEdit]);

  return editor;
}
