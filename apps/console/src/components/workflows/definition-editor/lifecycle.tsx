'use client';

import * as React from 'react';
import Link from 'next/link';
import { Info, MoreHorizontal, Pause, Play, Rocket, Save, UserCheck } from 'lucide-react';

import { LockedReason, useLockReason } from '@/components/shared/locked-reason';
import { DialogShell } from '@/components/shared/dialog-shell';
import { CopyId } from '@/components/shared/setting/copy-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import type { DefinitionStage, DefinitionView } from '@/lib/types/engine';
import { cn } from '@/lib/utils';

const STAGE_LABEL: Record<DefinitionStage, string> = { draft: 'Draft', in_review: 'In review', live: 'Live', paused: 'Paused', superseded: 'Superseded' };
const STAGE_TONE: Record<DefinitionStage, string> = {
  draft: 'border-border bg-muted text-muted-foreground',
  in_review: 'border-warning/40 bg-warning/10 text-warning-text',
  live: 'border-success/40 bg-success/10 text-success-text',
  paused: 'border-warning/40 bg-warning/10 text-warning-text',
  superseded: 'border-border text-muted-foreground',
};

export function StageBadge({ stage, testId }: { stage: DefinitionStage; testId?: string }) {
  return (
    <Badge variant="outline" className={cn('font-normal', STAGE_TONE[stage])} data-testid={testId} data-stage={stage}>
      {STAGE_LABEL[stage]}
    </Badge>
  );
}

export type Lifecycle = Pick<DefinitionView, 'name' | 'definition' | 'version' | 'stage' | 'liveVersion' | 'paused' | 'review' | 'startForm'> & { digest?: string };

const TONE = 'font-normal';
const WARN = cn(TONE, STAGE_TONE.paused);

/**
 * What runs and what waits, in at most two badges. The first is about live runs: Live, Paused or Not live yet, with the
 * live version's number. The second is about work not live: a version in review, which links to it, or unpublished changes.
 * The box carries the stage of the version on screen. On a phone the second is an icon for a review and is left out for
 * unpublished changes, which Publish beside it already shows.
 */
export function WorkflowBadges({ view, changed }: { view: Pick<DefinitionView, 'stage' | 'liveVersion' | 'paused' | 'review'>; changed: boolean }) {
  const { stage, liveVersion, paused, review } = view;
  return (
    <span className="flex items-center gap-1.5" data-testid="definition-stage" data-stage={stage}>
      {liveVersion === null ? (
        <Badge variant="outline" className={cn(TONE, STAGE_TONE.draft)}>
          Not live yet
        </Badge>
      ) : (
        <Badge variant="outline" className={cn(TONE, STAGE_TONE[paused ? 'paused' : 'live'])} data-testid="definition-live-chip">
          {paused ? 'Paused' : 'Live'} v{liveVersion}
        </Badge>
      )}
      {review ? (
        <Badge variant="outline" className={WARN} asChild>
          <Link href={`/work/tasks?review=${encodeURIComponent(review.id)}`} title={`Version ${review.version} is waiting in Reviews`} data-testid="definition-review-link">
            <UserCheck className="sm:hidden" aria-hidden />
            <span className="max-sm:sr-only">In review v{review.version}</span>
          </Link>
        </Badge>
      ) : (
        // A saved draft newer than the live version is unpublished too; with nothing live, the first badge says it.
        (changed || (stage === 'draft' && liveVersion !== null)) && (
          <Badge variant="outline" className={cn(WARN, 'max-sm:hidden')} data-testid="definition-unpublished">
            Unpublished
          </Badge>
        )
      )}
    </span>
  );
}

/** The version on screen and, when another one is live, that one: "Version 8 · Draft · version 7 is live". */
function statusLine({ version, stage, liveVersion, paused }: Lifecycle): string {
  const other = liveVersion !== null && liveVersion !== version ? ` · version ${liveVersion} ${paused ? 'is paused' : 'is live'}` : '';
  return `Version ${version} · ${STAGE_LABEL[stage]}${other}`;
}

