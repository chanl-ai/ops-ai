import { usePathname } from 'next/navigation';

import { useFlagState } from '@/hooks/flag-queries';
import { useIsMobile } from '@/hooks/use-mobile';

/**
 * Whether the chat's own title bar carries the app header's trigger, search and notifications, so the page draws one
 * bar and the messages get the height. The chat pages only (All chats keeps its header), from tablet width up (a phone
 * keeps both rows), and only with area tabs off, because the area tabs live in the app header.
 */
export function useChatBarFolded(): boolean {
  const pathname = usePathname();
  const areaTabs = useFlagState('area_tabs');
  const mobile = useIsMobile();
  const onChat = pathname === '/chat' || (pathname.startsWith('/chat/') && pathname !== '/chat/conversations');
  return onChat && areaTabs === 'off' && !mobile;
}
