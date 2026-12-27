'use client';

import * as React from 'react';
import { Info, Lock } from 'lucide-react';

import { actionLabel, areaLabel } from '@/components/access/access-words';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { useWhy } from '@/hooks/me-queries';
import { cn } from '@/lib/utils';

/** A list in words: "A", "A and B", "A, B and C". */
const words = (xs: string[]) => (xs.length <= 1 ? (xs[0] ?? '') : `${xs.slice(0, -1).join(', ')} and ${xs[xs.length - 1]}`);

/** The permission a locked control needs, as the services check it: an area and an action (`settings.manage`). */
export type Cell = { area: string; action: string };
/** A cell written as the services name it, `area.action` (a policy's `changedBy`). */
export const cellOf = (name: string): Cell => {
  const i = name.lastIndexOf('.');
  return { area: name.slice(0, i), action: name.slice(i + 1) };
};

/**
 * Why the signed-in person may not take `area.action` here, in one line, from the same check the services run (GET
 * /v1/me/why): the service's own refusal where it gives one, else the permission in the roles page's words and the
 * roles that hold it, then who in the team can give roles. Asked only while `enabled`, so an unlocked control costs
 * no request; until the answer arrives it names the permission alone, so no page writes a role's name. `everyTeam` is a
 * workspace-wide cell: the answer for the acting team does not decide it, so only the permission and whom to ask are said.
 */
export function useLockReason(area: string, action: string, enabled = true, everyTeam = false): string {
  const why = useWhy(area, action, enabled);
  const w = why.data;
  const what = `${actionLabel(action)} on ${areaLabel(area)}`;
  const ask = w?.askable.length ? ` Ask ${words(w.askable.slice(0, 3))}.` : '';
  if (everyTeam) return `Needs ${what} in every team.${ask}`;
  if (!w) return `Needs ${what}.`;
  if (w.refusedBy?.reason) return w.refusedBy.code === 'own_request' ? w.refusedBy.reason : `${w.refusedBy.reason}${ask}`;
  const roles = w.roles.length ? `; the ${words(w.roles.map((r) => r.name))} ${w.roles.length === 1 ? 'role has' : 'roles have'} it` : '';
  return `Needs ${what}${roles}.${ask}`;
}

/**
 * The lock beside a setting the person can see but not change: a lock icon and the reason from `useLockReason`.
 * Settings cards and rows draw it in place of Save, and a read-only page draws it once at the top.
 */
export function LockNote({ area, action, everyTeam, className }: Cell & { everyTeam?: boolean; className?: string }) {
  const reason = useLockReason(area, action, true, everyTeam);
  return (
    <span className={cn('flex items-start gap-1.5 text-xs text-muted-foreground', className)} data-testid="setting-lock" data-cell={`${area}.${action}`}>
      <Lock className="mt-0.5 size-3.5 shrink-0" aria-hidden /> <span>{reason}</span>
    </span>
  );
}

/**
 * A control the signed-in person may not use: shown disabled, with an ⓘ that says why in one line (`useLockReason`).
 * `compact` is for a header of one row: below 1280px a lock stands in for both, and still says why.
 */
export function LockedReason({ area, action, label, size = 'default', compact = false }: { area: string; action: string; label: string; size?: 'default' | 'sm'; compact?: boolean }) {
  const reason = useLockReason(area, action);
  return (
    <span className="flex items-center gap-1.5">
      <Button size={size} disabled className={compact ? 'max-xl:hidden' : undefined} data-testid={`locked-${area}-${action}`}>
        {label}
      </Button>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button variant="ghost" size="icon" className="size-8" aria-label={`Why can't I ${label.toLowerCase()}?`} data-testid="locked-why">
            {compact && <Lock className="size-4 xl:hidden" />}
            <Info className={cn('size-4', compact && 'max-xl:hidden')} />
          </Button>
        </TooltipTrigger>
        <TooltipContent side="bottom" className="max-w-72" data-testid="locked-why-text">
          {reason}
        </TooltipContent>
      </Tooltip>
    </span>
  );
}
