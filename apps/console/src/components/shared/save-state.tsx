'use client';

import * as React from 'react';
import { AlertTriangle, Check, CircleDashed, Loader2, RotateCcw } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { type Gate, newGate, type SaveStatus, settle } from '@/lib/save-state-gate';
import { cn } from '@/lib/utils';

export type { SaveStatus };

/** The state to show: follows `want`, but never flashes Saving… for a quick save (lib/save-state-gate.ts). */
export function useSettledStatus(want: SaveStatus): SaveStatus {
  const gate = React.useRef<Gate>(newGate(want));
  const [, tick] = React.useState(0);
  const { shown, wakeAt } = settle(gate.current, want, Date.now());
  React.useEffect(() => {
    if (wakeAt === null) return;
    const t = setTimeout(() => tick((n) => n + 1), Math.max(0, wakeAt - Date.now()));
    return () => clearTimeout(t);
  });
  return shown;
}

const LABEL: Record<SaveStatus, string> = { saved: 'Saved', unsaved: 'Unsaved', saving: 'Saving…', failed: 'Not saved', stale: 'Not saved' };

/**
 * The one save status in a record page's header: Saved, Unsaved, Saving… or Not saved (with Retry when it can).
 * A fixed width so the buttons after it do not move when the word changes. `compact` is for a header of one row: below
 * 1024px a save that is well shows as its icon, and Retry is an icon below 1280px; the words stay for a screen reader.
 * Retry sits outside the live region, so a change of state reads out the state alone.
 */
export function SaveState({ status, detail, onRetry, retryStale = false, compact = false, className }: { status: SaveStatus; detail?: string | null; onRetry?: () => void; retryStale?: boolean; compact?: boolean; className?: string }) {
  const shown = useSettledStatus(status);
  const bad = shown === 'failed' || shown === 'stale';
  const canRetry = (shown === 'failed' || (shown === 'stale' && retryStale)) && !!onRetry;
  return (
    <span
      data-testid="save-state"
      data-state={shown}
      title={detail ?? undefined}
      className={cn('inline-flex h-9 w-28 shrink-0 sm:w-36 items-center justify-end gap-1.5 whitespace-nowrap text-sm', compact && 'h-8 w-auto text-xs sm:w-auto', bad ? 'text-destructive-text' : 'text-muted-foreground', className)}
    >
      <span role="status" className="inline-flex items-center gap-1.5">
        {shown === 'saving' ? <Loader2 className="size-3.5 animate-spin" /> : bad ? <AlertTriangle className={cn('size-3.5', compact && canRetry && 'max-sm:hidden')} /> : shown === 'saved' ? <Check className="size-3.5" /> : compact ? <CircleDashed className="size-3.5 lg:hidden" /> : null}
        {compact ? <span className={canRetry ? undefined : bad ? 'max-sm:sr-only' : 'max-lg:sr-only'}>{LABEL[shown]}</span> : LABEL[shown]}
      </span>
      {canRetry && (
        <Button type="button" variant={compact ? 'outline' : 'ghost'} size="sm" onClick={onRetry} title={compact ? 'Retry' : undefined} aria-label={compact ? 'Not saved, retry' : undefined} data-testid="save-state-retry">
          <RotateCcw className="size-3.5" /> {compact ? <span className="max-xl:sr-only">Retry</span> : 'Retry'}
        </Button>
      )}
    </span>
  );
}
