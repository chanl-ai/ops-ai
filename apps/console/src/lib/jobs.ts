/**
 * The words, links and times of a background job, as the Jobs page shows them. Every record comes from platform-service
 * (GET /v1/jobs), typed from the generated SDK; nothing here counts or decides who may do what.
 */
import type { OpsAI } from '@chanl-ai/ops-ai';

import { count, duration } from './format.ts';

type Platform = OpsAI['raw']['platform'];

export type Job = Awaited<ReturnType<Platform['jobs_get']>>;
export type JobsPage = Awaited<ReturnType<Platform['jobs_list']>>;
export type JobTotals = Awaited<ReturnType<Platform['jobs_counts']>>;
/** The list's query as the route takes it. */
export type JobsQuery = NonNullable<NonNullable<Parameters<Platform['jobs_list']>[0]>['query']>;
export type JobKind = Job['kind'];
export type JobState = Job['state'];
export type JobStateReason = NonNullable<Job['stateReason']>;

export const JOB_KIND_LABEL: Record<JobKind, string> = {
  knowledge_sync: 'Knowledge sync',
  knowledge_rebuild: 'Knowledge rebuild',
  document_reading: 'Document reading',
  document_extraction: 'Extraction',
  packet_split: 'Packet split',
  workflow_run: 'Workflow run',
  event_delivery: 'Event delivery',
};

export const JOB_STATE_LABEL: Record<JobState, string> = {
  waiting: 'Waiting',
  running: 'Running',
  done: 'Done',
  failed: 'Failed',
  stuck: 'Stuck',
  cancelled: 'Cancelled',
};

/** What a waiting job waits for, where the panel says more than the list's "Waiting". */
export const JOB_WAITS_FOR: Partial<Record<JobStateReason, string>> = { worker: 'A free worker', next_try: 'Its next try' };

const waitsForPerson = (job: Job): boolean => job.state === 'waiting' && job.stateReason === 'person';

export const jobStateLabel = (job: Job): string => (waitsForPerson(job) ? 'Waiting for a person' : JOB_STATE_LABEL[job.state]);

/** "model_download" → "Model download": a kind a newer service sends still reads as words. */
const asWords = (value: string) => value.replaceAll('_', ' ').replace(/^./, (c) => c.toUpperCase());

export const jobKindLabel = (kind: JobKind): string => JOB_KIND_LABEL[kind] ?? asWords(kind);

/** The page of what a job works on, by the subject's kind. */
const SUBJECT_PATH: Record<string, string> = { workflow: '/build/workflows/definitions', file: '/data/files', source: '/data/sources' };

export function jobSubjectHref(job: Job): string | null {
  const path = Object.hasOwn(SUBJECT_PATH, job.subject.kind) ? SUBJECT_PATH[job.subject.kind] : null;
  return path ? `${path}/${encodeURIComponent(job.subject.id)}` : null;
}

/**
 * From the start to the finish, or to `now` while the job has not finished; null for a job no worker has taken, and for
 * one whose start and end are the same instant, which was never timed.
 */
export function jobTimeTaken(job: Job, now: number): string | null {
  if (!job.startedAt) return null;
  const start = Date.parse(job.startedAt);
  const end = job.finishedAt ? Date.parse(job.finishedAt) : now;
  if (job.finishedAt && end === start) return null;
  return duration(Math.max(0, Math.floor((end - start) / 1000)));
}

export function jobProgressLabel(job: Job): string | null {
  if (!job.progress) return null;
  const { done, total, unit } = job.progress;
  return total === null ? `${count(done)} ${unit}` : `${count(done)} of ${count(total)} ${unit}`;
}

/** A job that has not finished, so the screens showing it ask again. */
const jobIsMoving = (job: Job): boolean => job.state === 'waiting' || job.state === 'running';

/** How often jobs a worker moves are read again; React Query pauses it while the window is hidden. */
export const JOBS_POLL_FAST_MS = 3_000;
/** How often what changes rarely is read again: jobs that only wait for a person, and the sidebar's counts. */
export const JOBS_POLL_SLOW_MS = 30_000;

/** A 403 or 404 is an answer that asking again only repeats. */
export const jobsReadRefused = (error: unknown): boolean => [403, 404].includes((error as { status?: number } | null)?.status ?? 0);

/** When the shown jobs are read again, or false: none can still change, or the read was refused. */
export function poll(jobs: Job[] | undefined, error: unknown): number | false {
  const moving = jobsReadRefused(error) ? [] : (jobs ?? []).filter(jobIsMoving);
  if (!moving.length) return false;
  return moving.every(waitsForPerson) ? JOBS_POLL_SLOW_MS : JOBS_POLL_FAST_MS;
}

/** What a person calls the jobs of each service the list asks. */
const SERVICE_LABEL: Record<string, string> = { agents: 'Workflows', documents: 'Documents', kb: 'Knowledge' };
export const jobServiceLabel = (service: string): string => SERVICE_LABEL[service] ?? asWords(service);
/** The knowledge service, whose syncs are not listed until the route names it in `sources`. */
export const KNOWLEDGE_SERVICE = 'kb';

export function unreachableLine(names: string[]): string | null {
  if (!names.length) return null;
  const one = names.length === 1;
  const listed = one ? names[0] : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  return `${listed} could not be reached. ${one ? 'Its' : 'Their'} jobs are not listed.`;
}

/** How far back finished jobs are listed; `30d` is the route's own default, so it sends no `since`. */
export const JOB_SINCE = { '30d': 'Finished in the last 30 days', '7d': 'Finished in the last 7 days', '24h': 'Finished in the last 24 hours' } as const;
export type JobSince = keyof typeof JOB_SINCE;
const SINCE_HOURS: Record<JobSince, number | null> = { '30d': null, '7d': 7 * 24, '24h': 24 };

export function jobsSince(since: JobSince, now: number): string | undefined {
  const hours = SINCE_HOURS[since];
  return hours === null ? undefined : new Date(now - hours * 3_600_000).toISOString();
}
