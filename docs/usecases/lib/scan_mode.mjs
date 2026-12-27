// Whether the run's stack scans files, and the one line its upload box ends on: a ui script reads the mode from
// files-service and expects the words that belong to it, so a wrong label is red on a stack with a scanner and without.
import { FILES_PORT } from '@ops-ai/usecase-runner/harness';

/** `{ scanned, uploaded }` as files-service answers the console for the person these headers sign in. */
export async function scanMode(headers) {
  const r = await fetch(`http://127.0.0.1:${FILES_PORT}/v1/files/limits`, { headers });
  const scanned = (await r.json().catch(() => ({}))).data?.scanning;
  if (typeof scanned !== 'boolean') throw new Error(`setup: files-service did not say whether it scans: ${r.status}`);
  return { scanned, uploaded: scanned ? 'Uploaded · scan clean' : 'Uploaded · not scanned' };
}
