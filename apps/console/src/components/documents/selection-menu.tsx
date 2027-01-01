'use client';

import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { TextSelection } from '@tiptap/pm/state';
import { useEditorState } from '@tiptap/react';
import { BubbleMenu } from '@tiptap/react/menus';
import { Bold, Italic, Link2, Sparkles } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Separator } from '@/components/ui/separator';
import { Toggle } from '@/components/ui/toggle';

import type { Asking } from './ask-box';

/** The small menu over selected words. */
export function SelectionMenu({ editor, onLink, asking }: { editor: Editor; onLink: () => void; asking?: Asking }) {
  const on = useEditorState({ editor, selector: ({ editor: e }) => ({ bold: e.isActive('bold'), italic: e.isActive('italic'), link: e.isActive('link') }) });
  return (
    <BubbleMenu
      editor={editor}
      options={{ placement: 'top', offset: 8 }}
      shouldShow={({ view, state, from, to }) => view.hasFocus() && state.selection instanceof TextSelection && !!state.doc.textBetween(from, to).trim()}
      className="z-40"
    >
      {/* BubbleMenu puts no role, name or test id on its own element. */}
      <div
        role="toolbar"
        aria-label="Selected words"
        className="flex items-center gap-1 rounded-md border bg-popover p-1 text-popover-foreground shadow-md"
        // The words stay selected while a button is pressed.
        onMouseDown={(e) => e.preventDefault()}
        data-testid="document-selection"
      >
        {asking && (
          <>
            <Button variant="ghost" size="sm" disabled={asking.busy} onClick={asking.open} data-testid="document-selection-ask">
              <Sparkles aria-hidden /> Ask
            </Button>
            <Separator orientation="vertical" className="h-5!" />
          </>
        )}
        <Toggle size="sm" pressed={on.bold} onPressedChange={() => editor.chain().focus().toggleBold().run()} aria-label="Bold">
          <Bold aria-hidden />
        </Toggle>
        <Toggle size="sm" pressed={on.italic} onPressedChange={() => editor.chain().focus().toggleItalic().run()} aria-label="Italic">
          <Italic aria-hidden />
        </Toggle>
        <Toggle size="sm" pressed={on.link} onPressedChange={onLink} aria-label="Link">
          <Link2 aria-hidden />
        </Toggle>
      </div>
    </BubbleMenu>
  );
}