/** The menu item that opened a dialog is gone when the dialog closes, so focus goes back to the menu's button. */
const focusOn = (button: React.RefObject<HTMLButtonElement | null>) => (e: Event) => {
  e.preventDefault();
  button.current?.focus();
};

/**
 * The header's More actions menu, on every tab of a workflow and for everyone who may view it: where the versions stand in
 * words, the page's own items, and About with the description and the digest that pins exactly what runs.
 */
export function WorkflowMenu({ lifecycle, note, children, buttonRef }: { lifecycle: Lifecycle; note?: string; children?: React.ReactNode; /** For a dialog that one of `children` opens. */ buttonRef?: React.RefObject<HTMLButtonElement | null> }) {
  const ownRef = React.useRef<HTMLButtonElement>(null);
  const button = buttonRef ?? ownRef;
  const [about, setAbout] = React.useState(false);
  const { description } = lifecycle.definition;
  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button ref={button} type="button" variant="outline" size="sm" aria-label="More actions" title="More actions" data-testid="definition-more">
            <MoreHorizontal />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="max-w-72">
          <DropdownMenuLabel className="font-normal text-muted-foreground" data-testid="definition-lifecycle">
            {statusLine(lifecycle)}
            {note ? ` · ${note}` : ''}
          </DropdownMenuLabel>
          {children}
          <DropdownMenuItem onSelect={() => setAbout(true)} data-testid="definition-about">
            <Info /> About
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <DialogShell open={about} onOpenChange={setAbout} onCloseAutoFocus={focusOn(button)} size="sm" title={lifecycle.name || lifecycle.definition.name} description={statusLine(lifecycle)}>
        <div className="flex flex-col gap-4 text-sm" data-testid="definition-about-panel">
          <p className="break-words whitespace-pre-line">{(typeof description === 'string' && description) || 'No description.'}</p>
          {lifecycle.digest && (
            <div className="text-xs text-muted-foreground">
              <div className="flex items-center gap-2">
                Digest <CopyId value={lifecycle.digest} label="digest" />
              </div>
              <p className="mt-1">Runs pin this digest, so a run always replays the exact steps it started on.</p>
            </div>
          )}
        </div>
      </DialogShell>
    </>
  );
}

/** You can view the workflow and not change it; its menu says who does. */
export function ViewOnlyBadge() {
  return (
    <Badge variant="outline" title="You can view this workflow; builders change it." data-testid="definition-view-only">
      View only
    </Badge>
  );
}

/**
 * What can move the versions: publish the working copy (or the newest draft), and in the menu pause or resume live runs. A
 * version in review is linked from the badges. Publish is greyed out only while a change is being saved, so the version and the
 * preview are made from what is on screen; otherwise its dialog lists what stops it.
 */
