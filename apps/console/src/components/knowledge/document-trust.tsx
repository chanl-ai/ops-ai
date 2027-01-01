'use client';

import * as React from 'react';
import { AlertTriangle, Archive, ArchiveRestore, BadgeCheck, CircleOff, Download, Flag, MessageCircleQuestion, MoreHorizontal, type LucideIcon } from 'lucide-react';
import { toast } from 'sonner';

import { DialogShell } from '@/components/shared/dialog-shell';
import { ConfirmActionDialog } from '@/components/shared/confirm-action-dialog';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { Row, Rows, Section } from '@/components/shared/surface';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { Textarea } from '@/components/ui/textarea';
import { useFlagItem, useMarkOutdated, useRestoreItem, useRetireItem, useSettleFlag, useVerifyItem } from '@/hooks/knowledge-queries';
import { useCan, useMe } from '@/hooks/me-queries';
import { dateOnly, daysAgo, shortDate } from '@/lib/format';
import type { ItemWithDetail } from '@/lib/types/knowledge';

import { StatusBadge } from './knowledge-meta';

type Trusted = Pick<ItemWithDetail, 'state' | 'verified'> & Partial<Pick<ItemWithDetail, 'staleReason' | 'reviewDue'>>;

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
      {item.state === 'retired' && <StatusBadge tone="warn" icon={Archive} label="Retired" />}
      {outdated && <StatusBadge tone="bad" icon={CircleOff} label="Outdated" />}
      {item.state === 'check_requested' && <StatusBadge tone="warn" icon={MessageCircleQuestion} label="Check requested" />}
      {expired && <StatusBadge tone="warn" icon={AlertTriangle} label="Verification expired" />}
      {item.verified && !expired && !outdated && item.state !== 'retired' && <StatusBadge tone="good" icon={BadgeCheck} label="Verified" />}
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
        <Input id="verify-until" data-testid="verify-until" type="date" value={until} onChange={(e) => setUntil(e.target.value)} />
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
      description="The document shows in the owner’s Needs my check view."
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
          <Textarea id="flag-note" data-testid="flag-note" placeholder="e.g. The fee changed in January" rows={3} value={note} onChange={(e) => setNote(e.target.value)} />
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

interface MenuAction {
  label: string;
  icon: LucideIcon;
  onSelect: () => void;
  testId: string;
  disabled?: boolean;
  destructive?: boolean;
}

/** The menu entry that downloads a document's original file. */
export const downloadAction = (download: { go: (fileId: string, name: string) => Promise<void>; isPending: boolean }, fileId: string, name: string): MenuAction => ({
  label: 'Download original',
  icon: Download,
  testId: 'document-download',
  disabled: download.isPending,
  onSelect: () => void download.go(fileId, name),
});

/**
 * Verify as a button and every other action in the More menu, with the page's own actions in `more` beside them. Flag is
 * the one action of a person who may only read, so for them it is the button.
 */
