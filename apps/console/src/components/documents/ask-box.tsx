'use client';

import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { ArrowUp } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Popover, PopoverAnchor, PopoverContent } from '@/components/ui/popover';
import { Textarea } from '@/components/ui/textarea';

/** What a document's menus need to ask the agent; absent where nobody may. */
export interface Asking {
  /** A reply is being written, so the next message waits. */
  busy: boolean;
  open: () => void;
  send: (request: string) => void;
}

/** The usual asks, sent as they stand. */
export const ASKS = [
  { key: 'shorten', label: 'Shorten', request: 'Shorten this. Keep every fact.' },
  { key: 'rewrite', label: 'Rewrite', request: 'Rewrite this so it is clearer. Keep every fact.' },
  { key: 'grammar', label: 'Fix grammar', request: 'Fix the spelling and grammar here. Change nothing else.' },
];

/** The box a person asks for a change in, at the part it is about. */
export function AskBox({ editor, open, onOpenChange, onSend }: { editor: Editor; open: boolean; onOpenChange: (open: boolean) => void; onSend: (request: string) => void }) {
  const [text, setText] = React.useState('');
  const sent = React.useRef(false);
  const anchor = React.useRef({
    getBoundingClientRect: () => {
      const { from, to } = editor.state.selection;
      const [a, b] = [editor.view.coordsAtPos(from), editor.view.coordsAtPos(to)];
      return new DOMRect(Math.min(a.left, b.left), a.top, Math.abs(b.left - a.left), b.bottom - a.top);
    },
  });
  const send = (request: string) => {
    if (!request.trim()) return;
    sent.current = true;
    setText('');
    onOpenChange(false);
    onSend(request.trim());
  };
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverAnchor virtualRef={anchor} />
      <PopoverContent
        align="start"
        collisionPadding={12}
        className="w-96 max-w-[calc(100vw-1.5rem)] p-2"
        aria-label="Ask for a change"
        onOpenAutoFocus={() => (sent.current = false)}
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          if (!sent.current) editor.view.focus();
        }}
        data-testid="document-ask"
      >
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            send(text);
          }}
        >
          <div className="flex items-end gap-2">
            <Textarea
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key !== 'Enter' || e.shiftKey || e.nativeEvent.isComposing) return;
                e.preventDefault();
                send(text);
              }}
              rows={1}
              className="max-h-40 min-h-9 resize-none"
              aria-label="What should change?"
              placeholder="Say what to change or add…"
              data-testid="document-ask-text"
            />
            <Button type="submit" size="icon" disabled={!text.trim()} aria-label="Send" data-testid="document-ask-send">
              <ArrowUp aria-hidden />
            </Button>
          </div>
          <div className="flex flex-wrap gap-1">
            {ASKS.map((a) => (
              <Button key={a.key} type="button" variant="outline" size="sm" onClick={() => send(a.request)} data-testid={`document-ask-${a.key}`}>
                {a.label}
              </Button>
            ))}
          </div>
        </form>
      </PopoverContent>
    </Popover>
  );
}
