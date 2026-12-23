'use client';

import * as React from 'react';
import { useParams, useRouter } from 'next/navigation';

import { PageLayout } from '@/components/page-layout';
import { useCollapsedSidebar } from '@/components/shared/collapsed-sidebar';
import { LeaveGuard } from '@/components/shared/leave-guard';
import { NewerCopyNotice } from '@/components/shared/newer-copy-notice';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { DefinitionEditor } from '@/components/workflows/definition-editor/definition-editor';
import { ReviewNotice } from '@/components/shared/review-notice';
import { IdleScheduleNotices } from '@/components/workflows/definition-editor/schedule-panel';
import { SaveState } from '@/components/shared/save-state';
import { workflowHeader } from '@/components/workflows/definition-editor/editor-shell';
import { useWorkingCopy } from '@/components/workflows/definition-editor/use-working-copy';
import { useCan, useCanBuild, useMe, useMyPermissions, useWorkspaceIdentity } from '@/hooks/me-queries';
import { useDefinition, useDefinitionChecks, useNodeTypes, usePublishWorkingCopy, useSetDefinitionPaused, useStartEngineRun, useStartWorkflow } from '@/hooks/engine-queries';
import type { DefinitionValidation, DefinitionView, EngineNodeType, OutdatedCopy } from '@/lib/types/engine';

const layout = {
  // The canvas fills what is left of the window under the header, so the page itself does not scroll.
  className: 'min-h-0 pb-4',
  contentClassName: 'flex min-h-0 flex-col gap-3',
};

export default function WorkflowDefinitionPage() {
  const { id } = useParams<{ id: string }>();
  const definition = useDefinition(id);
  const nodeTypes = useNodeTypes();
  // Until the person's rights are read the canvas would be read-only, and a drag on it would do nothing.
  const mayEdit = useCan('workflows', 'edit');
  const rightsFailed = useMyPermissions().isError;
  const rightsPending = mayEdit === undefined && !rightsFailed;
  // The canvas needs the width; the sidebar comes back as it was when the person leaves the page.
  useCollapsedSidebar();
  const header = { ...workflowHeader(id, definition.data), ...layout };

  if (definition.data && nodeTypes.data && !definition.isError && !rightsPending) return <CanvasTab view={definition.data} types={nodeTypes.data} />;
  return (
    <PageLayout {...header}>
      {definition.isPending || nodeTypes.isPending ? (
        <PageSkeleton statCards={0} tableRows={8} showToolbar />
      ) : definition.isError ? (
        <QueryError what="this workflow" error={definition.error} back={{ label: 'Back to workflows', href: '/build/workflows' }} onRetry={() => definition.refetch()} retrying={definition.isFetching} />
      ) : nodeTypes.isError ? (
        <QueryError what="step types" error={nodeTypes.error} onRetry={() => nodeTypes.refetch()} retrying={nodeTypes.isFetching} />
      ) : (
        <PageSkeleton statCards={0} tableRows={8} showToolbar />
      )}
    </PageLayout>
  );
}

/**
 * The canvas over the workflow's working copy: every change saves itself without making a version,
 * the header says where the save stands and how many problems remain, and leaving with a change not yet saved saves
 * it first. Publish makes the version.
 */
