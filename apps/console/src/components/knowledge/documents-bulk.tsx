'use client';

import * as React from 'react';
import { toast } from 'sonner';

import { BulkConfirmDialog, BulkFieldDialog, SelectedList } from '@/components/shared/bulk';
import { ConfirmActionDialog } from '@/components/shared/confirm-action-dialog';
import { FormField } from '@/components/shared/form-field';
import { Input } from '@/components/ui/input';
import { useBulkDocuments, useKnowledgeLookups } from '@/hooks/knowledge-queries';
import { useSticky } from '@/hooks/use-sticky';
import { plural } from '@/lib/format';
import type { BulkDocumentsInput, BulkDocumentsResult } from '@/lib/types/knowledge';

export type BulkAsk = { action: BulkDocumentsInput['action']; rows: { id: string; title: string }[] };

const DONE: Record<BulkDocumentsInput['action'], string> = { verify: 'verified', owner: 'given an owner', review: 'given a review date', retire: 'retired', restore: 'restored' };

/** The bulk action that asks for an owner (not the Owner role). */
const GIVE_OWNER: BulkAsk['action'] = 'owner';

/** One toast for a bulk action: how many changed, how many were skipped, and why for each of those. */
function report(action: BulkDocumentsInput['action'], res: BulkDocumentsResult) {
  const skipped = res.results.filter((r) => !r.ok);
  const why = skipped.slice(0, 3).map((r) => `${r.title}: ${r.message}`);
  if (skipped.length > 3) why.push(`and ${skipped.length - 3} more`);
  const title = `${res.done} ${DONE[action]}${skipped.length ? `, ${skipped.length} skipped` : ''}`;
  if (skipped.length) toast.warning(title, { description: why.join('\n'), duration: 8000 });
  else toast.success(title);
}

/** The dialogs behind the Documents tab's bulk bar. */
export function DocumentsBulk({ ask, onClose, onDone }: { ask: BulkAsk | null; onClose: () => void; onDone: () => void }) {
  const bulk = useBulkDocuments();
  const lookups = useKnowledgeLookups(ask?.action === GIVE_OWNER);
  const shown = useSticky(ask);
  const [date, setDate] = React.useState('');
  React.useEffect(() => {
    if (ask) setDate('');
  }, [ask]);
  const names = (shown?.rows ?? []).map((r) => r.title);
  const count = plural(names.length, 'document');
  const run = async (extra: Partial<BulkDocumentsInput> = {}) => {
    if (!ask) return;
    const res = await bulk.mutateAsync({ ids: ask.rows.map((r) => r.id), action: ask.action, ...extra });
    report(ask.action, res);
    onDone();
  };
  const fail = (e: Error) => toast.error('Couldn’t change the documents', { description: e.message });
  const close = (o: boolean) => !o && onClose();
  return (
    <>
      <BulkFieldDialog
        open={ask?.action === GIVE_OWNER}
        onOpenChange={close}
        title="Set document owner"
        description="The owner answers for what a document says."
        fieldLabel="Owner"
        options={lookups.data?.owners ?? []}
        names={names}
        confirmLabel="Set owner"
        isPending={bulk.isPending}
        onConfirm={(owner) => run({ owner })}
      />
      <ConfirmActionDialog
        open={ask?.action === 'review'}
        onOpenChange={close}
        title={`Set review dates on ${count}`}
        note="This runs as soon as you confirm."
        consequence="Each document is due for review on this date. Leave it empty to take the date off."
        confirmLabel="Set date"
        runsNow
        isPending={bulk.isPending}
        onConfirm={() => run(date ? { reviewDue: date } : {})}
      >
        <FormField id="bulk-review-date" label="Review date">
          <Input id="bulk-review-date" data-testid="bulk-review-date" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        </FormField>
        <SelectedList names={names} />
      </ConfirmActionDialog>
      <ConfirmActionDialog
        open={ask?.action === 'retire'}
        onOpenChange={close}
        title={`Retire ${count}?`}
        note="This runs as soon as you confirm."
        consequence="They leave search and answers. You can restore them from the Retired view."
        confirmLabel="Retire"
        destructive
        runsNow
        isPending={bulk.isPending}
        onConfirm={() => run()}
      >
        <SelectedList names={names} />
      </ConfirmActionDialog>
      <BulkConfirmDialog
        open={ask?.action === 'verify' || ask?.action === 'restore'}
        onOpenChange={close}
        title={shown?.action === 'restore' ? `Restore ${count}?` : `Verify ${count}?`}
        description={shown?.action === 'restore' ? 'They come back into search and answers.' : 'You confirm they are correct today.'}
        names={names}
        confirmLabel={shown?.action === 'restore' ? 'Restore' : 'Verify'}
        isPending={bulk.isPending}
        onConfirm={() => run().catch(fail)}
      />
    </>
  );
}
