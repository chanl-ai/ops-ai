'use client';

import * as React from 'react';
import { toast } from 'sonner';

import type { OpenDocument } from '@/components/chat/citation-popover';

import { documentCore } from '@/components/knowledge/document-core';
import { DocumentSheet } from '@/components/knowledge/document-sheet';
import type { DetailSheetNavigation } from '@/components/shared/detail-sheet';
import { useItem, useKnowledgeLookups, useDeleteItem, useSetItemOwner, useVerifyItem } from '@/hooks/knowledge-queries';
import { ApiError } from '@/lib/api/contract';
import type { CitedPiece } from '@/lib/types/knowledge';

/** The document a citation opened, and where in it: `open` goes to a citation's `onOpenDocument`, `panel` to `DocumentPanel`. */
export function useOpenDocument() {
  const [doc, setDoc] = React.useState<{ id: string; page?: number; piece?: CitedPiece } | null>(null);
  const open: OpenDocument = (id, page, piece) => setDoc({ id, page, piece });
  return { open, panel: { itemId: doc?.id ?? null, page: doc?.page, piece: doc?.piece, onClose: () => setDoc(null), onOpenItem: (id: string) => setDoc({ id }) } };
}

/** Loads one item and wires the document sheet's actions; shared by a knowledge base's Documents tab and a source's Items tab. */
/** `page` and `piece`: open on the cited piece, or the passages of the cited page, as a citation names them. */
export function DocumentPanel({ itemId, page, piece, onClose, navigation, onOpenItem }: { itemId: string | null; page?: number; piece?: CitedPiece; onClose: () => void; navigation?: DetailSheetNavigation; onOpenItem?: (id: string) => void }) {
  const item = useItem(itemId);
  const lookups = useKnowledgeLookups(itemId !== null);
  const verify = useVerifyItem();
  const owner = useSetItemOwner();
  const remove = useDeleteItem();
  const busy = verify.isPending || owner.isPending;
  const it = item.data;
  const fail = (what: string) => (e: Error) => toast.error(`Couldn’t ${what}`, { description: e.message });

  return (
    <DocumentSheet
      open={!!itemId}
      onOpenChange={(o) => !o && onClose()}
      item={it && it.id === itemId ? it : undefined}
      page={page}
      piece={piece}
      loading={item.isPending}
      error={item.isError ? documentCore.refusal(item.error instanceof ApiError ? item.error.status : 0) : undefined}
      navigation={navigation}
      owners={lookups.data?.owners ?? []}
      busy={busy}
      onVerify={(verified) =>
        it &&
        verify.mutate(
          { id: it.id, verified },
          { onSuccess: () => toast.success(verified ? 'Marked verified' : 'Verification removed', { description: verified ? 'Review-by date moved to 90 days from today.' : it.title }), onError: fail('update verification') },
        )
      }
      onSetOwner={async (o) => {
        if (!it) return;
        await owner.mutateAsync({ id: it.id, owner: o });
        toast.success(`Owner set to ${o}`);
      }}
      onDelete={async () => {
        if (!it) return;
        try {
          await remove.mutateAsync(it.id);
        } catch (e) {
          fail('delete the document')(e as Error);
          throw e;
        }
        toast.success('Document deleted', { description: it.title });
        onClose();
      }}
      onOpenItem={onOpenItem}
    />
  );
}
