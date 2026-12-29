// uc-403 a workflow waits for a time or date and reminds a person, ui layer:
// docs/usecases/agents-service/wait-and-reminders.md. James saves the api script's three workflows and a second review; each run is read
// from its console page: the two-second Wait shows waiting and then Done, the date Wait's two outcomes, a review's
// reminders in Activity, and Priya (a team admin) deciding it in Human Tasks, after which no reminder follows while
// another review left waiting goes on getting them. Platform sign-in, no model call.
import { check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, PASSWORD, PRIYA, agents, as, decideInConsole, readRunPage, saveAndPublish, settled, start, until } from '../../lib/workflow_ui.mjs';

const TAG = Math.random().toString(36).slice(2, 6);
const PAUSE = `
schemaVersion: 2
id: uc403_pause_${TAG}
name: Pause two seconds (uc-403)
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Start}
  - {id: pause, type: ops.flow.wait, typeVersion: 1, name: Pause, parameters: {seconds: 2}}
  - {id: done, type: ops.flow.end, typeVersion: 1, name: Done, parameters: {outcome: done}}
connections:
  - {from: {node: start, port: payload}, to: {node: pause, port: in}}
  - {from: {node: pause, port: out}, to: {node: done, port: in}}
`;
const DUE = `
schemaVersion: 2
id: uc403_due_${TAG}
name: Wait for the response date (uc-403)
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Levy}
  - id: due
    type: ops.flow.wait
    typeVersion: 1
    name: Until the response date
    parameters: {mode: until, until: "$.input.respondBy"}
  - {id: done, type: ops.flow.end, typeVersion: 1, name: Due, parameters: {outcome: due}}
  - {id: bad, type: ops.flow.end, typeVersion: 1, name: Not a date, parameters: {outcome: not_a_date}}
connections:
  - {from: {node: start, port: payload}, to: {node: due, port: in}}
  - {from: {node: due, port: out}, to: {node: done, port: in}}
  - {from: {node: due, port: error}, to: {node: bad, port: in}}
`;
const reviewed = (id, title) => `
schemaVersion: 2
id: ${id}_${TAG}
name: ${title}, reminded (uc-403 ${TAG})
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Levy}
  - id: check
    type: ops.flow.humanReview
    typeVersion: 1
    name: ${title}
    parameters: {title: ${title} ${TAG}, remindEveryHours: 0.0006}
  - {id: approved, type: ops.flow.end, typeVersion: 1, name: Approved, parameters: {outcome: approved}}
  - {id: rejected, type: ops.flow.end, typeVersion: 1, name: Rejected, parameters: {outcome: rejected}}
connections:
  - {from: {node: start, port: payload}, to: {node: check, port: in}}
  - {from: {node: check, port: approve}, to: {node: approved, port: in}}
  - {from: {node: check, port: reject}, to: {node: rejected, port: in}}
`;
const REMIND = reviewed('uc403_remind', 'Check the levy');
// Left waiting to the end: its reminders show that the time for one has passed.
const LEFT = reviewed('uc403_left', 'Check the order');

const remindersOf = async (headers, workflow) =>
  (await (await fetch(`${agents}/v1/activity?kind=reminder&source=${encodeURIComponent(`workflow:${workflow}`)}&page=1&pageSize=1`, { headers })).json()).data.pagination.total;
