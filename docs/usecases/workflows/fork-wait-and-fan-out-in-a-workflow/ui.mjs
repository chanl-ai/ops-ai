// uc-400 fork, wait and fan out in a workflow, ui layer: docs/usecases/workflows/fork-wait-and-fan-out-in-a-workflow/page.md.
// James publishes a two-checks workflow with a Join, three wait workflows and a case and intake that starts one child per
// person; the stack's worker runs them. Each run is read from its console page: the Join and the decision once, the
// waits' outcomes, a review's reminders in Activity, and the intake's three children. Priya decides the review in Human
// Tasks. Platform sign-in, no model call.
import { check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, PASSWORD, PRIYA, agents, as, decideInConsole, readRunPage, saveAndPublish, settled, start, until } from '../../lib/workflow_ui.mjs';

const TAG = Math.random().toString(36).slice(2, 6);
const SET = 'type: ops.data.set, typeVersion: 1';
const JOIN = 'type: ops.flow.join, typeVersion: 1, name: Join';
const PLAIN = `${SET}, name: Meet, parameters: {values: {met: true}}`;

const definition = (id, meet) => `
schemaVersion: 2
id: ${id}
name: Two checks then one decision ${TAG}
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Request}
  - {id: fields, ${SET}, name: Fields, parameters: {values: {amount: "$.input.amount"}}}
  - {id: limits, ${SET}, name: Check limits, parameters: {values: {withinLimit: true}}}
  - id: sanctions
    type: ops.flow.if
    typeVersion: 1
    name: Screen the payee?
    parameters: {conditions: [{left: "$.input.screen", op: eq, right: true}]}
  - {id: screen, ${SET}, name: Screen, parameters: {values: {listed: false}}}
  - {id: screened, ${SET}, name: Screened, parameters: {values: {clear: true}}}
  - {id: meet, ${meet}}
  - {id: decide, ${SET}, name: Decide, parameters: {values: {both: "$.nodes.meet.out"}}}
  - {id: done, type: ops.flow.end, typeVersion: 1, name: Done, parameters: {outcome: decided}}
connections:
  - {from: {node: start, port: payload}, to: {node: fields, port: in}}
  - {from: {node: fields, port: out}, to: {node: limits, port: in}}
  - {from: {node: fields, port: out}, to: {node: sanctions, port: in}}
  - {from: {node: sanctions, port: "true"}, to: {node: screen, port: in}}
  - {from: {node: sanctions, port: "false"}, to: {node: meet, port: in}}
  - {from: {node: screen, port: out}, to: {node: screened, port: in}}
  - {from: {node: screened, port: out}, to: {node: meet, port: in}}
  - {from: {node: limits, port: out}, to: {node: meet, port: in}}
  - {from: {node: meet, port: out}, to: {node: decide, port: in}}
  - {from: {node: decide, port: out}, to: {node: done, port: in}}
`;

const PAUSE = `
schemaVersion: 2
id: uc403_pause_${TAG}
name: Pause two seconds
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
name: Wait for the response date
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
const REMIND = `
schemaVersion: 2
id: uc403_remind_${TAG}
name: Check the levy, reminded ${TAG}
nodes:
  - {id: start, type: ops.trigger.request, typeVersion: 1, name: Levy}
  - id: check
    type: ops.flow.humanReview
    typeVersion: 1
    name: Check the levy
    parameters: {title: Check the levy ${TAG}, remindEveryHours: 0.0006}
  - {id: approved, type: ops.flow.end, typeVersion: 1, name: Approved, parameters: {outcome: approved}}
  - {id: rejected, type: ops.flow.end, typeVersion: 1, name: Rejected, parameters: {outcome: rejected}}
connections:
  - {from: {node: start, port: payload}, to: {node: check, port: in}}
  - {from: {node: check, port: approve}, to: {node: approved, port: in}}
  - {from: {node: check, port: reject}, to: {node: rejected, port: in}}
