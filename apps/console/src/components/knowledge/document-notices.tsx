'use client';

import * as React from 'react';
import { AlertTriangle, Copy, History, MinusCircle, PauseCircle } from 'lucide-react';

import { toastSync } from '@/components/knowledge/sync-toast';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { LoadingButton } from '@/components/shared/loading-button';
import { useSyncSource } from '@/hooks/knowledge-queries';
import { useCan } from '@/hooks/me-queries';
import type { ItemWithDetail } from '@/lib/types/knowledge';

import { documentCore, type CoreNotice } from './document-core';
import { TrustBadges, TrustNotices } from './document-trust';
import { FreshnessBadge, ItemStatusBadge, SensitivityBadge } from './knowledge-meta';

const ICON: Record<CoreNotice['kind'], React.ReactNode> = {
  failed: <AlertTriangle className="size-4" />,
  answering: <History className="size-4" />,
  held: <PauseCircle className="size-4" />,
  excluded: <MinusCircle className="size-4" />,
  duplicate: <Copy className="size-4" />,
  warning: <AlertTriangle className="size-4" />,
  superseded: <History className="size-4" />,
};

/** The status, sensitivity, freshness, verified and version badges of a document; the sheet's tags and the page's line. */
export function DocumentBadges({ item }: { item: Pick<ItemWithDetail, 'status' | 'sensitivity' | 'reviewBy' | 'freshness' | 'verified' | 'version' | 'state' | 'staleReason' | 'reviewDue'> }) {
  return (
    <span className="flex flex-wrap items-center gap-1.5" data-testid="document-badges">
      <ItemStatusBadge status={item.status} />
      <SensitivityBadge level={item.sensitivity} />
      {item.staleReason !== 'Review overdue' && item.freshness !== 'no_schedule' && <FreshnessBadge reviewBy={item.reviewBy} freshness={item.freshness} />}
      <TrustBadges item={item} />
    </span>
  );
}

/** Why a document was not read or is not searched, drawn from `documentCore` in the sheet and on the page alike. A read
 * that failed offers Retry to a person who may edit knowledge: it syncs the document's source and reads its failed
 * documents again. */
export function DocumentNotices({ item, onOpenItem }: { item: ItemWithDetail; onOpenItem?: (id: string) => void }) {
  const sync = useSyncSource();
  const canEdit = useCan('knowledge', 'edit') === true;
  const { notices } = documentCore(item);
  if (!notices.length) return <TrustNotices item={item} />;
  return (
    <>
    <TrustNotices item={item} />
    <div className="flex flex-col gap-3" data-testid="document-notices">
      {notices.map((n) => (
        <Alert key={n.kind} variant={n.kind === 'failed' ? 'destructive' : 'default'} data-testid={`document-notice-${n.kind}`}>
          {ICON[n.kind]}
          <AlertTitle>{n.title}</AlertTitle>
          <AlertDescription className="flex flex-col items-start gap-2">
            <p>{n.body}</p>
            {n.retry && canEdit && (
              <LoadingButton size="sm" variant="outline" isLoading={sync.isPending} data-testid="document-retry" onClick={() => toastSync(sync.mutateAsync({ id: item.sourceId, opts: { retry: true } }), 'Retrying…', 'Couldn’t retry')}>
                Retry
              </LoadingButton>
            )}
            {n.kind === 'duplicate' && onOpenItem && item.duplicateOf && (
              <Button size="sm" variant="outline" onClick={() => onOpenItem(item.duplicateOf!)}>
                Open copy
              </Button>
            )}
          </AlertDescription>
        </Alert>
      ))}
    </div>
    </>
  );
}
