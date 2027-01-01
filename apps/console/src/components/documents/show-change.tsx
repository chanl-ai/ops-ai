'use client';

import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { useEditorState } from '@tiptap/react';

import { Button } from '@/components/ui/button';
import { arrivalOf, forgetChanged, hasChanged, showChanged, tintedIn } from '@/lib/written/fresh';

/**
 * At the foot of the sheet while what a newer version changed is out of view. It goes once any of it has been seen.
 * The marks themselves go when the next message is sent.
 */
export function ShowChange({ editor, busy }: { editor: Editor; busy: boolean }) {
  const { arrival, any } = useEditorState({ editor, selector: ({ editor: e }) => ({ arrival: arrivalOf(e!.state), any: hasChanged(e!.state) }) })!;
  const [off, setOff] = React.useState<Element | null>(null);
  React.useEffect(() => {
    if (busy && !editor.isDestroyed) editor.view.dispatch(forgetChanged(editor.state.tr));
  }, [busy, editor]);
  React.useEffect(() => {
    if (!arrival) return;
    let seen: IntersectionObserver | undefined;
    // A header or footer is drawn after the text.
    const drawn = setTimeout(() => {
      const parts = tintedIn(editor.view.dom);
      if (!parts.length) return;
      seen = new IntersectionObserver((entries) => {
        if (!entries.some((e) => e.isIntersecting)) return setOff((held) => held ?? parts[0]);
        setOff(null);
        seen?.disconnect();
      });
      parts.forEach((p) => seen!.observe(p));
    }, 200);
    return () => {
      clearTimeout(drawn);
      seen?.disconnect();
      setOff(null);
    };
  }, [arrival, editor]);
  return (
    // No height of its own, so the page under it never moves.
    <div className="pointer-events-none sticky bottom-3 z-10 flex h-0 items-end justify-center">
      {off && any && (
        <Button
          variant="secondary"
          size="sm"
          className="pointer-events-auto border shadow-md"
          onClick={() => {
            // The sheets may have been drawn again since, with new headers and footers in place of the old.
            const part = off.isConnected ? off : editor.view.dom.closest('[data-testid="document"]')?.querySelector('[data-zone][data-changed]');
            if (part) showChanged(part);
            setOff(null);
          }}
          data-testid="document-show-change"
        >
          Show change
        </Button>
      )}
    </div>
  );
}
