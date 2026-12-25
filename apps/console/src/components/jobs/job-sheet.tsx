'use client';

import * as React from 'react';
import { RotateCcw, Square } from 'lucide-react';

import { startedByName } from '@/components/jobs/job-columns';
import { JobStateBadge } from '@/components/jobs/job-state-badge';
import { ConfirmActionDialog } from '@/components/shared/confirm-action-dialog';
import { DetailSheet, type DetailSheetNavigation } from '@/components/shared/detail-sheet';
import { FieldRow, FieldSectionLabel } from '@/components/shared/field-row';
import { LoadingButton } from '@/components/shared/loading-button';
import { QueryError } from '@/components/shared/query-states';
import { Skeleton } from '@/components/ui/skeleton';
import { dateTime } from '@/lib/format';
import { type Job, jobKindLabel, jobProgressLabel, jobSubjectHref, jobTimeTaken, JOB_WAITS_FOR } from '@/lib/jobs';

/** One job beside the list, with Try again and Stop only where its service offers them to this person. */
export function JobSheet({
  open,
  onOpenChange,
  job,
  actions,
  error,
  onReload,
  navigation,
  onRetry,
  retrying,
  onStop,
  stopping,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  job: Job | undefined;
  /** The job as read by its id, which says what may be done with it; a row of the list alone offers nothing. */
  actions: Job | undefined;
  /** Why the job could not be read, when there is nothing to show. */
  error: unknown;
  onReload: () => void;
  navigation?: DetailSheetNavigation;
  onRetry: (id: string) => void;
  retrying: boolean;
  onStop: (id: string) => Promise<unknown>;
  stopping: boolean;
}) {
  // The job asked about, held so the question names it while the list behind it moves on.
  const [asked, setAsked] = React.useState<Job | null>(null);
  const href = job ? jobSubjectHref(job) : null;
  const taken = job ? jobTimeTaken(job, Date.now()) : null;
  const waitsFor = job?.state === 'waiting' && job.stateReason ? JOB_WAITS_FOR[job.stateReason] : undefined;
  return (
    <>
      <DetailSheet
        open={open}
        onOpenChange={onOpenChange}
        title={job?.subject.name ?? 'Job'}
        description={job && jobKindLabel(job.kind)}
        tags={job && <JobStateBadge job={job} />}
        navigation={navigation}
        scrollKey={job?.id}
        testId="job-sheet"
        footerActions={
          <>
            {actions?.canRetry && (
              <LoadingButton size="sm" isLoading={retrying} onClick={() => onRetry(actions.id)} data-testid="job-retry">
                <RotateCcw className="size-3.5" /> Try again
              </LoadingButton>
            )}
            {actions?.canCancel && (
              <LoadingButton size="sm" variant="outline" isLoading={stopping} onClick={() => setAsked(actions)} data-testid="job-stop">
                <Square className="size-3.5" /> Stop
              </LoadingButton>
            )}
          </>
        }
      >
        {job ? (
          <div className="flex flex-col gap-4">
            <div>
              <FieldRow label="Works on" value={job.subject.name} href={href ?? undefined} wrap />
              <FieldRow label="Team" value={job.teamName} />
              <FieldRow label="Started by" value={startedByName(job)} />
              <FieldRow label="Progress" value={jobProgressLabel(job)} />
              {waitsFor && <FieldRow label="Waiting for" value={waitsFor} />}
              <FieldRow label="Queued" value={dateTime(job.queuedAt)} />
              <FieldRow label="Started" value={job.startedAt && dateTime(job.startedAt)} />
              <FieldRow label="Finished" value={job.finishedAt && dateTime(job.finishedAt)} />
              <FieldRow label="Time taken" value={taken} />
              <FieldRow label="Attempt" value={job.attempt} />
              <FieldRow label="Next try" value={job.nextTryAt && dateTime(job.nextTryAt)} />
            </div>
            {job.error && (
              <div data-testid="job-error">
                <FieldSectionLabel>{job.state === 'done' ? 'What did not finish' : 'Why it failed'}</FieldSectionLabel>
                <FieldRow label="Reason" value={job.error.message} wrap />
                <FieldRow label="Error code" value={job.error.code} mono />
              </div>
            )}
          </div>
        ) : error ? (
          <QueryError what="the job" error={error} onRetry={onReload} />
        ) : (
          <div className="flex flex-col gap-3" data-testid="job-loading">
            {Array.from({ length: 6 }, (_, i) => (
              <Skeleton key={i} className="h-6 w-full" />
            ))}
          </div>
        )}
      </DetailSheet>
      <ConfirmActionDialog
        open={!!asked}
        onOpenChange={(o) => !o && setAsked(null)}
        title="Stop this job"
        consequence={asked ? `Stops "${asked.subject.name}". What it has already done stays done.` : ''}
        details={asked ? [{ label: 'Kind', value: jobKindLabel(asked.kind) }, { label: 'Team', value: asked.teamName ?? '—' }] : undefined}
        runsNow
        confirmLabel="Stop job"
        destructive
        isPending={stopping}
        onConfirm={async () => {
          if (asked) await onStop(asked.id);
        }}
      />
    </>
  );
}
