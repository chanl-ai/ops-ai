'use client';

import type { FormEvent, ReactNode } from 'react';
import { LoadingButton } from '@/components/shared/loading-button';
import { type Cell, LockNote } from '@/components/shared/locked-reason';
import { useIsSample } from '@/components/shared/sample-data';
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '@/components/ui/card';
import { useCanCheck } from '@/hooks/me-queries';

/**
 * One setting, one card, one Save. The footer carries the constraint or a link on the left and the Save on the right.
 * `cell` names the permission the service checks on save: a person without it sees the controls off and, in place of
 * Save, a lock with the reason from GET /v1/me/why (the permission, the roles that hold it, whom to ask), so no page
 * writes a role's name. `locked` overrides the check where the page decides it some other way.
 * A setting another person depends on commits here, never inside a page-wide form.
 */
export function SettingCard({
  id,
  title,
  description,
  children,
  help,
  aside,
  onSave,
  saving,
  dirty = true,
  saveLabel = 'Save',
  cell,
  locked: lockedProp,
  footerEnd,
  tone,
}: {
  id?: string;
  title: ReactNode;
  description?: ReactNode;
  /** The control. */
  children?: ReactNode;
  /** Left side of the footer: the constraint ("Use 32 characters at most.") or a link. */
  help?: ReactNode;
  /** Right side of the header, such as an avatar. */
  aside?: ReactNode;
  onSave?: () => void | Promise<void>;
  saving?: boolean;
  dirty?: boolean;
  saveLabel?: string;
  /** The permission the service checks when this setting is saved; the card locks itself without it. */
  cell?: Cell & { everyTeam?: boolean };
  locked?: boolean;
  /** Replaces the Save button (a gated card puts its price and action here). */
  footerEnd?: ReactNode;
  tone?: 'default' | 'danger';
}) {
  const can = useCanCheck();
  const allowed = cell ? can(cell.area, cell.action, cell.everyTeam) : true;
  // Until the person's permissions load the card stays locked with neither Save nor lock, so nothing flashes.
  const locked = lockedProp ?? allowed !== true;
  // The reason shows only for a permission lock; a card locked for another cause (sample data) says nothing it cannot back.
  const showLock = !!cell && allowed === false;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!locked && dirty) void onSave?.();
  };
  // A sample card offers no Save or action at all: a control that cannot store anything reads as broken when it is
  // only switched off.
  const sample = useIsSample();
  const hasFooter = help || ((footerEnd || onSave || locked) && !sample);
  return (
    <form id={id} onSubmit={submit} className="scroll-mt-20" data-testid={id ? `setting-${id}` : undefined}>
      <Card className={tone === 'danger' ? 'gap-0 border-destructive/40' : 'gap-0'}>
        <CardHeader className="flex flex-row items-start justify-between gap-4 pb-4">
          <div className="grid min-w-0 gap-1.5">
            <CardTitle className="text-base">{title}</CardTitle>
            {description && <CardDescription>{description}</CardDescription>}
          </div>
          {aside}
        </CardHeader>
        {children && (
          <CardContent className="pb-6">
            <fieldset disabled={locked} className="contents">
              {children}
            </fieldset>
          </CardContent>
        )}
        {hasFooter && (
          <CardFooter className="flex flex-wrap items-center justify-between gap-3 border-t bg-muted/40 px-6 py-3">
            <div className="min-w-0 text-xs text-muted-foreground">{help}</div>
            {sample ? null : footerEnd ??
              (locked ? (
                showLock && cell ? <LockNote area={cell.area} action={cell.action} everyTeam={cell.everyTeam} className="max-w-md" /> : null
              ) : onSave ? (
                <LoadingButton type="submit" size="sm" isLoading={saving} disabled={!dirty}>
                  {saveLabel}
                </LoadingButton>
              ) : null)}
          </CardFooter>
        )}
      </Card>
    </form>
  );
}
