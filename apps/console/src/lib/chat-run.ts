import type { ChatToolState } from '../components/shared/chat-blocks';

// The state of a workflow run a chat call started, as its card draws it. The reply stops waiting before a long run
// ends, so what the call recorded is only where the run was then; the run itself says where it is now.

/** What the reply kept about the call: the call's own state, and where the run was when the reply ended. */
export interface RecordedRun {
  state: ChatToolState;
  runStatus: string;
  waitingFor?: string;
}

/** The part of a run's detail (GET /v1/runs/{id}) its card reads. */
export interface RunNow {
  id?: string;
  status: string;
  outcome?: string | null;
  /** The outcome as people read it. */
  outcomeText?: string | null;
  output?: unknown;
  waiting?: { payload?: Record<string, unknown> } | null;
  failure?: { userMessage?: string } | null;
}

export interface ChatRunView {
  state: ChatToolState;
  /** The run page's own status, which picks the badge's colour. */
  tone: string;
  label: string;
  /** One line for the person: what the run does next, or why it ended. */
  text: string;
  /** Said when the state is not the run's own as of now: the recorded one, or the last one read. */
  note?: string;
  /** What the run ended with; null while it goes on, when it ended with nothing, or when it was not read. */
  result: { outcome: string | null; output: unknown } | null;
  /** The task that holds the run, when it waits for a person. */
  reviewHref: string | null;
  /** Whether the person may open the run, known once it has been read. */
  openRun: boolean;
  /** How soon the run is read again; false when nothing is left to follow. */
  pollMs: number | false;
  /** Whether what the call recorded is still how the run ended, so its result may be drawn. */
  recordedHolds: boolean;
}

const MOVING_MS = 3_000;
const RESTING_MS = 10_000;
/** How long an open card follows its run; the page says to reload after it. */
export const FOLLOW_MS = 60 * 60_000;

type Words = Pick<ChatRunView, 'state' | 'tone' | 'label' | 'text' | 'pollMs'>;

const WAITING: Record<string, Words> = {
  person: { state: 'gated', tone: 'waiting', label: 'Waiting for a person', text: 'It goes on once someone answers it in Human Tasks.', pollMs: RESTING_MS },
  time: { state: 'running', tone: 'waiting', label: 'Waiting on a timer', text: 'It goes on by itself when the time is up.', pollMs: RESTING_MS },
  runs: { state: 'running', tone: 'waiting', label: 'Waiting on other runs', text: 'It goes on when the runs it started end.', pollMs: RESTING_MS },
  event: { state: 'running', tone: 'waiting', label: 'Waiting', text: 'It waits for something outside the workflow.', pollMs: RESTING_MS },
};
const STATUS: Record<string, Words> = {
  queued: { state: 'running', tone: 'queued', label: 'Queued', text: 'The workflow has not started yet.', pollMs: MOVING_MS },
  running: { state: 'running', tone: 'running', label: 'Running', text: 'The workflow is still running.', pollMs: MOVING_MS },
  stuck: { state: 'gated', tone: 'stuck', label: 'Stuck', text: 'The workflow stopped part-way. Someone can retry it.', pollMs: RESTING_MS },
  succeeded: { state: 'success', tone: 'succeeded', label: 'Finished', text: 'The workflow finished.', pollMs: false },
  failed: { state: 'failed', tone: 'failed', label: 'Failed', text: 'The workflow failed.', pollMs: false },
  cancelled: { state: 'failed', tone: 'cancelled', label: 'Cancelled', text: 'The workflow was cancelled.', pollMs: false },
};
const ENDED = ['succeeded', 'failed', 'cancelled'];

/** The step kinds a person answers, and the event a run waits on until someone connects their account. */
const REVIEW_KINDS = ['review', 'approval'];
const CONNECTED = 'app_account.connected';

function waitsFor(payload: Record<string, unknown> | undefined): string {
  if (REVIEW_KINDS.includes(String(payload?.kind)) || payload?.event === CONNECTED) return 'person';
  return payload?.kind === 'wait' ? 'time' : payload?.kind === 'children' ? 'runs' : 'event';
}

const hasValue = (v: unknown) => v !== null && v !== undefined && !(typeof v === 'object' && !Object.keys(v).length);

/** The id of the task a paused run waits at. The pause names it, as it can hold more than the step's own id; a task the
 * pause does not name is found by its run. */
export function runTaskId<T extends string | undefined>(run: { id: T; waiting?: RunNow['waiting'] }): string | T {
  const named = run.waiting?.payload?.step_id;
  return typeof named === 'string' && named ? named : run.id;
}

/** Human Tasks' page for the task a run waits at; null when it waits for no person. */
export function runReviewHref(run: Pick<RunNow, 'id' | 'waiting'>): string | null {
  const payload = run.waiting?.payload;
  if (!payload || waitsFor(payload) !== 'person') return null;
  const task = runTaskId({ id: run.id, waiting: run.waiting });
  return task ? `/work/tasks?review=${encodeURIComponent(task)}` : null;
}

/** The run's words; a status this page does not know reads as still going, never as a result. */
const wordsOf = (status: string, waits: string): Words => (status === 'waiting' ? (WAITING[waits] ?? WAITING.event) : (STATUS[status] ?? STATUS.running));

/** The call's word for the run's status, as the run itself says it. */
const RECORDED: Record<string, string> = { finished: 'succeeded', waiting_review: 'waiting' };

/** A refusal is an answer: 403 and 404 for a run of another team, 501 in the embedded chat, which reads no runs. */
const refused = (error: unknown) => [403, 404, 501].includes((error as { status?: number } | null)?.status ?? 0);