`;

const RUN = TAG;
const CHILD = `uc209_case_${RUN}`;
const INTAKE = `uc209_intake_${RUN}`;
const PERSONS = [{ name: 'Ana Silva' }, { name: 'Bo Chen' }, { name: 'Cy Okafor' }];
const node = (id, type, name, parameters = {}) => ({ id, type, typeVersion: 1, name, parameters });
const wire = (a, port, b) => ({ from: { node: a, port }, to: { node: b, port: 'in' } });
const CASE = {
  schemaVersion: 2,
  id: CHILD,
  name: `Levy case ${RUN}`,
  nodes: [node('in', 'ops.trigger.request', 'Request'), node('done', 'ops.flow.end', 'Open', { outcome: 'open' })],
  connections: [wire('in', 'payload', 'done')],
};
const INTAKE_DEF = {
  schemaVersion: 2,
  id: INTAKE,
  name: `Levy intake ${RUN}`,
  nodes: [
    node('in', 'ops.trigger.request', 'Request'),
    node('open', 'ops.action.workflow', 'Open a case per person', { workflow: CHILD, forEach: '$.input.persons', input: { name: '$.item.name', position: '$.index', notice: '$.input.notice' } }),
    node('done', 'ops.flow.end', 'Cases opened', { outcome: 'cases_opened' }),
    node('failed', 'ops.flow.end', 'Not opened', { outcome: 'not_opened' }),
  ],
  connections: [wire('in', 'payload', 'open'), wire('open', 'started', 'done'), wire('open', 'error', 'failed')],
};


await withUiStack(
  async (consoleUrl, stack) => {
    const J = await as(JAMES);
    const id = `uc400_${TAG}`;
    const made = await saveAndPublish(J, definition(id, JOIN));
    check('1 the workflow with a Join saves with no warning and goes live', made.saved.status === 201 && (made.saved.data?.warnings ?? []).length === 0 && made.live, { saved: made.saved.status, warnings: made.saved.data?.warnings, asked: made.asked.data?.status });
    await stack.startWorker();
    const both = await start(J, id, { amount: 900, screen: true });
    const skipped = await start(J, id, { amount: 50, screen: false });
    const [first, second] = [await settled(J, both), await settled(J, skipped)];

    const made403 = await Promise.all([PAUSE, DUE, REMIND].map((y) => saveAndPublish(J, y)));
    check('5 the three workflows save and go live', made403.every((m) => m.saved.status === 201 && m.live), made403.map((m) => [m.id, m.saved.status, m.asked.data?.status]));
    const [pause, due, remind] = made403.map((m) => m.id);

    const made209 = [await saveAndPublish(J, CASE), await saveAndPublish(J, INTAKE_DEF)];
    check('10 James publishes the case and the intake', made209.every((m) => m.saved.status === 201 && m.live), made209.map((m) => [m.saved.status, m.asked.data?.status]));
    const parentId = await start(J, INTAKE, { notice: `N-${RUN}`, persons: PERSONS });
    const parent = await settled(J, parentId);
    const childrenOf = async (id) => ((await (await fetch(`${agents}/v1/runs?workflowId=${CHILD}&pageSize=100`, { headers: J })).json()).data?.data ?? []).filter((r) => r.createdBy === `run:${id}`);
    await until(async () => (await childrenOf(parentId)).filter((r) => r.status === 'succeeded').length === 3, 60);


    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      const one = await readRunPage(page, consoleUrl, both);
      check(
        '2 both branches reach the Join: the run page shows both checks, then the Join and the decision once',
        first?.status === 'succeeded' && /done|succeeded/i.test(one.status) && one.count('limits') === 1 && one.count('screened') === 1 && one.count('meet') === 1 && one.count('decide') === 1,
        { status: one.status, steps: one.steps.map((s) => s.nodeId) },
      );
      const twoPage = await readRunPage(page, consoleUrl, skipped);
      check(
        '3 the If skips the screening: the run page has no screening step, and the Join and the decision once',
        second?.status === 'succeeded' && twoPage.count('screen') === 0 && twoPage.count('screened') === 0 && twoPage.count('meet') === 1 && twoPage.count('decide') === 1,
        { status: twoPage.status, steps: twoPage.steps.map((s) => s.nodeId) },
      );

      // Non-vacuous pair with step 0: the same fork without a Join is marked on its meeting step.
      const plainId = `uc400_plain_${TAG}`;
      const plain = await saveAndPublish(J, definition(plainId, PLAIN));
      await page.goto(`${consoleUrl}/workflows/${plainId}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('definition-problems').getByText(/warning/).waitFor({ timeout: 60_000 }).catch(() => undefined);
      const marked = await page.locator('[data-node-id="meet"] [data-testid="node-warning"]').count();
      check('4 the fork meeting at a plain step saves, and the editor marks that step with a warning', plain.saved.status === 201 && marked === 1, { saved: plain.saved.status, marked, warnings: plain.saved.data?.warnings });
      const began = Date.now();
      const paused = await start(J, pause, {});
      await settled(J, paused, { orWaiting: true, seconds: 10 });
      const waitingPage = await readRunPage(page, consoleUrl, paused);
      const finished = await settled(J, paused, { seconds: 30 });
      const donePage = await readRunPage(page, consoleUrl, paused);
      check(
        '6 the two-second Wait shows waiting on its page, then Done, no sooner than two seconds after it started',
        /waiting|running/i.test(waitingPage.status) && finished?.outcome === 'done' && donePage.outcome === 'done' && Date.now() - began >= 2000,
        { first: waitingPage.status, then: donePage.status, outcome: donePage.outcome },
      );

      const past = await start(J, due, { respondBy: '2020-01-31' });
      const junk = await start(J, due, { respondBy: 'next Friday' });
      await settled(J, past, { seconds: 15 });
      await settled(J, junk, { seconds: 15 });
      const [pastPage, junkPage] = [await readRunPage(page, consoleUrl, past), await readRunPage(page, consoleUrl, junk)];
      check(
        '7 a past date goes on at once, and a value that is not a date ends Not a date, each on its run page',
        pastPage.outcome === 'due' && junkPage.outcome === 'not_a_date' && junkPage.count('bad') === 1,
        { past: pastPage.outcome, junk: junkPage.outcome, steps: junkPage.steps.map((s) => s.nodeId) },
      );

      const reminded = await start(J, remind, {});
      const rows = async () => {
        await page.goto(`${consoleUrl}/activity?kind=reminder`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByRole('row').nth(1).waitFor({ timeout: 30_000 }).catch(() => undefined);
        return page.getByRole('row').filter({ hasText: `Check the levy ${TAG}` }).count();
      };
      // Reminders come about every two seconds; the page is read again until two are listed.
      const two = await until(async () => ((await rows()) >= 2 ? await rows() : undefined), 40);
      const waiting = await settled(J, reminded, { orWaiting: true, seconds: 5 });
      check('8 a review left waiting is reminded, the reminders are listed in Activity, and the run keeps waiting', (two ?? 0) >= 2 && waiting?.status === 'waiting', { listed: two, run: waiting?.status });

      const priya = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
      const decided = await decideInConsole(priya, consoleUrl, waiting);
      const approved = await settled(J, reminded, { seconds: 20 });
      // A reminder already on its way when the decision lands is still listed once; the count is taken when two reads agree.
      let count = await rows();
      for (let i = 0; i < 5; i++) {
        await new Promise((r) => setTimeout(r, 2500));
        const again = await rows();
        if (again === count) break;
        count = again;
      }
      await new Promise((r) => setTimeout(r, 4000));
      const later = await rows();
      const after = await readRunPage(page, consoleUrl, reminded);
      check(
        '9 Priya approves in Human Tasks, the run page shows it approved, and no reminder follows',
        decided === 200 && approved?.outcome === 'approved' && after.outcome === 'approved' && later === count,
        { decided, outcome: after.outcome, before: count, after: later },
      );
      const shown = await readRunPage(page, consoleUrl, parentId);
      const byPosition = (await childrenOf(parentId)).sort((a, b) => a.input.position - b.input.position).map((r) => r.id);
      check(
        "11 the intake's run page lists the three children it started, in item order",
        parent?.status === 'succeeded' && shown.outcome === 'cases_opened' && shown.children.length === 3 && shown.children.join() === byPosition.join(),
        { outcome: shown.outcome, shown: shown.children, byPosition },
      );
      // Each listed child opens on a page that shows the person it was started for.
      const named = [];
      for (const [i, id] of shown.children.entries()) {
        await page.goto(`${consoleUrl}/workflows/runs/${id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('run-status').waitFor({ timeout: 60_000 });
        named.push((await page.getByText(PERSONS[i].name).count()) > 0);
      }
      check("12 each child's run page shows the person it was started for", named.length === 3 && named.every(Boolean), named);

      const trialId = await start(J, INTAKE, { notice: 'T', persons: PERSONS.slice(0, 1) }, { mode: 'test' });
      await settled(J, trialId);
      await until(async () => (await childrenOf(trialId)).length === 1, 30);
      const trial = await readRunPage(page, consoleUrl, trialId);
      const modes = (await childrenOf(trialId)).map((r) => r.mode);
      check("13 a test run's page lists its one child, and that child is a test run", trial.children.length === 1 && modes.join() === 'test', { listed: trial.children, modes });
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