export function DocumentTrustActions({ item, size, more = [] }: { item: ItemWithDetail; size?: 'sm'; more?: MenuAction[] }) {
  const canEdit = useCan('knowledge', 'edit') === true;
  const canRead = useCan('knowledge', 'view') === true;
  const me = useMe().data?.user.email;
  // One open flag a person: theirs is listed above, and a second would say the same thing twice.
  const flagged = !!me && item.openFlags.some((f) => f.raisedBy === me);
  const verify = useVerifyItem();
  const outdated = useMarkOutdated();
  const retire = useRetireItem();
  const [open, setOpen] = React.useState<'verify' | 'flag' | 'outdated' | 'retire' | null>(null);
  const close = (o: boolean) => !o && setOpen(null);
  // A retired document offers only Restore, which its banner holds, and the page's own actions.
  const retired = item.state === 'retired';
  const edits: (MenuAction | false)[] =
    canEdit && !retired
      ? [
          canRead && { label: flagged ? 'Already flagged' : 'Flag', icon: Flag, testId: 'document-flag', disabled: flagged, onSelect: () => setOpen('flag') },
          !!item.verified && {
            label: 'Remove verification',
            icon: BadgeCheck,
            testId: 'document-unverify',
            disabled: verify.isPending,
            onSelect: () => verify.mutate({ id: item.id, verified: false }, { onSuccess: () => toast.success('Verification removed'), onError: (e) => toast.error('Couldn’t update verification', { description: e.message }) }),
          },
          item.state !== 'outdated' && { label: 'Mark outdated', icon: CircleOff, testId: 'document-mark-outdated', onSelect: () => setOpen('outdated') },
          { label: 'Retire document', icon: Archive, testId: 'document-retire', onSelect: () => setOpen('retire') },
        ]
      : [];
  const menu = [...more.filter((m) => !m.destructive), ...edits.filter((m) => m !== false)];
  const danger = more.filter((m) => m.destructive);
  const row = (m: MenuAction) => (
    <DropdownMenuItem key={m.label} variant={m.destructive ? 'destructive' : 'default'} disabled={m.disabled} onSelect={m.onSelect} data-testid={m.testId}>
      <m.icon className="size-4" /> {m.label}
    </DropdownMenuItem>
  );
  return (
    <>
      {canEdit && !retired && (
        <Button size={size} variant="outline" data-testid="document-verify" onClick={() => setOpen('verify')}>
          <BadgeCheck className="size-4" /> Verify
        </Button>
      )}
      {!canEdit && canRead && !retired && (
        <Button size={size} variant="outline" data-testid="document-flag" disabled={flagged} onClick={() => setOpen('flag')}>
          <Flag className="size-4" /> {flagged ? 'Already flagged' : 'Flag'}
        </Button>
      )}
      {menu.length + danger.length > 0 && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button size="icon" variant="outline" className={size === 'sm' ? 'size-8' : undefined} aria-label="More actions" data-testid="document-more">
              <MoreHorizontal className="size-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {menu.map(row)}
            {menu.length > 0 && danger.length > 0 && <DropdownMenuSeparator />}
            {danger.map(row)}
          </DropdownMenuContent>
        </DropdownMenu>
      )}
      <ConfirmActionDialog
        open={open === 'retire'}
        onOpenChange={close}
        title={`Retire ${item.title}?`}
        note="This runs as soon as you confirm."
        consequence="Use this when nobody needs the document. It moves to the Retired view and Restore brings it back. If it is only out of date, use Mark outdated."
        confirmLabel="Retire"
        destructive
        runsNow
        isPending={retire.isPending}
        onConfirm={() => retire.mutateAsync(item.id).then(() => void toast.success(`Retired ${item.title}`, { description: 'It left search and answers. Restore brings it back.' }))}
      />
      <VerifyDialog item={item} open={open === 'verify'} onOpenChange={close} />
      <FlagDialog item={item} open={open === 'flag'} onOpenChange={close} />
      <ConfirmActionDialog
        open={open === 'outdated'}
        onOpenChange={close}
        title="Mark this document outdated?"
        note="Use this when what it says is no longer true."
        consequence="It leaves search and answers unless a base keeps outdated documents. It stays in the Documents list, and Verify brings it back."
        confirmLabel="Mark outdated"
        runsNow
        isPending={outdated.isPending}
        onConfirm={() => outdated.mutateAsync({ id: item.id, note: '' }).then(() => void toast.success(`Marked ${item.title} outdated`, { description: 'Verify brings it back.' }))}
      />
    </>
  );
}

/** The outdated banner and the open flags, above the document. */
export function TrustNotices({ item }: { item: ItemWithDetail }) {
  const canEdit = useCan('knowledge', 'edit') === true;
  const settle = useSettleFlag();
  const restore = useRestoreItem();
  const flags = item.openFlags ?? [];
  if (item.state !== 'outdated' && item.state !== 'retired' && !flags.length) return null;
  const decide = (id: string, status: 'resolved' | 'dismissed') => settle.mutate({ id, status }, { onError: (e) => toast.error('Couldn’t update the flag', { description: e.message }) });
  return (
    <div className="flex flex-col gap-3">
      {item.state === 'retired' && (
        <Alert data-testid="document-retired">
          <Archive className="size-4" />
          <AlertTitle>
            Retired{item.retiredAt ? ` on ${dateOnly(item.retiredAt.slice(0, 10))}` : ''}
            {item.retiredByName ? ` by ${item.retiredByName}` : ''}
          </AlertTitle>
          <AlertDescription>
            <p>Search and answers no longer use this document.</p>
            {canEdit && (
              <LoadingButton
                size="sm"
                variant="outline"
                className="mt-2"
                data-testid="document-restore"
                isLoading={restore.isPending}
                onClick={() => restore.mutate(item.id, { onSuccess: () => toast.success('Restored'), onError: (e) => toast.error('Couldn’t restore the document', { description: e.message }) })}
              >
                <ArchiveRestore className="size-4" /> Restore
              </LoadingButton>
            )}
          </AlertDescription>
        </Alert>
      )}
      {item.state === 'outdated' && (
        <Alert data-testid="document-outdated">
          <CircleOff className="size-4" />
          <AlertTitle>Outdated</AlertTitle>
          <AlertDescription>
            {item.outdatedStillUsed
              ? 'What it says is no longer true. It is still used in search and answers where Leave out outdated documents is off.'
              : 'What it says is no longer true, so search and answers leave it out. It stays in the Documents list and Verify brings it back.'}{' '}
            To put away a document nobody needs, use Retire instead.
          </AlertDescription>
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