export function LifecycleActions({
  lifecycle,
  changed,
  saving = false,
  onPublish,
  onSetPaused,
  pausing,
  canPublish = true,
  problemsNote,
  save,
  onStartRun,
}: {
  lifecycle: Lifecycle;
  /** The working copy differs from the newest version. */
  changed: boolean;
  /** A change on screen is not saved yet. */
  saving?: boolean;
  /** False when the person may not publish workflows: Publish shows locked with the reason, as on an agent. */
  canPublish?: boolean;
  onPublish: () => void;
  onSetPaused: (paused: boolean) => Promise<unknown>;
  pausing: boolean;
  /** What the checks came to, for the menu: the header's chip is hidden below 1280px while there is nothing to read. */
  problemsNote?: string;
  /** Save now, in the menu at every width. On a phone Start run and Publish join it while a save has `failed`. */
  save?: { onSave: () => void; disabled?: boolean; saving?: boolean; failed?: boolean };
  onStartRun: () => void;
}) {
  const [confirm, setConfirm] = React.useState<'pause' | 'resume' | null>(null);
  const [error, setError] = React.useState<string>();
  const { stage, liveVersion, paused, review } = lifecycle;
  const publishable = !review && (changed || stage === 'draft');
  const failed = !!save?.failed;
  const locked = useLockReason('workflows', 'publish', !canPublish && failed);
  const publishBlocked = saving || !canPublish;
  const menuButton = React.useRef<HTMLButtonElement>(null);
  return (
    <>
      {publishable && (
        <span className={cn('contents', failed && 'max-sm:hidden')}>
          {!canPublish ? (
            <LockedReason area="workflows" action="publish" label="Publish" size="sm" compact />
          ) : (
            <Button type="button" size="sm" onClick={onPublish} disabled={saving} title={saving ? 'Saving your change first' : 'Publish'} data-testid="definition-publish">
              <Rocket /> <span className="max-xl:sr-only">Publish</span>
            </Button>
          )}
        </span>
      )}
      <WorkflowMenu lifecycle={lifecycle} note={problemsNote} buttonRef={menuButton}>
        {save && (
          <DropdownMenuItem onSelect={save.onSave} disabled={save.disabled || save.saving} data-testid="definition-save-menu">
            <Save /> Save now
          </DropdownMenuItem>
        )}
        {failed && (
          <DropdownMenuItem className="sm:hidden" onSelect={onStartRun} data-testid="definition-start-run-menu">
            <Play /> Start run
          </DropdownMenuItem>
        )}
        {failed && publishable && (
          // Marked disabled by hand: the arrow keys skip a `disabled` item, and its reason would never be read out.
          <DropdownMenuItem
            className="sm:hidden"
            aria-disabled={publishBlocked || undefined}
            data-disabled={publishBlocked ? '' : undefined}
            onSelect={(e) => (publishBlocked ? e.preventDefault() : onPublish())}
            data-testid="definition-publish-menu"
          >
            <Rocket />
            <span>
              Publish
              {publishBlocked && <span className="block text-xs">{canPublish ? 'Your change is not saved yet.' : locked}</span>}
            </span>
          </DropdownMenuItem>
        )}
        {liveVersion !== null && (
          <DropdownMenuItem onSelect={() => setConfirm(paused ? 'resume' : 'pause')} data-testid={paused ? 'definition-resume-menu' : 'definition-pause-menu'}>
            {paused ? <Play /> : <Pause />} {paused ? 'Resume' : 'Pause'}
          </DropdownMenuItem>
        )}
      </WorkflowMenu>
      <DialogShell
        open={confirm !== null}
        onOpenChange={(o) => {
          if (!o) {
            setConfirm(null);
            setError(undefined);
          }
        }}
        onCloseAutoFocus={focusOn(menuButton)}
        size="sm"
        title={confirm === 'pause' ? 'Pause live runs' : 'Resume live runs'}
        description={
          confirm === 'pause'
            ? `New live runs of version ${liveVersion} are refused until you resume. Runs under way finish on their version, and test runs still start.`
            : `New live runs start again on version ${liveVersion}.`
        }
        footer={
          <>
            <Button type="button" variant="outline" onClick={() => setConfirm(null)} disabled={pausing}>
              Cancel
            </Button>
            <LoadingButton
              type="button"
              isLoading={pausing}
              loadingText={confirm === 'pause' ? 'Pausing…' : 'Resuming…'}
              data-testid="definition-pause-confirm"
              onClick={async () => {
                try {
                  await onSetPaused(confirm === 'pause');
                  setConfirm(null);
                } catch (e) {
                  setError(e instanceof Error ? e.message : 'Nothing changed');
                }
              }}
            >
              {confirm === 'pause' ? 'Pause' : 'Resume'}
            </LoadingButton>
          </>
        }
      >
        {error ? <p className="text-sm text-destructive-text">{error}</p> : <p className="text-sm text-muted-foreground">Only the live version is affected; drafts and versions in review are not.</p>}
      </DialogShell>
    </>
  );
}
