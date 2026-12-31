import { FileText } from 'lucide-react';

import { ChatButton } from '@/components/shared/chat-button';
import { useWrittenItem } from '@/hooks/written-queries';
import type { ItemInChat } from '@/lib/written/in-chat';

/** The way back to the chat's document on a narrow screen, above the message box: its name and how much is left. */
export function DocumentStrip({ item, onOpen }: { item: ItemInChat; onOpen: () => void }) {
  const read = useWrittenItem(item.id, item.revision).data;
  const left = read?.toFill?.count;
  return (
    <ChatButton variant="outline" className="mb-2 w-full justify-start font-normal" onClick={onOpen} data-testid="chat-document-open">
      <FileText aria-hidden />
      <span className="truncate font-medium">{read?.title ?? item.title ?? 'Document'}</span>
      {!!left && <span className="shrink-0 text-xs text-warning-text tabular-nums">{left} left</span>}
      <span className="ml-auto shrink-0 text-primary">Open</span>
    </ChatButton>
  );
}
