/** A node's step in one run: passed, failed, skipped (the run ended without reaching it), withdrawn, or still in flight. */
export type RunMark = 'passed' | 'failed' | 'skipped' | 'stopped' | 'withdrawn' | 'running' | 'waiting' | 'not_reached';

/** The words a run's canvas shows for each mark. */
export const RUN_MARK_LABEL: Record<RunMark, string> = {
  passed: 'Passed',
  failed: 'Failed',
  skipped: 'Skipped',
  stopped: 'Stopped',
  withdrawn: 'Withdrawn',
  running: 'Running',
  waiting: 'Waiting',
  not_reached: 'Not reached yet',
};

const TERMINAL_RUN = ['succeeded', 'failed', 'cancelled'];

/** What one node did in a run, from its last step's status (undefined when it has no step). */
export function runMarkFor(stepStatus: string | undefined, runStatus: string): RunMark {
  if (stepStatus === undefined) return TERMINAL_RUN.includes(runStatus) ? 'skipped' : 'not_reached';
  if (stepStatus === 'ok' || stepStatus === 'pinned') return 'passed';
  if (stepStatus === 'error') return 'failed';
  if (stepStatus === 'withdrawn') return 'withdrawn';
  if (stepStatus === 'abandoned' || stepStatus === 'redriven') return 'stopped';
  return stepStatus === 'waiting' ? 'waiting' : 'running';
}
