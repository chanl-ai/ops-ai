'use client';

import * as React from 'react';
import { Check, FileText, Loader2, Presentation, Trash2, Undo2 } from 'lucide-react';

import { ChatButton, chatButtonLook } from '@/components/shared/chat-button';
import { Item, ItemActions, ItemContent, ItemDescription, ItemMedia, ItemTitle } from '@/components/ui/item';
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

type Chat = React.ContextType<typeof DocumentsInChat>;
const isGone = (item: WrittenInReply, chat: Chat) => !!item.id && !!chat?.deleted(item.id);
/** What a reply made stands under its answer as a card, once it is there to open. */
const isCard = (item: WrittenInReply, chat: Chat) => item.made && !item.writing && !!item.id && !isGone(item, chat);
const nameOf = (item: WrittenInReply, chat: Chat) => (item.id && chat?.nameNow(item.id)) || item.title || (item.id && chat?.titleOf(item.id)) || NOUN[item.kind];

/** What a reply made, under its answer: pressed, it opens beside the chat. */
export function DocumentCard({ item }: { item: WrittenInReply }) {
  const chat = React.useContext(DocumentsInChat);
  const card = React.useRef<HTMLDivElement>(null);
  if (!chat || !isCard(item, chat)) return null;
  const title = nameOf(item, chat);
  const Icon = item.kind === 'deck' ? Presentation : FileText;
  const isOpen = chat.openId === item.id;
  const inside = (
    <>
      <ItemMedia variant="icon">
        <Icon aria-hidden />
      </ItemMedia>
      <ItemContent className="min-w-0 gap-0">
        <ItemTitle className="line-clamp-1 w-full wrap-anywhere" title={title}>{title}</ItemTitle>
        <ItemDescription className="line-clamp-1 text-xs tabular-nums">{[NOUN[item.kind], isOpen ? 'Open beside the chat' : item.version ? `Version ${item.version}` : ''].filter(Boolean).join(' · ')}</ItemDescription>
      </ItemContent>
      {!isOpen && <ItemActions className={chatButtonLook}>Open</ItemActions>}
    </>
  );
  return (
    // The wrapper stays when the button goes, so closing the document has somewhere to put the focus back.
    <div ref={card} tabIndex={-1} role="group" aria-label={title} className="mt-1 max-w-md outline-none" data-testid="document-card" data-state={isOpen ? 'open' : 'ready'}>
      {isOpen ? (
        <Item variant="outline" size="sm" className="flex-nowrap bg-card">{inside}</Item>
      ) : (
        <Item asChild variant="outline" size="sm" className="w-full flex-nowrap bg-card text-left hover:bg-accent/50">
          <button type="button" onClick={() => chat.open(item.id!, card.current)} data-testid="document-card-open">{inside}</button>
        </Item>
      )}
    </div>
  );
}

/** A document in the reply that wrote it, as one line: being written, then what was changed, and the way to open it. */
export function DocumentLineInReply({ item, turnId }: { item: WrittenInReply; turnId?: string | null }) {
  const chat = React.useContext(DocumentsInChat);
  const card = React.useRef<HTMLDivElement>(null);
  const deleted = isGone(item, chat);
  const change = item.id && turnId && !item.writing ? chat?.change(turnId, item.id) : undefined;
  if (isCard(item, chat)) return null;
  const title = nameOf(item, chat);
  const Icon = deleted ? Trash2 : change?.undone ? Undo2 : Check;
  const icon = item.writing ? (
    <Loader2 className="mt-0.5 size-4 shrink-0 animate-spin text-primary motion-reduce:animate-none" aria-hidden />
  ) : (
    <Icon className={deleted || change?.undone ? 'mt-0.5 size-4 shrink-0' : 'mt-0.5 size-4 shrink-0 text-success-text'} aria-hidden />
  );
  const version = item.version ? `Version ${item.version}` : '';
  const open = item.id && chat && chat.openId !== item.id && !deleted && (
    <ChatButton variant="outline" onClick={() => chat.open(item.id!, card.current)} data-testid="document-line-open">
      Open
    </ChatButton>
  );
  return (
    <div ref={card} tabIndex={-1} role="group" aria-label={title} className="outline-none" data-testid="document-line" data-state={item.writing ? 'writing' : 'ready'}>
      {change && !deleted && chat ? (
        // The Undo button leaves once used, so focus stays on the line.
        chat.detail(change, { icon, title, version, open, onUndone: () => card.current?.focus() })
      ) : (
        <div role="status">
          <FinishedLine icon={icon} line={deleted ? `${title} was deleted` : item.writing ? `Writing ${title}…` : `Updated ${title}`} action={open} />
        </div>
      )}
    </div>
  );
}
