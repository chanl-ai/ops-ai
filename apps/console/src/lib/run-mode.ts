export type RunMode = 'live' | 'test';

/**
 * The mode the start dialog opens on. A test run (workflows.edit) runs the latest saved version, so a builder who has
 * not chosen otherwise never starts the live version by opening the dialog. A person who may start live runs but not
 * test ones (workflows.run alone, as an API key holds) opens on Live, the only mode they can start.
 */
export function defaultRunMode({ canTest, canLive }: { canTest: boolean; canLive: boolean }): RunMode {
  return !canTest && canLive ? 'live' : 'test';
}

/** Which accounts a live run's steps use, shown under the Live run choice. */
export const LIVE_RUN_ACCOUNTS = 'Each app is used with its live account.';

/**
 * Which accounts a test run's steps use, shown under the Test run choice: the tools gateway signs a test run in with
 * an app's test account, and with its live account when the app has none. Neither mode skips reviews.
 */
export const TEST_RUN_ACCOUNTS =
  'Each app is used with its test account, or its live account when it has none. A step that needs a person still opens a review.';

/** Why Test run is locked for a person who may start runs but not edit the workflow. */
export const TEST_RUN_LOCKED = 'You can start live runs only: a test run needs permission to edit workflows.';
