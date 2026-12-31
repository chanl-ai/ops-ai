'use client';

import * as React from 'react';
import { Check, Loader2, Trash2, Undo2 } from 'lucide-react';

import { Button } from '@/components/ui/button';
import type { ReplyChange } from '@/lib/types/written';
import type { WrittenInReply } from '@/lib/written/in-chat';

import { FinishedLine } from './finished-line';

/** Set by a chat that opens documents beside itself. Without it a reply draws the calls as plain steps, as in the embed. */
export const DocumentsInChat = React.createContext<{ openId: string | null; open: (id: string, from?: HTMLElement | null) => void; /** The name the chat last heard for an item: an edit's answer carries none. */ titleOf: (id: string) => string | undefined; /** What the item is called today, where the server says. */ nameNow: (id: string) => string | undefined; deleted: (id: string) => boolean; /** What one reply did to one item, where the server says. */ change: (turnId: string, id: string) => ReplyChange | undefined; /** Draws a reply's line once the server says what it did. A slot, because the embed draws the line too and has no route to undo with. */ detail: (change: ReplyChange, line: DocumentLine) => React.ReactNode } | null>(null);

/** What the line of a document says, whoever draws it. */
export interface DocumentLine {
  icon: React.ReactNode;
  title: string;
  /** The version the reply left, in words. */
  version: string;
  /** The way to the document, when it is not the one beside the chat. */
  open: React.ReactNode;
  onUndone: () => void;
}

const NOUN = { document: 'Document', deck: 'Slides', sheet: 'Sheet' } as const;

/** A document in the reply that wrote it, as one line: being written, then what was done, and the way to open it. */
export function DocumentCard({ item, turnId }: { item: WrittenInReply; turnId?: string | null }) {
  const chat = React.useContext(DocumentsInChat);
  const card = React.useRef<HTMLDivElement>(null);
  const deleted = !!item.id && !!chat?.deleted(item.id);
  const change = item.id && turnId && !item.writing ? chat?.change(turnId, item.id) : undefined;
  const title = (item.id && chat?.nameNow(item.id)) || item.title || (item.id && chat?.titleOf(item.id)) || NOUN[item.kind];
  const Icon = deleted ? Trash2 : change?.undone ? Undo2 : Check;
  const icon = item.writing ? (
    <Loader2 className="mt-0.5 size-4 shrink-0 animate-spin text-primary motion-reduce:animate-none" aria-hidden />
  ) : (
    <Icon className={deleted || change?.undone ? 'mt-0.5 size-4 shrink-0' : 'mt-0.5 size-4 shrink-0 text-success-text'} aria-hidden />
  );
  const version = item.version ? `Version ${item.version}` : '';
  const open = item.id && chat && chat.openId !== item.id && !deleted && (
    <Button variant="ghost" size="sm" className="-my-1.5" onClick={() => chat.open(item.id!, card.current)} data-testid="document-card-open">
      Open
    </Button>
  );
  return (
    <div ref={card} tabIndex={-1} role="group" aria-label={title} className="outline-none" data-testid="document-card" data-state={item.writing ? 'writing' : 'ready'}>
      {change && !deleted && chat ? (
        // The Undo button leaves once used, so focus stays on the line.
        chat.detail(change, { icon, title, version, open, onUndone: () => card.current?.focus() })
      ) : (
        <div role="status">
          <FinishedLine icon={icon} line={deleted ? `${title} was deleted` : item.writing ? `Writing ${title}…` : `${item.made ? 'Created' : 'Updated'} ${title}`} action={open} />
        </div>
      )}
    </div>
  );
}
