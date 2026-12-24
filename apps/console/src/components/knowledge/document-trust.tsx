'use client';

import * as React from 'react';
import { AlertTriangle, BadgeCheck, CircleOff, Flag, MessageCircleQuestion } from 'lucide-react';
import { toast } from 'sonner';

import { DialogShell } from '@/components/shared/dialog-shell';
import { ConfirmActionDialog } from '@/components/shared/confirm-action-dialog';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { Row, Rows, Section } from '@/components/shared/surface';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { Textarea } from '@/components/ui/textarea';
import { useFlagItem, useMarkOutdated, useSettleFlag, useVerifyItem } from '@/hooks/knowledge-queries';
import { useCan } from '@/hooks/me-queries';
import { dateOnly, daysAgo, shortDate } from '@/lib/format';
import type { ItemWithDetail } from '@/lib/types/knowledge';

import { StatusBadge } from './knowledge-meta';

type Trusted = Pick<ItemWithDetail, 'state' | 'staleReason' | 'verified' | 'reviewDue'>;

const KINDS = [
  { value: 'outdated', label: 'Outdated', hint: 'What it says is no longer true.' },
  { value: 'check', label: 'Check', hint: 'Someone should look at it.' },
] as const;

/** Verified, outdated, expired, asked about or past review: the document's trust badges. */
export function TrustBadges({ item }: { item: Trusted }) {
  const outdated = item.state === 'outdated';
  const expired = item.state === 'verification_expired';
  return (
    <>
      {outdated && <StatusBadge tone="bad" icon={CircleOff} label="Outdated" />}
      {item.state === 'check_requested' && <StatusBadge tone="warn" icon={MessageCircleQuestion} label="Check requested" />}
      {expired && <StatusBadge tone="warn" icon={AlertTriangle} label="Verification expired" />}
      {item.verified && !expired && !outdated && <StatusBadge tone="good" icon={BadgeCheck} label="Verified" />}
      {item.staleReason === 'Review overdue' && !outdated && <StatusBadge tone="warn" icon={AlertTriangle} label="Stale: review overdue" />}
      {item.verified && !expired && !outdated && item.reviewDue && <span className="text-xs text-muted-foreground">Review due {dateOnly(item.reviewDue)}</span>}
    </>
  );
}

function VerifyDialog({ item, open, onOpenChange }: { item: ItemWithDetail; open: boolean; onOpenChange: (open: boolean) => void }) {
  const verify = useVerifyItem();
  const [until, setUntil] = React.useState('');
  React.useEffect(() => {
    if (open) setUntil('');
  }, [open]);
  return (
    <DialogShell
      open={open}
      onOpenChange={(o) => !verify.isPending && onOpenChange(o)}
      size="sm"
      title="Verify this document"
      description="You confirm it is correct today."
      footer={
        <div className="flex w-full justify-end gap-2">
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={verify.isPending}>
            Cancel
          </Button>
          <LoadingButton
            isLoading={verify.isPending}
            data-testid="document-verify-confirm"
            onClick={() =>
              verify.mutate(
                { id: item.id, verified: true, until: until || undefined },
                {
                  onSuccess: (saved) => {
                    toast.success(saved.reviewDue ? `Review due ${dateOnly(saved.reviewDue)}.` : 'Verified');
                    onOpenChange(false);
                  },
                  onError: (e) => toast.error('Couldn’t verify the document', { description: e.message }),
                },
              )
            }
          >
            Verify
          </LoadingButton>
        </div>
      }
    >
      <FormField id="verify-until" label="Review date" hint="Leave it empty to use the base’s review period.">
        <Input id="verify-until" type="date" value={until} onChange={(e) => setUntil(e.target.value)} />
      </FormField>
    </DialogShell>
  );
}

function FlagDialog({ item, open, onOpenChange }: { item: ItemWithDetail; open: boolean; onOpenChange: (open: boolean) => void }) {
  const flag = useFlagItem();
  const [kind, setKind] = React.useState<'outdated' | 'check'>('outdated');
  const [note, setNote] = React.useState('');
  const reset = flag.reset;
  React.useEffect(() => {
    if (!open) return;
    setKind('outdated');
    setNote('');
    reset();
  }, [open, reset]);
  return (
    <DialogShell
      open={open}
      onOpenChange={(o) => !flag.isPending && onOpenChange(o)}
      size="sm"
      title="Flag this document"
      description="The owner is told."
      footer={
        <div className="flex w-full justify-end gap-2">
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={flag.isPending}>
            Cancel
          </Button>
          <LoadingButton isLoading={flag.isPending} data-testid="document-flag-confirm" onClick={() => flag.mutate({ id: item.id, kind, note }, { onSuccess: () => onOpenChange(false) })}>
            Flag
          </LoadingButton>
        </div>
      }
    >
      <div className="flex flex-col gap-4">
        <RadioGroup value={kind} onValueChange={(v) => setKind(v as 'outdated' | 'check')} aria-label="What is wrong">
          {KINDS.map((k) => (
            <div key={k.value} className="flex items-start gap-2">
              <RadioGroupItem value={k.value} id={`flag-${k.value}`} className="mt-0.5" />
              <Label htmlFor={`flag-${k.value}`} className="flex flex-col items-start gap-0.5">
                <span>{k.label}</span>
                <span className="text-xs font-normal text-muted-foreground">{k.hint}</span>
              </Label>
            </div>
          ))}
        </RadioGroup>
        <FormField id="flag-note" label="Note">
          <Textarea id="flag-note" rows={3} value={note} onChange={(e) => setNote(e.target.value)} />
        </FormField>
        {flag.isError && (
          <Alert variant="destructive">
            <AlertTriangle className="size-4" />
            <AlertTitle>Couldn’t add the flag</AlertTitle>
            <AlertDescription>{flag.error.message} Your note is kept.</AlertDescription>
          </Alert>
        )}
      </div>
    </DialogShell>
  );
}

