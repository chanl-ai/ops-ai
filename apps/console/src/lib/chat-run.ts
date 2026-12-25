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
  status: string;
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
  /** Said when the state is the recorded one and not the run's own. */
  note?: string;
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
    const words = wordsOf(read.data.status, waitsFor(read.data.waiting?.payload));
    const why = read.data.status === 'failed' ? read.data.failure?.userMessage : undefined;
    return { ...words, text: why ? `${words.text} ${why}` : words.text, openRun: true, recordedHolds: ENDED.includes(was) && was === read.data.status };
  }
  const then = wordsOf(was, recorded.runStatus === 'waiting_review' ? 'person' : (recorded.waitingFor ?? 'event'));
  const pollMs = no ? false : RESTING_MS;
  // How a run ended stays true for whoever may no longer read it.
  if (ENDED.includes(was)) return { ...then, state: recorded.state, openRun: false, pollMs, recordedHolds: true };
  const note = `It was ${was === 'waiting' || was in STATUS ? was : 'still going'} when the reply ended.`;
  const unread = no
    ? { tone: 'unreadable', label: 'Not visible to you', text: 'You cannot open this run.' }
    : read.error
      ? { tone: 'unreadable', label: 'State unknown', text: 'The run cannot be read right now.' }
      : { text: 'Checking the run.' };
  return { ...then, ...unread, note, openRun: false, pollMs, recordedHolds: false };
}

/** When an open card reads its run again: less often the longer it has been open, and not at all after `FOLLOW_MS`. */
export function readAgainIn(pollMs: number | false, openForMs: number): number | false {
  if (!pollMs || openForMs >= FOLLOW_MS) return false;
  return Math.max(pollMs, Math.round(openForMs / 20));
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
