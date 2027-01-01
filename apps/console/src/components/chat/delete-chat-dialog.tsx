'use client';

import { useRouter } from 'next/navigation';
import { toast } from 'sonner';

import { DeleteDialog } from '@/components/shared/delete-dialog';
import { useDeleteThread } from '@/hooks/chat-queries';
import { useSticky } from '@/hooks/use-sticky';
import { askFirst, heldByPage } from '@/lib/leave';
import type { ChatThreadRow } from '@/lib/types/chat';

export type ChatToDelete = Pick<ChatThreadRow, 'id' | 'title'>;

/** Asks before `chat` is deleted. When it is the chat on screen, `openId`, the person goes to the list of chats after. */
export function DeleteChatDialog({ chat, openId, onClose }: { chat: ChatToDelete | null; openId?: string | null; onClose: () => void }) {
  const router = useRouter();
  const remove = useDeleteThread();
  const shown = useSticky(chat);

  const confirm = async () => {
    const { id, title } = chat!;
    const open = id === openId;
    const drop = async (asked: boolean) => {
      try {
        await remove.mutateAsync(id);
        toast.success(`Deleted ${title}`);
        onClose();
        if (open && (asked || !heldByPage('/chat'))) router.push('/chat');
      } catch (e) {
        toast.error(`Couldn’t delete ${title}`, { description: (e as Error).message });
      }
    };
    if (!open) return drop(false);
    // Deleting the open chat leaves the document beside it, which saves or asks before anything is deleted.
    if (askFirst('/chat', drop)) onClose();
  };

  return (
    <DeleteDialog
      open={!!chat}
      onOpenChange={(o) => !o && onClose()}
      entityType="chat"
      entityName={shown?.title}
      description="The conversation and its messages are deleted. Decisions made from its widgets stay on their reviews and in the audit trail."
      isLoading={remove.isPending}
      onConfirm={confirm}
    />
  );
}