/** Verify and Mark outdated for who may change knowledge; Flag for anyone who may read it. */
export function DocumentTrustActions({ item, size }: { item: ItemWithDetail; size?: 'sm' }) {
  const canEdit = useCan('knowledge', 'edit') === true;
  const canRead = useCan('knowledge', 'view') === true;
  const verify = useVerifyItem();
  const outdated = useMarkOutdated();
  const [open, setOpen] = React.useState<'verify' | 'flag' | 'outdated' | null>(null);
  const close = (o: boolean) => !o && setOpen(null);
  return (
    <>
      {canEdit && (
        <Button size={size} variant="outline" data-testid="document-verify" onClick={() => setOpen('verify')}>
          <BadgeCheck className="size-4" /> Verify
        </Button>
      )}
      {canEdit && item.verified && (
        <LoadingButton
          size={size}
          variant="outline"
          isLoading={verify.isPending && !open}
          onClick={() => verify.mutate({ id: item.id, verified: false }, { onSuccess: () => toast.success('Verification removed'), onError: (e) => toast.error('Couldn’t update verification', { description: e.message }) })}
        >
          Remove verification
        </LoadingButton>
      )}
      {canRead && (
        <Button size={size} variant="outline" data-testid="document-flag" onClick={() => setOpen('flag')}>
          <Flag className="size-4" /> Flag
        </Button>
      )}
      {canEdit && item.state !== 'outdated' && (
        <Button size={size} variant="outline" data-testid="document-mark-outdated" onClick={() => setOpen('outdated')}>
          <CircleOff className="size-4" /> Mark outdated
        </Button>
      )}
      <VerifyDialog item={item} open={open === 'verify'} onOpenChange={close} />
      <FlagDialog item={item} open={open === 'flag'} onOpenChange={close} />
      <ConfirmActionDialog
        open={open === 'outdated'}
        onOpenChange={close}
        title="Mark this document outdated?"
        note="Use this when what it says is no longer true."
        consequence="It leaves search and answers, stays in the Documents list, and Verify brings it back."
        confirmLabel="Mark outdated"
        runsNow
        isPending={outdated.isPending}
        onConfirm={() => outdated.mutateAsync({ id: item.id, note: '' })}
      />
    </>
  );
}

/** The outdated banner and the open flags, above the document. */
export function TrustNotices({ item }: { item: ItemWithDetail }) {
  const canEdit = useCan('knowledge', 'edit') === true;
  const settle = useSettleFlag();
  const flags = item.openFlags ?? [];
  if (item.state !== 'outdated' && !flags.length) return null;
  const decide = (id: string, status: 'resolved' | 'dismissed') => settle.mutate({ id, status }, { onError: (e) => toast.error('Couldn’t update the flag', { description: e.message }) });
  return (
    <div className="flex flex-col gap-3">
      {item.state === 'outdated' && (
        <Alert data-testid="document-outdated">
          <CircleOff className="size-4" />
          <AlertTitle>Outdated</AlertTitle>
          <AlertDescription>What it says is no longer true, so search and answers leave it out. It stays in the Documents list and Verify brings it back.</AlertDescription>
        </Alert>
      )}
      {flags.length > 0 && (
        <Section title="Open flags" actions={<span className="text-xs text-muted-foreground tabular-nums">{flags.length} open</span>} flush>
          <Rows testId="document-flags">
            {flags.map((f) => (
              <Row
                key={f.id}
                wrap
                title={f.kind === 'outdated' ? 'Outdated' : 'Check requested'}
                description={`${f.raisedByName} · ${daysAgo(f.raisedAt)}`}
                trailing={
                  canEdit && (
                    <>
                      <Button size="sm" variant="outline" disabled={settle.isPending} onClick={() => decide(f.id, 'resolved')}>
                        Resolve
                      </Button>
                      <Button size="sm" variant="ghost" disabled={settle.isPending} onClick={() => decide(f.id, 'dismissed')}>
                        Dismiss
                      </Button>
                    </>
                  )
                }
              >
                {f.note && <p className="text-sm break-words">{f.note}</p>}
              </Row>
            ))}
          </Rows>
        </Section>
      )}
    </div>
  );
}
