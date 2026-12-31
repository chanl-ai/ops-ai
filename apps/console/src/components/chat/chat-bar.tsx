import * as React from 'react';

import type { BarSlots } from '@/components/documents/document-pane';
import { SidebarTrigger } from '@/components/ui/sidebar';
import { cn } from '@/lib/utils';

/** The places in the bar that an open document fills (components/documents/document-pane.tsx), and what sets them. */
export function useBarSlots() {
  const [title, setTitle] = React.useState<HTMLElement | null>(null);
  const [actions, setActions] = React.useState<HTMLElement | null>(null);
  const [end, setEnd] = React.useState<HTMLElement | null>(null);
  const slots: BarSlots = { title, actions, end };
  return { slots, refs: { title: setTitle, actions: setActions, end: setEnd } };
}

/**
 * The chat page's one 48px row, across the chat and the document beside it. It shows one title: the open document's,
 * else the chat's (`children`). `sidebar` draws the sidebar's trigger, on a page with no site header.
 */
export function ChatBar({
  sidebar,
  controls,
  menu,
  document,
  children,
}: {
  sidebar?: boolean;
  controls?: React.ReactNode;
  /** The more menu, before the button that closes the document. */
  menu?: React.ReactNode;
  document?: { open: boolean; refs: ReturnType<typeof useBarSlots>['refs'] };
  children: React.ReactNode;
}) {
  return (
    <header className="flex h-12 shrink-0 items-center gap-1 border-b px-1 sm:gap-2 sm:px-3" data-testid="chat-bar">
      {sidebar && <SidebarTrigger />}
      {document && <div ref={document.refs.title} className={cn('min-w-0 flex-1 items-center gap-2', document.open ? 'flex' : 'hidden')} />}
      {!document?.open && <div className="flex min-w-0 flex-1 items-center gap-2">{children}</div>}
      {controls}
      {document && <div ref={document.refs.actions} className="flex shrink-0 items-center empty:hidden" />}
      {menu}
      {document && <div ref={document.refs.end} className="flex shrink-0 items-center empty:hidden" />}
    </header>
  );
}
