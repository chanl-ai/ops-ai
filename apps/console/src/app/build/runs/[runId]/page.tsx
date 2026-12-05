'use client';

import * as React from 'react';
import Link from 'next/link';
import { useParams } from 'next/navigation';
import { ChevronDown, CircleStop, RotateCcw, Workflow } from 'lucide-react';

import { PageLayout } from '@/components/page-layout';
import { FieldRow } from '@/components/shared/field-row';
import { MiddleTruncate } from '@/components/shared/setting/middle-truncate';
import { CopyIconButton, CopyId } from '@/components/shared/setting/copy-field';
import { AttributeCard, RecordLayout } from '@/components/shared/record-layout';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { DialogShell } from '@/components/shared/dialog-shell';
import { LoadingButton } from '@/components/shared/loading-button';
import { QueryError } from '@/components/shared/query-states';
import { ReadableValue } from '@/components/shared/readable-value';
import { Row, Rows, Section } from '@/components/shared/surface';
import { useDocumentTitle } from '@/hooks/use-document-title';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { ApiError } from '@/lib/api/contract';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Skeleton } from '@/components/ui/skeleton';
import { RunCanvas } from '@/components/workflows/run-canvas';
import { RunConnectTask, connectTaskId } from '@/components/workflows/run-connect-task';
import { RunStoryView } from '@/components/workflows/run-story';
import { StoryFeed } from '@/components/workflows/story-feed';
import { StartedBy } from '@/components/workflows/started-by';
import { RunStatus } from '@/components/workflows/run-journal/run-status';
import { StepSheet } from '@/components/workflows/run-journal/step-sheet';
import { engineStepColumns, engineStepRowId, StepsTable } from '@/components/workflows/run-journal/steps-table';
import { TERMINAL_RUN, useCancelEngineRun, useDefinition, useEngineRun, useNodeTypes, useRedriveEngineRun, useRetryEngineRun } from '@/hooks/engine-queries';
import { failureTitle, failureWhere } from '@/lib/failure-words';
import { relativeTime } from '@/lib/format';

/** An engine word ("not_matched", "approve") as a person reads it ("Not matched", "Approve"). */
const words = (w: string) => w.replace(/[_-]+/g, ' ').replace(/^./, (c) => c.toUpperCase());

/** A Stuck run's reason ("Nothing is working on this run: no worker …") as a title and what follows it. */
function stuckParts(reason: string): [string, string] {
  const at = reason.indexOf(': ');
  return at > 0 ? [reason.slice(0, at), reason.slice(at + 2).replace(/^./, (c) => c.toUpperCase())] : ['This run is stuck', reason];
}

/** One run of a v2 workflow, from the runner's journal: its steps with input, output, port, attempts and errors. */
/** Where the run ended, without repeating the end step's name when its outcome reads the same ("Found: Found"). */
const hasValue = (v: unknown): boolean => v != null && !(typeof v === 'object' && Object.keys(v as object).length === 0);

