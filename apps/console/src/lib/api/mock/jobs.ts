import type { Job, JobKind, JobState } from '@/lib/jobs';

import { ApiError } from '../contract';
import type { JobsApi } from '../jobs-contract';
import { currentTeamId, DEFAULT_TEAM_ID } from '../team-context';
import { notFound, respond } from './runtime';

const OTHER_TEAM = { id: 'team_lending', name: 'Lending Ops' };
const OWN_TEAM = { id: DEFAULT_TEAM_ID, name: 'Platform' };
const DAY = 86_400_000;
/** How long a job tried again in the demo runs before it is done. */
const RERUN_MS = 8_000;

const ago = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
const person = (name: string) => ({ id: `usr_${name.split(' ')[0].toLowerCase()}`, name });

const SUBJECT_KIND: Record<JobKind, string> = {
  knowledge_sync: 'source',
  knowledge_rebuild: 'source',
  document_reading: 'file',
  document_extraction: 'file',
  packet_split: 'file',
  workflow_run: 'workflow',
  event_delivery: 'event',
};

function seed(n: number, kind: JobKind, name: string, state: JobState, queuedMinutes: number, over: Partial<Job> = {}, team = OWN_TEAM): Job {
  const started = state === 'waiting' ? null : ago(queuedMinutes);
  const ended = state === 'done' || state === 'failed' || state === 'cancelled';
  return {
    id: `${kind === 'workflow_run' ? 'agents:run' : 'documents:job'}_${n}`,
    kind,
    state,
    stateReason: state === 'waiting' ? 'worker' : null,
    subject: { kind: SUBJECT_KIND[kind], id: `${SUBJECT_KIND[kind]}_${n}`, name },
    teamId: team.id,
    teamName: team.name,
    startedBy: person('Priya Shah'),
    progress: null,
    error: null,
    queuedAt: ago(queuedMinutes),
    startedAt: started,
    finishedAt: ended ? ago(queuedMinutes - 1) : null,
    nextTryAt: null,
    attempt: 1,
    canRetry: state === 'failed' || state === 'stuck',
    canCancel: state === 'waiting' || state === 'running' || state === 'stuck',
    ...over,
  };
}

function seeds(): Job[] {
  return [
    seed(1, 'document_reading', 'Admission packet 0412.pdf', 'running', 2, { progress: { done: 26, total: 40, unit: 'pages' } }),
    seed(2, 'workflow_run', 'Refund request', 'failed', 9, { error: { code: 'upstream_error', message: 'A system this workflow called answered with an error.' }, attempt: 2 }),
    seed(3, 'workflow_run', 'Prior authorisation check', 'waiting', 24, { stateReason: 'person', startedAt: ago(24) }),
    seed(4, 'document_extraction', 'Lab invoice March.pdf', 'done', 38),
    seed(5, 'packet_split', 'Admission packet 0398.pdf', 'done', 65, { progress: { done: 40, total: 40, unit: 'pages' } }),
    seed(6, 'workflow_run', 'Appointment reminder', 'cancelled', 180),
    seed(7, 'document_reading', 'Discharge summary 2211.docx', 'waiting', 190, { startedBy: null, progress: { done: 0, total: 7, unit: 'pages' } }),
    seed(8, 'workflow_run', 'Claim follow-up', 'stuck', 300, { startedBy: null, error: { code: 'stuck', message: 'The run stopped moving and needs to be tried again.' } }),
    seed(9, 'workflow_run', 'Shipment delay notice', 'running', 1, { startedBy: person('Tomasz Nowak') }, OTHER_TEAM),
    seed(10, 'document_extraction', 'Bill of lading 77104.pdf', 'done', 12, { startedBy: person('Tomasz Nowak') }, OTHER_TEAM),
    seed(11, 'document_reading', 'Meter survey route 9.pdf', 'failed', 44, { startedBy: null, progress: { done: 14, total: 60, unit: 'pages' }, error: { code: 'unknown', message: 'It did not finish. Try it again.' } }, OTHER_TEAM),
    seed(12, 'workflow_run', 'Return over limit', 'waiting', 70, { stateReason: 'next_try', nextTryAt: ago(-5), attempt: 3 }, OTHER_TEAM),
  ];
}

const tally = (rows: Job[], of: (job: Job) => string) =>
  rows.reduce<Record<string, number>>((counts, job) => ({ ...counts, [of(job)]: (counts[of(job)] ?? 0) + 1 }), {});

/** Fictional jobs in every state for the acting team and one other, so the Jobs page runs without the services. */
export function createJobsMock(): JobsApi {
  const jobs = seeds();
  const rerunning = new Map<string, number>();
  const settle = () => {
    for (const [id, at] of rerunning) {
      const job = jobs.find((j) => j.id === id);
      if (Date.now() < at || !job) continue;
      Object.assign(job, { state: 'done', finishedAt: new Date().toISOString(), canCancel: false });
      rerunning.delete(id);
    }
  };
  /** A job of the acting team, as the services answer one by its id. */
  const held = (id: string) => {
    settle();
    return jobs.find((j) => j.id === id && j.teamId === currentTeamId()) ?? notFound('Job');
  };
  return {
    list: (q) =>
      respond((m) => {
        settle();
        const since = q.since ? Date.parse(q.since) : Date.now() - 30 * DAY;
        const words = q.search?.toLowerCase() ?? '';
        const found = (m === 'empty' ? [] : jobs)
          .filter((j) => q.team === 'all' || j.teamId === currentTeamId())
          .filter((j) => !j.finishedAt || Date.parse(j.finishedAt) >= since)
          .filter((j) => j.subject.name.toLowerCase().includes(words))
          .sort((a, b) => b.queuedAt.localeCompare(a.queuedAt));
        const rows = found.filter((j) => (!q.state?.length || q.state.includes(j.state)) && (!q.kind?.length || q.kind.includes(j.kind)));
        const pageSize = q.pageSize ?? 25;
        const totalPages = Math.max(1, Math.ceil(rows.length / pageSize));
        const page = Math.min(q.page ?? 1, totalPages);
        return {
          data: rows.slice((page - 1) * pageSize, page * pageSize),
          pagination: { page, pageSize, total: rows.length, totalPages, hasNext: page < totalPages, hasPrev: page > 1 },
          counts: { byState: tally(found, (j) => j.state), byKind: tally(found, (j) => j.kind) },
          unreachable: [],
          sources: ['agents', 'documents'],
        };
      }),
    counts: () =>
      respond((m) => {
        settle();
        const mine = tally((m === 'empty' ? [] : jobs).filter((j) => j.teamId === currentTeamId()), (j) => j.state);
        return { running: mine.running ?? 0, failed: mine.failed ?? 0, stuck: mine.stuck ?? 0, unreachable: [] };
      }),
    get: (id) => respond(() => held(id)),
    retry: (id) =>
      respond(() => {
        const job = held(id);
        if (!job.canRetry) throw new ApiError('This job cannot be tried again now.', 409);
        rerunning.set(id, Date.now() + RERUN_MS);
        return Object.assign(job, { state: 'running', stateReason: null, error: null, startedAt: new Date().toISOString(), finishedAt: null, attempt: job.attempt + 1, canRetry: false, canCancel: true });
      }),
    cancel: (id) =>
      respond(() => {
        const job = held(id);
        if (!job.canCancel) throw new ApiError('This job has already ended.', 409);
        rerunning.delete(id);
        return Object.assign(job, { state: 'cancelled', stateReason: null, finishedAt: new Date().toISOString(), nextTryAt: null, canRetry: false, canCancel: false });
      }),
  };
}