function CanvasTab({ view, types }: { view: DefinitionView; types: EngineNodeType[] }) {
  const id = view.workflowId;
  const router = useRouter();
  const canBuild = useCanBuild('workflows');
  const canPublish = useCan('workflows', 'publish');
  // A copy made on a version older than one saved outside the editor since is kept: nothing saves over it until the
  // person chooses to start from the newer version, and they may open their copy read-only to copy their changes out.
  const [startedFresh, setStartedFresh] = React.useState(false);
  const [showingMine, setShowingMine] = React.useState(false);
  const outdated = canBuild && !startedFresh ? (view.outdatedCopy ?? null) : null;
  const mine = outdated && showingMine ? outdated : null;
  // Starting fresh replaces the outdated copy, so the first save names it (the server keeps it until a save does).
  const kept = startedFresh ? (view.outdatedCopy ?? null) : null;
  const copy = useWorkingCopy(view, canBuild && !outdated, kept?.digest);
  const myEmail = useMe().data?.user.email;
  // Named unless it is the person's own; without their email (off platform sign-in) it is named too.
  const theirs = outdated && outdated.updatedBy !== myEmail ? outdated.updatedBy : null;
  // Before the first change there is no working copy, so the stored version's checks are read once.
  const stored = useDefinitionChecks(view.workingCopy ? undefined : view.definition, view.digest);
  const checks = copy.checks ?? view.workingCopy?.checks ?? null;
  const validation: DefinitionValidation | null = checks ? { ok: !checks.some((c) => c.level === 'error'), workflowId: id, digest: null, checks } : (stored.data ?? null);
  const { mutateAsync: startAsync } = useStartEngineRun();
  const { mutateAsync: startByFormAsync } = useStartWorkflow();
  const { mutateAsync: publishAsync } = usePublishWorkingCopy(id);
  const { mutateAsync: pauseAsync, isPending: pausing } = useSetDefinitionPaused(id);
  // The canvas runs to the bottom of the page.
  const header = { ...workflowHeader(id, view), ...layout, className: 'min-h-0 pb-0' };
  // The canvas opens on the copy read when the page opened (or reloaded). A save puts the saved copy in the cache;
  // handing it back to the editor would lay the steps out again and remount it, closing the open step mid-edit.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const opened = React.useMemo(() => mine?.definition ?? view.workingCopy?.definition ?? view.definition, [copy.revision, !!mine]);

  const startRun = React.useCallback(
    async (input: Record<string, unknown>, mode: 'live' | 'test') => {
      // Starting a run leaves the page in code, which the leave guard cannot hold: the change waiting for autosave is
      // stored first, or it was dropped with the page.
      if (copy.unsaved) await copy.saveNow();
      const run = await startAsync({ workflowId: id, input, mode });
      router.push(`/build/runs/${run.runId}`);
    },
    [startAsync, id, router, copy],
  );
  const startByHand = React.useCallback(
    async (values: Record<string, unknown>, mode: 'live' | 'test') => {
      // Starting a run leaves the page in code, which the leave guard cannot hold: the change waiting for autosave is
      // stored first, or it was dropped with the page.
      if (copy.unsaved) await copy.saveNow();
      const run = await startByFormAsync({ workflowId: id, values, mode });
      router.push(`/build/runs/${run.runId}`);
    },
    [startByFormAsync, id, router, copy],
  );
  // The publish reads the newest copy the cache holds, so a save that landed after the page opened is the one published.
  const viewRef = React.useRef(view);
  viewRef.current = view;
  const me = useWorkspaceIdentity()?.user.email;
  const requestPublish = React.useCallback((note: string) => publishAsync({ view: viewRef.current, note }), [publishAsync]);

  return (
    <>
      <LeaveGuard unsaved={canBuild && copy.unsaved} failed={copy.state === 'failed'} autosave={copy.leave} />
      <DefinitionEditor
        key={`${id}-${copy.revision}-${mine ? 'mine' : 'newest'}`}
        definition={opened}
        types={types}
        validation={validation}
        validateError={stored.isError ? (stored.error as Error).message : null}
        onChange={copy.onChange}
        changed={!!view.workingCopy || copy.unsaved}
        saving={copy.unsaved}
        saveState={canBuild ? <SaveState compact status={copy.state} detail={copy.stale ?? copy.error} onRetry={copy.retry} /> : undefined}
        save={canBuild ? { onSave: copy.saveNow, disabled: !copy.unsaved || !!copy.stale, saving: copy.state === 'saving', failed: copy.state === 'failed' } : undefined}
        startRun={startRun}
        startByHand={startByHand}
        lifecycle={view}
        savedDigest={view.saveBase?.digest}
        requestPublish={requestPublish}
        setPaused={pauseAsync}
        pausing={pausing}
        readOnly={!canBuild || !!outdated}
        canPublish={canPublish}
        frame={({ actions, canvas }) => (
          <PageLayout {...header} actions={actions}>
            {outdated && (
              <NewerCopyNotice
                testId="definition-outdated-copy"
                title="A newer version was saved outside the editor"
                copyOpen={!!mine}
                onToggleCopy={() => setShowingMine((v) => !v)}
                openLabel={theirs ? 'Open their copy' : 'Open my copy'}
                closeLabel={`Show version ${outdated.newerVersion}`}
                actions={
                  <Button size="sm" onClick={() => (setShowingMine(false), setStartedFresh(true))} data-testid="definition-outdated-reload">
                    {theirs ? 'Replace theirs' : 'Reload'}
                  </Button>
                }
              >
                <p>
                  {outdatedNote(outdated, theirs)} Nothing is saved until you choose. Reload to start from it, or copy {theirs ? 'their' : 'your'} changes first. {mine ? `You are looking at ${theirs ? 'their' : 'your'} copy; it cannot be edited.` : `You are looking at version ${outdated.newerVersion}.`}
                </p>
              </NewerCopyNotice>
            )}
            <IdleScheduleNotices workflowId={id} schedules={view.schedules} />
            {/* The step sheet fills a phone screen and is not modal, so the notice floats above it there to stay reachable. */}
            {copy.stale && (
              <Alert data-testid="definition-stale" className="max-md:fixed max-md:inset-x-2 max-md:top-2 max-md:z-[60] max-md:w-auto max-md:shadow-lg">
                <AlertTitle>Your change was not saved</AlertTitle>
                <AlertDescription>
                  <p>{copy.stale} Nothing more is saved from this page until you reload. Reloading shows their copy; your unsaved change on this page is dropped.</p>
                  <Button variant="outline" size="sm" className="mt-2" onClick={() => void copy.reload()} disabled={copy.reading} data-testid="definition-stale-reload">
                    Reload
                  </Button>
                </AlertDescription>
              </Alert>
            )}
            <ReviewNotice
              testId="definition-review-notice"
              reviewId={view.review?.id ?? null}
              version={view.review?.version ?? view.version}
              canWithdraw={!!me && view.review?.requestedBy === me}
              onSendAgain={() => requestPublish('Sent again')}
            />
            {canvas}
          </PageLayout>
        )}
      />
    </>
  );
}

/** Who saved the newer version and when, and whose unpublished changes are kept, for the outdated copy's notice. */
function outdatedNote(c: OutdatedCopy, theirs: string | null): string {
  const at = c.newerAt ? new Date(c.newerAt) : null;
  const when = at && !Number.isNaN(at.getTime()) ? ` at ${at.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}` : '';
  const whose = theirs ? `${theirs}'s unpublished changes` : 'your unpublished changes';
  return `${c.newerBy || 'Someone'} saved version ${c.newerVersion}${when}; ${whose}, made on version ${c.baseVersion}, are kept.`;
}