export default function EngineRunPage() {
  const { runId } = useParams<{ runId: string }>();
  const query = useEngineRun(runId);
  const run = query.data;
  // The definition the run is pinned to names its nodes.
  const definition = useDefinition(run?.workflowId ?? '', run?.version);
  const names = React.useMemo(() => new Map((definition.data?.definition.nodes ?? []).map((n) => [n.id, n.name || n.id])), [definition.data]);
  const nodeName = React.useCallback((id: string) => names.get(id) ?? id, [names]);
  const stepColumns = React.useMemo(() => engineStepColumns(nodeName), [nodeName]);
  const [open, setOpen] = React.useState<number | null>(null);
  const nodeTypes = useNodeTypes();
  const cancel = useCancelEngineRun();
  const [cancelOpen, setCancelOpen] = React.useState(false);
  const [cancelError, setCancelError] = React.useState<string>();
  const retry = useRetryEngineRun();
  const redrive = useRedriveEngineRun();
  const [retryError, setRetryError] = React.useState<string>();
  // The run that started it (`run:<id>`). The runs it started and the files it was given come with the run.
  useDocumentTitle(run ? (run.workflowName ?? definition.data?.name ?? run.workflowId) : undefined);
  const parentRun = run?.createdBy.startsWith('run:') ? run.createdBy.slice(4) : undefined;
  const files = run?.files ?? [];

  if (query.isPending)
    return (
      <PageLayout icon={Workflow} title="Run" backHref="/build/runs">
        <PageSkeleton statCards={4} tableRows={6} showToolbar={false} />
      </PageLayout>
    );
  if (query.isError || !run)
    return (
      <PageLayout icon={Workflow} title="Run" backHref="/build/runs">
        <QueryError what="this run" onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error} />
      </PageLayout>
    );

  // The live version, when it is not the one the run started on: a failed run can then go on on the fix.
  const live = definition.data?.liveVersion;
  const newer = live != null && live !== run.version ? live : undefined;
  const redriveOn = async (version: 'pinned' | 'live') => {
    setRetryError(undefined);
    try {
      await redrive.mutateAsync({ runId: run.id, version });
    } catch (e) {
      setRetryError(e instanceof Error ? e.message : 'The run was not retried');
    }
  };
  const step = open === null ? null : (run.steps[open] ?? null);
  const told = !!run.story && (!!run.story.email || run.story.reads.length > 0 || run.story.children.length > 0);
  return (
    <PageLayout
      icon={Workflow}
      title={run.workflowName ?? definition.data?.name ?? run.workflowId}
      description={`Version ${run.version} · started ${relativeTime(run.createdAt)}`}
      badge={<RunStatus status={run.status} testId="run-status" />}
      backHref="/build/runs"
      actions={
        <>
          {/* The server says who may cancel (the starter, an admin or a reviewer); the button follows it. */}
          {!TERMINAL_RUN.includes(run.status) && run.canCancel !== false && (
            <Button variant="outline" onClick={() => setCancelOpen(true)} data-testid="run-cancel">
              <CircleStop /> Cancel run
            </Button>
          )}
          {/* No confirm: Retry never sends a recorded write again, so there is nothing to weigh. */}
          {run.status === 'stuck' && run.canRetry && (
            <LoadingButton
              isLoading={retry.isPending}
              loadingText="Retrying…"
              data-testid="run-retry"
              onClick={async () => {
                setRetryError(undefined);
                try {
                  await retry.mutateAsync(run.id);
                } catch (e) {
                  setRetryError(e instanceof Error ? e.message : 'The run was not retried');
                }
              }}
            >
              <RotateCcw /> Retry
            </LoadingButton>
          )}
          {/* No confirm, as Retry: finished steps keep their record and a write that ran is not sent again. With a
              newer version live, the run can go on on it instead: only the steps that version changed run again. */}
          {run.status === 'failed' && run.canRedrive && (newer ? (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <LoadingButton isLoading={redrive.isPending} loadingText="Retrying…" data-testid="run-redrive" title="Retry from the failed step">
                  <RotateCcw /> Retry <ChevronDown />
                </LoadingButton>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem
                  data-testid="run-redrive-pinned"
                  title={`Go on from the failed step on version ${run.version}, the one the run started on`}
                  onClick={() => redriveOn('pinned')}
                >
                  Use v{run.version}
                </DropdownMenuItem>
                <DropdownMenuItem
                  data-testid="run-redrive-live"
                  title={`Go on on version ${newer}, the live one: only the steps it changed run again`}
                  onClick={() => redriveOn('live')}
                >
                  Use live
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          ) : (
            <LoadingButton
              isLoading={redrive.isPending}
              loadingText="Retrying…"
              data-testid="run-redrive"
              title="Retry from the failed step"
              onClick={() => redriveOn('pinned')}
            >
              <RotateCcw /> Retry
            </LoadingButton>
          ))}
        </>
      }
    >
      <RecordLayout
        rail={
          <AttributeCard title="Run" icon={Workflow} testId="run-attributes">
            {(
              [
                ['Outcome', run.outcomeText ?? '—'],
                ['Mode', run.mode],
                [
                  'Definition',
                  // The rail is narrow, so a long id shows in full on hover and copies in one click.
                  <span key="d" className="flex min-w-0 items-center gap-1">
                    <Link href={`/build/workflows/definitions/${encodeURIComponent(run.workflowId)}`} className="truncate underline underline-offset-2" title={`${run.workflowId} v${run.version}`}>
                      {`${run.workflowName ?? run.workflowId} v${run.version}`}
                    </Link>
                    <CopyIconButton value={run.workflowId} label="workflow id" />
                  </span>,
                ],
                ['Digest', <CopyId key="g" value={run.digest} label="digest" />],
                ['Finished', run.finishedAt ? relativeTime(run.finishedAt) : '—'],
                ['Started by', <StartedBy key="p" run={run} testId={parentRun ? 'run-parent' : 'run-started-by'} />],
                ...(files.length
                  ? ([['Files', <span key="f" className="flex flex-wrap gap-2" data-testid="run-files">{files.map((f) => <Link key={f.id} href={`/data/files?file=${f.id}`} title={f.id} className={f.name ? 'min-w-0 break-words text-sm underline underline-offset-2' : 'text-xs underline underline-offset-2'}>{f.name ?? <MiddleTruncate text={f.id} />}</Link>)}</span>]] as [string, React.ReactNode][])
                  : []),
                            ] as [string, React.ReactNode][]
              ).map(([label, value]) => (
                <FieldRow key={label} label={label} value={value} wrap />
              ))}
            </AttributeCard>
          }
        >
          <div className="flex flex-col gap-6">
            {/* A refused Retry refetches the run; once it has moved on, the page shows where it is and the error goes. */}
            {retryError && (run.status === 'stuck' || run.status === 'failed') && (
              <Alert variant="destructive" data-testid="run-retry-error">
                <AlertTitle>{run.status === 'failed' ? 'Could not retry from the failed step' : 'Could not retry'}</AlertTitle>
                <AlertDescription>{retryError}</AlertDescription>
              </Alert>
            )}
            {run.status === 'stuck' && (
              <Alert data-testid="run-stuck">
                <AlertTitle>{stuckParts(run.error ?? '')[0]}</AlertTitle>
                <AlertDescription>
                  {stuckParts(run.error ?? '')[1]} Retry carries it on from its last recorded step; nothing it already sent is sent again.
                </AlertDescription>
              </Alert>
            )}
            {run.error && run.status !== 'stuck' && (
              <Alert variant="destructive" data-testid="run-failed" data-kind={run.failure?.kind}>
                <AlertTitle>{failureTitle(run.failure)}</AlertTitle>
                <AlertDescription>
                  <p>{run.failure?.message ?? run.error}</p>
                  {run.failure && <p className="text-muted-foreground">{failureWhere(run.failure)}</p>}
                </AlertDescription>
              </Alert>
            )}
            {run.status === 'cancelled' && (
              <Alert data-testid="run-cancelled">
                <AlertTitle>Cancelled</AlertTitle>
                <AlertDescription>{run.finishedAt ? `Stopped ${relativeTime(run.finishedAt)}. ` : ''}No further step runs, and any review it was waiting on was withdrawn.</AlertDescription>
              </Alert>
            )}
            {run.result && (
              <Section title="Result" description={run.outcomeText ?? run.result.outcome}>
                <div data-testid="run-result" data-outcome={run.result.outcome}>
                  {/* The story below tells what the run did; the result's own fields stay behind Raw. An end with no
                      output says so rather than leaving the card empty. */}
                  {hasValue(run.result.output) ? <ReadableValue value={run.result.output ?? null} testId="run-result-value" rawOnly={told} /> : <p className="text-sm text-muted-foreground" data-testid="run-result-empty">It ended without a value to show.</p>}
                </div>
              </Section>
            )}
            {run.waiting && connectTaskId(run) && <RunConnectTask taskId={connectTaskId(run)!} />}
            {/* Only a review waits on a person; a system's answer or a timer goes on by itself. */}
            {run.waiting && !connectTaskId(run) && run.waiting.payload?.kind !== 'review' && (
              <Alert data-testid="run-waiting">
                <AlertTitle>Waiting for: {nodeName(run.waiting.node)}</AlertTitle>
                <AlertDescription>
                  {run.waiting.payload?.kind === 'external'
                    ? 'The run continues when the system answers, or takes the Timeout way if it never does.'
                    : 'The run continues by itself when the wait ends.'}
                </AlertDescription>
              </Alert>
            )}
            {run.waiting && !connectTaskId(run) && run.waiting.payload?.kind === 'review' && (
              <Alert data-testid="run-waiting">
                <AlertTitle>Waiting at {nodeName(run.waiting.node)}</AlertTitle>
                <AlertDescription className="flex flex-wrap items-center gap-2">
                  The run continues once a person decides this step.
                  {/* A runner review's id is the run, the step and its iteration, as Human Tasks lists it. */}
                  <Link href={`/work/tasks?review=${encodeURIComponent(`${run.id}:${run.waiting.node}:${run.waiting.iteration}`)}`} className="font-medium underline underline-offset-2" data-testid="run-open-review">
                    Open in Human Tasks
                  </Link>
                </AlertDescription>
              </Alert>
            )}
            {/* Its own steps reached an End, but a run it started has not finished: waiting on that run, not on a step. */}
            {!run.waiting && run.outcome && (run.status === 'waiting' || run.status === 'running') && (
              <Alert data-testid="run-waiting-on-runs">
                <AlertTitle>{run.status === 'waiting' ? 'Waiting on a run it started' : 'A run it started is still going'}</AlertTitle>
                <AlertDescription>Its own steps are done. It finishes when the last run it started ends. The list of runs it started shows where each one is.</AlertDescription>
              </Alert>
            )}
            {!!run.story?.lines?.length && <StoryFeed title="What happened" description="Each step of this run, oldest first." lines={run.story.lines} testId="run-story-feed" />}
            {run.story && <RunStoryView story={run.story} />}
            <Section title="Graph" description="The workflow as this run met it: what passed, failed or was skipped, and the paths it took. Click a step for its input and output.">
              {[definition.error, nodeTypes.error].some((e) => e instanceof ApiError && e.status === 403) ? (
                <Alert data-testid="run-graph-forbidden">
                  <AlertTitle>You may see this run, not its workflow graph</AlertTitle>
                  <AlertDescription>The graph needs the right to view workflows. The steps below show what each one did.</AlertDescription>
                </Alert>
              ) : definition.isError || nodeTypes.isError ? (
                <QueryError
                  what="the workflow graph"
                  testId="run-graph-error"
                  onRetry={() => (definition.isError ? definition.refetch() : nodeTypes.refetch())}
                  retrying={definition.isFetching || nodeTypes.isFetching}
                  error={definition.error ?? nodeTypes.error}
                />
              ) : definition.data && nodeTypes.data ? (
                <RunCanvas definition={definition.data.definition} types={nodeTypes.data} steps={run.steps} runStatus={run.status} onOpenStep={setOpen} />
              ) : (
                <Skeleton className="h-112 w-full rounded-lg" data-testid="run-graph-loading" />
              )}
            </Section>
            <Section title={`Steps · ${run.steps.length}`} description="In the order they started; a step shows its last attempt." flush>
              <div className="p-2">
                <StepsTable steps={run.steps} columns={stepColumns} rowId={engineStepRowId} onOpen={setOpen} />
              </div>
            </Section>
            {!!run.decisions?.length && (
              <Section title="Decisions" description="Who decided each Human Task in this run, when and why." flush>
                <Rows testId="run-decisions">
                  {run.decisions.map((d) => (
                    <Row
                      key={d.reviewId}
                      href={`/work/tasks/${encodeURIComponent(d.reviewId)}`}
                      title={nodeName(d.nodeId)}
                      // The decision leads the line under the step, so a narrow screen keeps it when the title is cut.
                      description={[`${words(d.action)}${d.by?.name ? ` by ${d.by.name}` : ''}`, d.at ? relativeTime(d.at) : null, d.reason].filter(Boolean).join(' · ')}
                      trailing={<span className="text-xs text-muted-foreground">Open task</span>}
                    />
                  ))}
                </Rows>
              </Section>
            )}
            <div className="grid gap-4 lg:grid-cols-2">
              <Section title="Input">
                <ReadableValue value={run.input ?? {}} testId="run-input" />
              </Section>
              <Section title="Output" description="What the End step returned">
                <ReadableValue value={run.output ?? null} testId="run-output" />
              </Section>
            </div>
          </div>
        </RecordLayout>
        <DialogShell
          open={cancelOpen}
          onOpenChange={(o) => {
            setCancelOpen(o);
            if (!o) setCancelError(undefined);
          }}
          size="sm"
          title="Cancel this run"
          description="No further step runs. A review it is waiting on is withdrawn from Reviews. A step already calling a system finishes that call."
          footer={
            <>
              <Button variant="outline" onClick={() => setCancelOpen(false)} disabled={cancel.isPending}>
                Keep running
              </Button>
              <LoadingButton
                variant="destructive"
                isLoading={cancel.isPending}
                loadingText="Cancelling…"
                data-testid="run-cancel-confirm"
                onClick={async () => {
                  try {
                    await cancel.mutateAsync(run.id);
                    setCancelOpen(false);
                  } catch (e) {
                    setCancelError(e instanceof Error ? e.message : 'The run was not cancelled');
                  }
                }}
              >
                Cancel run
              </LoadingButton>
            </>
          }
        >
          {cancelError ? <p className="text-sm text-destructive-text">{cancelError}</p> : <p className="text-sm text-muted-foreground">This cannot be undone; start a new run to try again.</p>}
        </DialogShell>
        <StepSheet
          step={step}
          nodeName={nodeName}
          onOpenChange={(o) => !o && setOpen(null)}
          navigation={open === null ? undefined : { currentIndex: open, totalCount: run.steps.length, onPrev: open > 0 ? () => setOpen(open - 1) : undefined, onNext: open < run.steps.length - 1 ? () => setOpen(open + 1) : undefined }}
        />
      </PageLayout>
    );
  }
