'use client';

import * as React from 'react';

import { WhatsNew } from '@/components/shared/whats-new';
import { SidebarTrigger } from '@/components/ui/sidebar';
import { useChatBarFolded } from '@/components/shell/chat-bar-folded';
import { cn } from '@/lib/utils';
import { HeaderNotifications } from '@/app/_shell/header-notifications';
import { HeaderSearch } from '@/app/_shell/header-search';

/**
 * The title row of every chat page. When the app header is folded into it (see useChatBarFolded) the row also holds the
 * sidebar trigger first and the header's search, what's new and notifications before its own actions.
 */
export function ChatBar({ children, className }: { children: React.ReactNode; className?: string }) {
  const folded = useChatBarFolded();
  return (
    <header className={cn('flex min-h-12 gap-2 border-b px-3', folded ? 'items-center py-1' : 'items-center py-2', className)} data-chat-bar={folded ? 'folded' : undefined}>
      {folded && <SidebarTrigger className="-ml-1 shrink-0" />}
      {children}
    </header>
  );
}

/** Search, what's new and notifications, in the folded bar only; place it before the row's own actions. */
export function ChatBarTools() {
  if (!useChatBarFolded()) return null;
  return (
    <div className="flex shrink-0 items-center gap-1">
      <HeaderSearch />
      <WhatsNew />
      <HeaderNotifications />
    </div>
  );
}
