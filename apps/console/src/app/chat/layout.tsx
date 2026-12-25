'use client';

import { usePathname } from 'next/navigation';

import { FOLD_BELOW, useSidebarFoldsWhenNarrow } from '@/components/shared/collapsed-sidebar';
import { useFlagState } from '@/hooks/flag-queries';

import { ChatListColumn } from './_parts/chat-list-column';
import { chatListPlace } from './_parts/chat-list';

/**
 * The chat pages: with the one sidebar (area tabs off) the person's chats sit in a column beside the conversation; with
 * area tabs on they stay in the main sidebar and this adds nothing. All chats is a table page and gets no column.
 */
export default function ChatSectionLayout({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const place = chatListPlace(useFlagState('area_tabs'), pathname);
  // Held here, not by the page, so a sidebar the person opens stays open as they move between chats. With area tabs on
  // the chats are listed in the sidebar itself, so it is left alone.
  useSidebarFoldsWhenNarrow(FOLD_BELOW, place === 'column');
  if (place !== 'column') return <>{children}</>;
  return (
    <div className="flex min-w-0">
      <ChatListColumn />
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}
