export type RunMode = 'live' | 'test';

/**
 * The mode the start dialog opens on. A test run runs the latest saved version without reaching connected systems or
 * opening review tasks, so a person who has not chosen otherwise never starts a live run by opening the dialog.
 */
export function defaultRunMode(): RunMode {
  return 'test';
}

/** What a live run does that a test run does not, shown under the Live run choice. */
export const LIVE_RUN_WARNING = 'It reaches connected systems, and a step that needs a person opens a review task.';
