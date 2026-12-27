// What a failed document type test run says. The run's `error` is a code ("failed"), never words, and the console
// shows no stored text from a model or a document, so the sentence is the service's `errorMessage` or this fixed one.

/** Same sentence the service sends for the code `failed`, for a run served without `errorMessage`. */
export const TEST_FAILED_WORDS = 'The test run did not finish. Try it again.';

/** The sentence a failed test run shows: the service's words, else the fixed one; never the run's `error` code. */
export const testFailureWords = (run: { errorMessage?: string | null }): string => run.errorMessage?.trim() || TEST_FAILED_WORDS;