export function chatRunView(recorded: RecordedRun, read: { data?: RunNow; error: unknown }): ChatRunView {
  const was = RECORDED[recorded.runStatus] ?? recorded.runStatus;
  const no = refused(read.error);
  if (read.data && !no) {
    const run = read.data;
    // A run whose own steps have ended waits with no pause of its own: only the runs it started are left.
    const words = wordsOf(run.status, run.waiting ? waitsFor(run.waiting.payload) : 'runs');
    const why = run.status === 'failed' || run.status === 'stuck' ? run.failure?.userMessage : undefined;
    const outcome = run.outcomeText ?? run.outcome ?? null;
    return {
      ...words,
      text: why ? `${words.text} ${why}` : words.text,
      ...(read.error && words.pollMs ? { note: 'The page could not check it again just now.' } : {}),
      result: ENDED.includes(run.status) && (outcome || hasValue(run.output)) ? { outcome, output: hasValue(run.output) ? run.output : null } : null,
      reviewHref: run.status === 'waiting' ? runReviewHref(run) : null,
      openRun: true,
      recordedHolds: ENDED.includes(was) && was === run.status,
    };
  }
  const then = wordsOf(was, recorded.runStatus === 'waiting_review' ? 'person' : (recorded.waitingFor ?? 'event'));
  const rest = { result: null, reviewHref: null, openRun: false, pollMs: no ? (false as const) : RESTING_MS };
  // How a run ended stays true for whoever may no longer read it.
  if (ENDED.includes(was)) return { ...then, ...rest, state: recorded.state, recordedHolds: true };
  const note = `It was ${was === 'waiting' || was in STATUS ? was : 'still going'} when the reply ended.`;
  const unread = no
    ? { text: 'You cannot open this run.' }
    : read.error
      ? { tone: 'unreadable', label: 'State unknown', text: 'The run cannot be read right now.' }
      : { text: 'Checking the run.' };
  return { ...then, ...unread, ...rest, note, recordedHolds: false };
}

/** How often a card open for at least `from` reads its run, longest open first; before the first minute, as the run's state asks. */
const FOLLOW_STEPS = [
  { from: 30 * 60_000, everyMs: 120_000 },
  { from: 10 * 60_000, everyMs: 60_000 },
  { from: 60_000, everyMs: 15_000 },
];

/**
 * When an open card reads its run again: less often the longer it has been open, and not at all after `FOLLOW_MS`. In
 * fixed steps, so a card drawn again gets the same interval and its timer is not started over.
 */
export function readAgainIn(pollMs: number | false, openForMs: number): number | false {
  if (!pollMs || openForMs >= FOLLOW_MS) return false;
  return Math.max(pollMs, FOLLOW_STEPS.find((s) => openForMs >= s.from)?.everyMs ?? 0);
}

export interface StartedRun {
  runId: string;
  recorded: RecordedRun;
}

/** The run a call started: a v2 workflow tool answers with its run, a v1 one with a thread that has no run page. */
export function startedRun(call: { server?: string; status?: string; output?: unknown }): StartedRun | null {
  if (call.server !== 'workflows' || typeof call.output !== 'object' || call.output === null) return null;
  const { runId, status, waitingFor } = call.output as { runId?: unknown; status?: unknown; waitingFor?: unknown };
  if (typeof runId !== 'string' || !runId) return null;
  return {
    runId,
    recorded: { state: call.status === 'failed' ? 'failed' : 'success', runStatus: String(status ?? ''), waitingFor: typeof waitingFor === 'string' ? waitingFor : undefined },
  };
}

/** The call this one repeats, when the reply made the same call twice: its record names the first and holds no state. */
export function repeats(call: { output?: unknown }): string | null {
  const of = typeof call.output === 'object' && call.output !== null ? (call.output as { repeatOf?: unknown }).repeatOf : null;
  return typeof of === 'string' ? of : null;
}

/** A step of a steps card as it is drawn. */
export interface RunStep {
  state: 'pending' | 'active' | 'waiting' | 'done' | 'failed' | 'unknown';
  runIds?: string[];
}

/** What a plan step knows of a run it names: only that the run was going when the reply ended. */
export const stepRun = (runId: string): StartedRun => ({ runId, recorded: { state: 'success', runStatus: 'running' } });

/**
 * A step still being worked when its reply ended, as the runs it started say it is now: done once all of them have
 * finished, failed once all have ended and one did not finish, and still being worked while one goes on or was not
 * read yet. When the rest have ended and the reader may not open one, how the step stands is not known to them: it is
 * drawn at rest. `runs` are the views of every run the card's steps name, in the steps' order. A step that had already ended
 * when the reply did is drawn as it was stored.
 */
export function stepsByRuns<S extends RunStep>(steps: S[], runs: Pick<ChatRunView, 'tone' | 'openRun' | 'pollMs'>[]): S[] {
  let at = 0;
  return steps.map((step) => {
    const own = runs.slice(at, (at += followed(step).length));
    // A run nobody asks for again has ended, or was refused to this reader.
    if (!own.length || own.some((r) => r.pollMs !== false)) return step;
    if (own.some((r) => !r.openRun)) return { ...step, state: 'unknown' };
    return { ...step, state: own.every((r) => r.tone === 'succeeded') ? 'done' : 'failed' };
  });
}

/** The runs a step is drawn from: those of a step still being worked. */
export const followed = (step: RunStep): string[] => (step.state === 'active' ? (step.runIds ?? []) : []);
