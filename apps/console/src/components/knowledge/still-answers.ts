/** What the document page and the lists say when an earlier version is still searched. A plain module so the document
 * core's node tests can import it. */
export const stillAnswers = (version: string): string => `Version ${version.replace(/^v/, '')} still answers`;
