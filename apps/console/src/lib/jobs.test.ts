import assert from 'node:assert/strict';
import { test } from 'node:test';

// The shapes and functions `jobs.ts` exports. The module is loaded by a computed name so this file type-checks before
// the module is written; each test then fails on the missing module by itself.
type JobKind = 'knowledge_sync' | 'knowledge_rebuild' | 'document_reading' | 'document_extraction' | 'packet_split' | 'workflow_run' | 'event_delivery';
type JobState = 'waiting' | 'running' | 'done' | 'failed' | 'stuck' | 'cancelled';
type JobStateReason = 'person' | 'worker' | 'next_try';
type Job = {
  id: string;
  kind: JobKind;
  state: JobState;
  stateReason: JobStateReason | null;
  subject: { kind: string; id: string; name: string };
  teamId: string | null;
  teamName: string | null;
  startedBy: { id: string; name: string } | null;
  progress: { done: number; total: number | null; unit: string } | null;
  error: { code: string; message: string } | null;
  queuedAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  nextTryAt: string | null;
  attempt: number;
  canRetry: boolean;
  canCancel: boolean;
};
type Jobs = {
  jobStateLabel(job: Job): string;
  jobKindLabel(kind: JobKind): string;
  jobSubjectHref(job: Job): string | null;
  jobTimeTaken(job: Job, now: number): string | null;
  jobProgressLabel(job: Job): string | null;
  unreachableLine(names: string[]): string | null;
};
const load = async (): Promise<Jobs> => {
  const specifier = './jobs.ts';
  return (await import(specifier)) as Jobs;
};

const KINDS: JobKind[] = ['knowledge_sync', 'knowledge_rebuild', 'document_reading', 'document_extraction', 'packet_split', 'workflow_run', 'event_delivery'];
const STATES: JobState[] = ['waiting', 'running', 'done', 'failed', 'stuck', 'cancelled'];

/** A workflow run that ended, as the jobs route returns it; each test changes only the fields it is about. */
function job(over: Partial<Job> = {}): Job {
  return {
    id: 'agents:run_1',
    kind: 'workflow_run',
    state: 'done',
    stateReason: null,
    subject: { kind: 'workflow', id: 'wf_refund', name: 'Refund' },
    teamId: 'team_a',
    teamName: 'Team A',
    startedBy: { id: 'usr_1', name: 'Priya Shah' },
    progress: null,
    error: null,
    queuedAt: '2026-10-28T11:00:00.000Z',
    startedAt: '2026-10-28T11:50:00.000Z',
    finishedAt: '2026-10-28T11:56:52.400Z',
    nextTryAt: null,
    attempt: 1,
    canRetry: false,
    canCancel: false,
    ...over,
  };
}

test('a run that waits for a decision reads "Waiting for a person", and every state has its own word', async () => {
  const { jobStateLabel } = await load();
  assert.equal(jobStateLabel(job({ state: 'waiting', stateReason: 'person' })), 'Waiting for a person');
  // A job waiting for a worker or for its next try does not ask anyone to act.
  assert.equal(jobStateLabel(job({ state: 'waiting', stateReason: 'worker' })), 'Waiting');
  assert.equal(jobStateLabel(job({ state: 'waiting', stateReason: 'next_try' })), 'Waiting');
  assert.deepEqual(
    STATES.map((state) => jobStateLabel(job({ state }))),
    ['Waiting', 'Running', 'Done', 'Failed', 'Stuck', 'Cancelled'],
  );
});

test('a kind or a subject from a newer service still reads as words and never links to a page that does not exist', async () => {
  const { jobKindLabel, jobSubjectHref } = await load();
  const labels = KINDS.map((kind) => jobKindLabel(kind));
  for (const label of labels) assert.match(label, /^[A-Z][a-z]+( [a-z]+)*$/);
  assert.equal(new Set(labels).size, KINDS.length);
  assert.equal(jobKindLabel('model_download' as JobKind), 'Model download');

  assert.equal(jobSubjectHref(job({ subject: { kind: 'workflow', id: 'wf_refund', name: 'Refund' } })), '/build/workflows/definitions/wf_refund');
  assert.equal(jobSubjectHref(job({ subject: { kind: 'file', id: 'file_9', name: 'packet.pdf' } })), '/data/files/file_9');
  assert.equal(jobSubjectHref(job({ subject: { kind: 'source', id: 'src/7', name: 'Fees site' } })), '/data/sources/src%2F7');
  assert.equal(jobSubjectHref(job({ subject: { kind: 'model', id: 'mdl_1', name: 'Reader' } })), null);
});

