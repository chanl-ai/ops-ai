'use client';

/** Over a document deleted elsewhere while words typed in it are not stored: they stay until it is brought back. */
import { toast } from 'sonner';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { isOffered, useUndelete } from '@/hooks/written-queries';

export function DeletedNotice({ id, save }: { id: string; save: () => Promise<boolean> }) {
  const undelete = useUndelete();
  // Waited for here: the notice may be gone by the time the document reads as back.
  const bringBack = () => undelete.mutateAsync(id).then(save, (e: Error) => toast.error('Couldn’t bring it back', { description: e.message }));
  return (
    <Alert variant="destructive" className="mx-auto mb-3 max-w-4xl" data-testid="document-deleted-unsaved">
      <AlertTitle>This document was deleted</AlertTitle>
      <AlertDescription className="space-y-2">
        {/* The bar above already says the words are only on this page. */}
        <p>Bringing it back saves them.</p>
        {isOffered('undelete') && (
          <Button type="button" variant="outline" size="sm" disabled={undelete.isPending} onClick={() => void bringBack()} data-testid="document-deleted-bring-back">
            Bring back
          </Button>
        )}
      </AlertDescription>
    </Alert>
  );
}
