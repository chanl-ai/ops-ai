// uc-526 another team's records answer not found, ui layer: docs/usecases/agents-service/another-team-s-records-answer-not.md.
// Priya, in Operations, makes a case, a workflow and a run, and opens each one's page. Sam, signed in to Security, opens
// the same addresses: each page says not found and names neither Operations nor team_ops. Platform sign-in; no model.
import { check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD, PRIYA, agents, as, saveAndPublish, settled, start } from '../../lib/workflow_ui.mjs';

const SAM = 's.adeyemi@harborpine.example';
const TAG = Math.random().toString(36).slice(2, 6);
const ID = `uc526_note_${TAG}`;
const NOT_FOUND = /Not found|couldn.t find/i;
const SUBJECT = `Card dispute (uc-526 ${TAG})`;
const DEFINITION = `
schemaVersion: 2
id: ${ID}
name: Note (uc-526 ${TAG})
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Request}
  - {id: done, type: ops.flow.end, typeVersion: 1, name: End}
connections:
  - {from: {node: start, port: payload}, to: {node: done, port: in}}
`;

/**
 * A record's page once it shows `wanted`: the record's own name, the not-found words, or either. The words are looked for and
 * read in one step, since a page may draw its header again while it loads. When they never come, what the page shows
 * then is returned for the check to print.
 */
async function shown(page, url, wanted) {
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  const read = ([source, flags]) => {
    const text = (document.querySelector('main')?.innerText ?? '').replace(/\s+/g, ' ');
    return new RegExp(source, flags).test(text) && text;
  };
  const found = await page.waitForFunction(read, [wanted.source, wanted.flags], { timeout: 60_000 }).catch(() => null);
  return found ? found.jsonValue() : (await page.locator('main').innerText().catch(() => '')).replace(/\s+/g, ' ');
}

await withUiStack(
  async (consoleUrl, stack) => {
    await stack.startWorker();
    const P = await as(PRIYA);
    const caseRes = await fetch(`${agents}/v1/cases`, { method: 'POST', headers: P, body: JSON.stringify({ subject: SUBJECT, priority: 'high', customerId: 'C-526', customerName: 'Ann' }) });
    const caseId = (await caseRes.json()).data?.id;
    const made = await saveAndPublish(P, DEFINITION);
    const runId = made.live ? await start(P, ID, {}) : undefined;
    if (runId) await settled(P, runId);
    if (!caseId || !runId) throw new Error(`setup: case ${caseRes.status} ${caseId}, workflow live ${made.live}, run ${runId}`);
    const pages = [
      ['the case', `${consoleUrl}/cases/${caseId}`, SUBJECT],
      ['the workflow', `${consoleUrl}/workflows/definitions/${ID}`, `Note (uc-526 ${TAG})`],
      ['the run', `${consoleUrl}/workflows/runs/${runId}`, `Note (uc-526 ${TAG})`],
    ];

    const browser = await chromium.launch();
    const errors = [];
    try {
      const priya = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
      const sam = await consoleSignIn(browser, consoleUrl, SAM, PASSWORD, errors);
      for (const [what, url, name] of pages) {
        const itsName = name.replace(/[()]/g, '\\$&');
        const hers = await shown(priya, url, new RegExp(itsName));
        check(`3 Priya opens ${what} in Operations and sees it`, hers.includes(name) && !NOT_FOUND.test(hers), hers.slice(0, 300));
        // Whichever comes first, so a record drawn for a moment before the not-found answer fails check 4.
        const his = await shown(sam, url, new RegExp(`${itsName}|${NOT_FOUND.source}`, NOT_FOUND.flags));
        // The page header names the team Sam is in; the not-found answer itself must name no other team.
        const body = his.replace(/^.*?(Not found|We couldn.t find)/i, '$1');
        check(`4 Sam, in Security, opens ${what} and is told it is not found`, NOT_FOUND.test(his) && !his.includes(name), his.slice(0, 300));
        check(`5 the not-found page for ${what} names neither Operations nor team_ops`, !/Operations|team_ops/.test(body), body.slice(0, 300));
      }
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
