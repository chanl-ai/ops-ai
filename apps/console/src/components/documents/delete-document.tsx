'use client';

import { toast } from 'sonner';

import { DeleteDialog } from '@/components/shared/delete-dialog';
import { deletedNotice, isOffered, useRemove, useUndelete } from '@/hooks/written-queries';
import { broughtBack, wayBack } from '@/lib/written/deleted';

/**
 * Asks before a document is deleted and says whether it can be brought back. `before` stores what is still typed and
 * stops the delete when it cannot.
 */
export function DeleteDocument({ item, open, onOpenChange, before, onDeleted }: { item: { id: string; title: string; restoreDays?: number };open: boolean; onOpenChange: (open: boolean) => void; before?: () => Promise<boolean>; onDeleted?: () => void }) {
  const remove = useRemove();
  const undelete = useUndelete();
  // No promise of a way back where the console has no control that gives one.
  const restorable = isOffered('undelete');
  const back = () => undelete.mutateAsync(item.id).then(
    () => toast.success(`Brought back “${item.title}”`),
    (e: Error) => toast.error('Couldn’t bring it back', { description: e.message }),
  );
  const confirm = async () => {
    if (before && !(await before())) return void toast.error('Your last change is not saved yet', { description: 'Save it or settle it first, then delete.' });
    let until: string | null = null;
    try {
      until = (await remove.mutateAsync(item.id)).restorableUntil;
    } catch (e) {
      return void toast.error('Couldn’t delete', { description: (e as Error).message });
    }
    onOpenChange(false);
    // With a way back it stays until it is dismissed, so there is time to take it.
    if (restorable) toast('Deleted', { id: deletedNotice(item.id), description: `“${item.title}” ${broughtBack(until)}`, duration: Infinity, closeButton: true, action: { label: 'Undo', onClick: () => void back() } });
    else toast('Deleted', { description: `“${item.title}” left the Library.` });
    onDeleted?.();
  };
  return (
    <DeleteDialog
      open={open}
      onOpenChange={onOpenChange}
      entityType="document"
      entityName={item.title}
      description="It leaves the Library, and a chat that used it shows it as deleted. The document’s words stay in those chats."
      wayBack={restorable ? wayBack(item.restoreDays) : 'You can’t bring it back in the app yet.'}
      isLoading={remove.isPending}
      onConfirm={confirm}
      testIdPrefix="document"
    />
  );
}
