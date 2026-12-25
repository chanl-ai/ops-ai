import Link from 'next/link';
import type { ColumnDef } from '@tanstack/react-table';

import { JobStateBadge } from '@/components/jobs/job-state-badge';
import { facetFilterFn } from '@/hooks/use-list-params';
import { relativeTime } from '@/lib/format';
import { type Job, jobKindLabel, jobProgressLabel, jobSubjectHref, jobTimeTaken } from '@/lib/jobs';

/** A row of the Jobs table: the job, and what a click on it does. */
export type JobRow = Job & { href: string; onRowClick: () => void; rowTestId: string };

/** A job a schedule or an event started names no person. */
export const startedByName = (job: Job) => job.startedBy?.name ?? 'Automatic';

const muted = (text: string) => <span className="whitespace-nowrap text-muted-foreground">{text}</span>;

export const JOB_COLUMNS: ColumnDef<JobRow>[] = [
  {
    id: 'name',
    header: 'Job',
    accessorFn: (job) => job.subject.name,
    // The server searches; the page it answers is shown whole.
    filterFn: () => true,
    cell: ({ row }) => {
      const job = row.original;
      const href = jobSubjectHref(job);
      return (
        <span className="block min-w-0">
          <span className="block text-xs text-muted-foreground">{jobKindLabel(job.kind)}</span>
          {href ? (
            <Link href={href} className="block max-w-64 truncate font-medium hover:underline" title={job.subject.name}>
              {job.subject.name}
            </Link>
          ) : (
            <span className="block max-w-64 truncate font-medium" title={job.subject.name}>
              {job.subject.name}
            </span>
          )}
        </span>
      );
    },
    enableHiding: false,
  },
  { accessorKey: 'kind', header: 'Kind', filterFn: facetFilterFn, cell: ({ row }) => muted(jobKindLabel(row.original.kind)) },
  { accessorKey: 'state', header: 'State', filterFn: facetFilterFn, cell: ({ row }) => <JobStateBadge job={row.original} /> },
  { id: 'team', header: 'Team', cell: ({ row }) => muted(row.original.teamName ?? '—') },
  { id: 'startedBy', header: 'Started by', cell: ({ row }) => muted(startedByName(row.original)) },
  { id: 'progress', header: 'Progress', cell: ({ row }) => muted(jobProgressLabel(row.original) ?? '—') },
  { id: 'queued', header: 'Queued', cell: ({ row }) => muted(relativeTime(row.original.queuedAt)) },
  { id: 'taken', header: 'Time taken', cell: ({ row }) => muted(jobTimeTaken(row.original, Date.now()) ?? '—') },
];

/** The kind is named above each job's name, so its own column waits under View; it is there for the Kind filter. */
export const JOB_COLUMN_VISIBILITY = { kind: false, state: true, team: true, startedBy: true, progress: true, queued: true, taken: true };
