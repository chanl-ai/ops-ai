/** One plain sentence for a call that failed, whatever the server said: what did not finish and what to do. The
 * server's own message (a class name, a status line) is for the logs, not for the person. */
export const plainFailure = (what: string): string => `${what} did not finish. Try again in a moment.`;