/** How many reminders of a workflow Activity lists, from its pager once the page has drawn the server's own answer. */
async function remindersShown(page, consoleUrl, workflow) {
  const answered = page.waitForResponse((r) => /\/v1\/activity\?/.test(r.url()) && r.url().includes(workflow) && r.request().method() === 'GET' && r.ok(), { timeout: 120_000 });
  await page.goto(`${consoleUrl}/activity?kind=reminder&source=${encodeURIComponent(`workflow:${workflow}`)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  const { total } = (await (await answered).json()).data.pagination;
  if (total === 0) return 0;
  await page.getByTestId('table-pager').getByText(new RegExp(`^${total} `)).waitFor({ timeout: 60_000 });
  return total;
}

await withUiStack(
  async (consoleUrl, stack) => {
    const J = await as(JAMES);
    const made = [];
    for (const y of [PAUSE, DUE, REMIND, LEFT]) made.push(await saveAndPublish(J, y));
    check('0 the four workflows save and go live', made.every((m) => m.saved.status === 201 && m.live), made.map((m) => [m.id, m.saved.status, m.asked.data?.status]));
    const [pause, due, remind, left] = made.map((m) => m.id);
    const worker = await stack.startWorker();

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      const paused = await start(J, pause, {});
      // The worker is stopped as soon as the run waits, so the page has all the time it needs to draw the wait.
      let waits = false;
      for (const end = Date.now() + 60_000; !waits && Date.now() < end; await new Promise((r) => setTimeout(r, 100)))
        waits = (await (await fetch(`${agents}/v1/runs/${paused}`, { headers: J })).json()).data?.status === 'waiting';
      await worker.stop();
      const waitingPage = await readRunPage(page, consoleUrl, paused);
      await stack.startWorker();
      // The page is left alone: it follows the run to its end by itself.
      await page.getByTestId('run-result').waitFor({ timeout: 60_000 }).catch(() => undefined);
      const then = (await page.getByTestId('run-status').innerText()).trim();
      const outcome = await page.getByTestId('run-result').getAttribute('data-outcome', { timeout: 5_000 }).catch(() => null);
      const run = await settled(J, paused, { seconds: 30 });
      const tries = run?.steps?.find((s) => s.nodeId === 'pause')?.attempts ?? [];
      const took = Date.parse(tries.at(-1)?.finishedAt) - Date.parse(tries[0]?.startedAt);
      check(
        '1 the two-second Wait shows waiting on its page, then Done',
        !!waits && /waiting/i.test(waitingPage.status) && !!waitingPage.waiting && /succeeded/i.test(then) && outcome === 'done' && took >= 2000,
        { first: waitingPage.status, notice: waitingPage.waiting, then, outcome, took },
      );

      const past = await start(J, due, { respondBy: '2020-01-31' });
      const junk = await start(J, due, { respondBy: 'next Friday' });
      await settled(J, past, { seconds: 15 });
      await settled(J, junk, { seconds: 15 });
      const [pastPage, junkPage] = [await readRunPage(page, consoleUrl, past), await readRunPage(page, consoleUrl, junk)];
      check(
        '2 a past date goes on at once, and a value that is not a date ends Not a date, each on its run page',
        pastPage.outcome === 'due' && junkPage.outcome === 'not_a_date' && junkPage.count('bad') === 1,
        { past: pastPage.outcome, junk: junkPage.outcome, steps: junkPage.steps.map((s) => s.nodeId) },
      );

      const [reminded] = await Promise.all([start(J, remind, {}), start(J, left, {})]);
      // Reminders come about every two seconds; the page is read again until two are listed.
      const two = await until(async () => {
        const shown = await remindersShown(page, consoleUrl, remind);
        return shown >= 2 ? shown : undefined;
      }, 90);
      const row = await page.getByRole('row').filter({ hasText: `Check the levy ${TAG}` }).first().innerText().catch(() => '');
      const waiting = await settled(J, reminded, { orWaiting: true, seconds: 30 });
      check('3 a review left waiting is reminded, the reminders are listed in Activity, and the run keeps waiting', (two ?? 0) >= 2 && /Reminder/.test(row) && waiting?.status === 'waiting', { listed: two, row: row.replace(/\s+/g, ' '), run: waiting?.status });

      const priya = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
      const decided = await decideInConsole(priya, consoleUrl, waiting);
      const approved = await settled(J, reminded, { seconds: 60 });
      const count = await remindersShown(page, consoleUrl, remind);
      // Time for a reminder has passed twice over once the review left waiting has had two more.
      const others = await remindersOf(J, left);
      const more = await until(async () => {
        const now = await remindersOf(J, left);
        return now >= others + 2 ? now : undefined;
      }, 90);
      const later = await remindersShown(page, consoleUrl, remind);
      const after = await readRunPage(page, consoleUrl, reminded);
      check(
        '4 Priya approves in Human Tasks, the run page shows it approved, and no reminder follows',
        decided === 200 && approved?.outcome === 'approved' && after.outcome === 'approved' && !!more && count >= 2 && later === count,
        { decided, outcome: after.outcome, before: count, after: later, left: [others, more] },
      );
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