test('time taken runs from the start, not from the queue, to the finish, or to now while the job runs', async () => {
  const { jobTimeTaken } = await load();
  const now = Date.parse('2026-10-28T12:00:00Z');
  assert.equal(jobTimeTaken(job(), now), '6 min 52 s');
  assert.equal(jobTimeTaken(job({ state: 'running', startedAt: '2026-10-28T11:59:15.000Z', finishedAt: null }), now), '45 s');
  // A browser clock behind the server's never shows a negative time.
  assert.equal(jobTimeTaken(job({ state: 'running', startedAt: '2026-10-28T12:00:03.000Z', finishedAt: null }), now), 'under 1 s');
  assert.equal(jobTimeTaken(job({ state: 'waiting', startedAt: null, finishedAt: null }), now), null);
  // Cancelled before a worker took it: a finish time alone is not a time taken.
  assert.equal(jobTimeTaken(job({ state: 'cancelled', startedAt: null }), now), null);
});

test('a job shorter than a second reads "under 1 s", and one with one instant for its start and end has no time taken', async () => {
  const { jobTimeTaken } = await load();
  const now = Date.parse('2026-10-28T12:00:00Z');
  assert.equal(jobTimeTaken(job({ startedAt: '2026-10-28T11:50:00.052Z', finishedAt: '2026-10-28T11:50:00.142Z' }), now), 'under 1 s');
  assert.equal(jobTimeTaken(job({ startedAt: '2026-10-28T11:50:00.000Z', finishedAt: '2026-10-28T11:50:00.000Z' }), now), null);
});

test('progress with no known total reads as a count alone', async () => {
  const { jobProgressLabel } = await load();
  assert.equal(jobProgressLabel(job({ progress: { done: 40, total: 40, unit: 'pages' } })), '40 of 40 pages');
  assert.equal(jobProgressLabel(job({ progress: { done: 12, total: null, unit: 'pages' } })), '12 pages');
  assert.equal(jobProgressLabel(job({ progress: { done: 0, total: 40, unit: 'pages' } })), '0 of 40 pages');
  assert.equal(jobProgressLabel(job({ progress: null })), null);
});

test('every service that could not be reached is named in the line above the list', async () => {
  const { unreachableLine } = await load();
  assert.equal(unreachableLine([]), null);
  assert.equal(unreachableLine(['Documents']), 'Documents could not be reached. Its jobs are not listed.');
  assert.equal(unreachableLine(['Documents', 'Knowledge']), 'Documents and Knowledge could not be reached. Their jobs are not listed.');
  assert.equal(unreachableLine(['Documents', 'Knowledge', 'Workflows']), 'Documents, Knowledge and Workflows could not be reached. Their jobs are not listed.');
});

// When the screens that show jobs ask again. `error` is what the last read ended with (an `ApiError` carries the
// answer's `status`), or null after an answer; the jobs are the ones still on screen, kept through a failed read.
type Polling = {
  poll(jobs: Job[] | undefined, error: unknown): number | false;
  JOBS_POLL_FAST_MS: number;
  JOBS_POLL_SLOW_MS: number;
};
const loadPolling = async (): Promise<Polling> => {
  const specifier = './jobs.ts';
  return (await import(specifier)) as Polling;
};
/** A refusal as the console's clients throw it. */
const answered = (status: number) => Object.assign(new Error('Refused'), { name: 'ApiError', status });

test('a list or a job that answered 403 or 404 is not asked again, though the jobs kept on screen still run', async () => {
  const { poll, JOBS_POLL_FAST_MS } = await loadPolling();
  const kept = [job({ state: 'running', finishedAt: null })];
  // The same jobs after an answer are asked again, so the refusals below stop a poll that would otherwise run.
  assert.equal(poll(kept, null), JOBS_POLL_FAST_MS);
  assert.equal(poll(kept, answered(403)), false);
  assert.equal(poll(kept, answered(404)), false);
});

test('jobs that only wait for a person are asked again slowly, and any job a worker moves keeps the fast pace', async () => {
  const { poll, JOBS_POLL_FAST_MS, JOBS_POLL_SLOW_MS } = await loadPolling();
  const waits = (stateReason: JobStateReason) => job({ state: 'waiting', stateReason, startedAt: null, finishedAt: null });
  assert.ok(JOBS_POLL_SLOW_MS >= 5 * JOBS_POLL_FAST_MS, 'the slow pace is several times the fast one');
  assert.equal(poll([waits('person'), job()], null), JOBS_POLL_SLOW_MS);
  assert.equal(poll([waits('person'), job({ state: 'running', finishedAt: null })], null), JOBS_POLL_FAST_MS);
  assert.equal(poll([waits('person'), waits('worker')], null), JOBS_POLL_FAST_MS);
  assert.equal(poll([waits('next_try')], null), JOBS_POLL_FAST_MS);
  assert.equal(poll([job(), job({ state: 'failed' })], null), false);
});
