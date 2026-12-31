'use client';

import * as React from 'react';
import { toast } from 'sonner';

import { DialogShell } from '@/components/shared/dialog-shell';
import { LoadingButton } from '@/components/shared/loading-button';
import { Button } from '@/components/ui/button';
import { useDetachSource } from '@/hooks/knowledge-queries';
import { useSticky } from '@/hooks/use-sticky';
import type { KbSourceView, KnowledgeBaseDetail } from '@/lib/types/knowledge';

/**
 * Asks before a source leaves the knowledge base, and says what goes with it. Opened from a row of the Sources tab, or
 * from an uploaded document's row on the Documents tab, since uploads have no row under Sources.
 */
export function DetachSourceDialog({ kb, source, onClose }: { kb: KnowledgeBaseDetail; source: KbSourceView | null; onClose: () => void }) {
  const detach = useDetachSource(kb.id);
  const shown = useSticky(source);
  const lastWithPublicLink = kb.sources.length === 1 && kb.access.publicLink.enabled;
  return (
    <DialogShell
      open={!!source}
      onOpenChange={(o) => !o && onClose()}
      size="sm"
      title={lastWithPublicLink ? 'Can’t detach the last source' : `Detach ${shown?.source.name}?`}
      description={
        lastWithPublicLink
          ? 'A knowledge base with a public link must keep at least one source. Turn the link off or attach another source first.'
          : `All of its documents leave ${kb.name}. The source and its items are kept${shown && shown.source.usedByKbIds.length <= 1 ? '; no other knowledge base reads it' : ''}.`
      }
      footer={
        <div className="flex w-full justify-end gap-2">
          <Button variant="outline" onClick={onClose} disabled={detach.isPending}>
            {lastWithPublicLink ? 'Close' : 'Cancel'}
          </Button>
          {!lastWithPublicLink && (
            <LoadingButton
              variant="destructive"
              isLoading={detach.isPending}
              onClick={async () => {
                const d = source!;
                try {
                  await detach.mutateAsync(d.sourceId);
                  toast.success(`Detached ${d.source.name}`);
                  onClose();
                } catch (e) {
                  toast.error('Couldn’t detach', { description: (e as Error).message });
                }
              }}
            >
              Detach
            </LoadingButton>
          )}
        </div>
      }
    >
      <p className="text-sm text-muted-foreground">Agents citing {kb.name} stop finding this source’s documents.</p>
    </DialogShell>
  );
}
