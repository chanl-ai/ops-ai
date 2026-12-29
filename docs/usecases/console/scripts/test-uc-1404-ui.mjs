// uc-1404 the workflow editor saves only what a person changed and undoes it step by step, ui layer:
// docs/usecases/console/workflow-editor-saves-only-changes.md. One builder edits one workflow of the script's own, which
// is never published, on the script's own stack or on staging (uiTarget, every name prefixed and cleaned up).
import { check, chromium, consoleSignIn, finish, uiTarget, withUiStack } from '@ops-ai/usecase-runner/harness';
import { editorOn, limitWorkflow, posOf, step, until } from '../../lib/workflow_editor.mjs';

const T = uiTarget('builder', { email: 'j.richardson@harborpine.example', password: 'northfield-demo' });
const ID = T.name('uc1404_limit');
// "Saves nothing" has no event to wait for, so those checks watch for one idle period (3 s) plus a margin. Every check
// that expects a save waits on the save itself instead.
const IDLE_MS = 3600;

try {
await withUiStack(
  async (consoleUrl) => {
    const J = await T.headers();
    const made = await fetch(`${T.agents}/v1/workflows/definitions`, { method: 'POST', headers: J, body: JSON.stringify({ definition: limitWorkflow(ID, T.name('Card limit change (uc-1404)', 'label')) }) });
    if (made.status !== 201) throw new Error(`setup: storing the workflow answered ${made.status} ${(await made.text()).slice(0, 300)}`);

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, T.email, T.password, errors);
      // Each step puts the stored copy back through the API, opens the page afresh and counts only the saves it sent.
      const { saves, open, settled: settle, onScreen, stepCard, dragStep, nameField, stored, restore } = editorOn(page, { consoleUrl, agents: T.agents, headers: J, id: ID });
      const baseline = await stored();
      const openNameOf = async (text) => {
        await restore(baseline);
        await open();
        await stepCard(text).click();
        await page.getByTestId('step-sheet').waitFor();
        await nameField().click();
      };

      await step('1 a change put back to what is stored saves nothing', async () => {
        await openNameOf('Note the new limit');
        const before = saves.length;
        await nameField().fill('Note the new limit, changed');
        await nameField().fill('Note the new limit');
        await nameField().blur();
        await page.waitForTimeout(IDLE_MS);
        check('1 a change put back to what is stored saves nothing', saves.length === before, { sent: saves.length - before });
        await settle();
      });

      await step('2 leaving a field saves it at once', async () => {
        await openNameOf('Note the new limit');
        const before = saves.length;
        await nameField().fill('Note the new limit, edited');
        await nameField().blur();
        // Well inside the 3 s idle wait: only the field being left can have sent it.
        const sent = await until(async () => saves.length > before, 'a save after the field was left', 1500).then(() => true, () => false);
        await settle();
        check('2 leaving a field saves it at once', sent && saves.length - before === 1, { sent, saves: saves.length - before });
      });

      await step('3 typing with short pauses saves nothing until the field is left', async () => {
        await openNameOf('Note the new limit');
        const before = saves.length;
        await nameField().fill('');
        for (const ch of 'abcdef') {
          await page.keyboard.type(ch);
          await page.waitForTimeout(1300);
        }
        const during = saves.length - before;
        await nameField().blur();
        check('3 typing with short pauses saves nothing until the field is left', during === 0, { savesWhileTyping: during });
        await until(async () => saves.length > before, 'the save after the field was left', 5_000);
        await settle();
      });

      await step('4 a slip of 2 px opens the step and saves nothing', async () => {
        await restore(baseline);
        await open();
        const box = await stepCard('Done').boundingBox();
        const press = async (dx, dy) => {
          await page.mouse.move(box.x + 40, box.y + 12);
          await page.mouse.down();
          if (dx || dy) await page.mouse.move(box.x + 40 + dx, box.y + 12 + dy, { steps: 2 });
          await page.mouse.up();
        };
        // A press that does not move opens the step: the control the slip is judged against.
        await press(0, 0);
        await page.getByTestId('step-sheet').waitFor({ timeout: 10_000 });
        await page.keyboard.press('Escape');
        await page.getByTestId('step-sheet').waitFor({ state: 'hidden' });
        const before = saves.length;
        await press(2, 1);
        const opened = await page.getByTestId('step-sheet').waitFor({ timeout: 3_000 }).then(() => true, () => false);
        await page.waitForTimeout(IDLE_MS);
        check('4 a slip of 2 px opens the step and saves nothing', opened && saves.length === before, { opened, saved: saves.length - before });
        await page.keyboard.press('Escape');
        await settle();
      });

      await step('5 undoing Tidy up leaves the layout on screen stored', async () => {
        const scattered = JSON.parse(JSON.stringify(baseline));
        const spots = { start: { x: 0, y: 0 }, note: { x: 640, y: 380 }, done: { x: 60, y: -320 } };
        for (const n of scattered.nodes) if (spots[n.id]) n.position = spots[n.id];
        await restore(scattered);
        const at = (d) => JSON.stringify(d.nodes.map((n) => [n.id, n.position.x, n.position.y]));
        if (at(await stored()) !== at(scattered)) throw new Error(`the scattered layout was not stored: ${at(await stored())}`);
        await open();
        const before = saves.length;
        await page.getByTestId('canvas-tidy').click();
        // The tidied layout is stored first, so the undo has to be stored as a change of its own.
        await until(async () => saves.length > before, 'the tidied layout to be sent', 10_000);
        await settle();
        if (at(await stored()) === at(scattered)) throw new Error('the tidied layout was not stored, so the undo proves nothing');
        const mid = saves.length;
        await page.getByRole('button', { name: 'Undo', exact: true }).click();
        const undoSent = await until(async () => saves.length > mid, 'the undone layout to be sent', 10_000).then(() => true, () => false);
        await settle();
        // The stored copy, read back two ways after a reload: the API, and the canvas the page draws from it. Scattered
        // means the last step sits above and left of the first, and the middle one below and right of both.
        const sent = { tidy: mid - before, undo: saves.length - mid, undoSent };
        await open();
        const drawn = Object.fromEntries((await onScreen()).map((n) => [n.name, n]));
        const [first, middle, last] = ['Limit asked', 'Note the new limit', 'Done'].map((name) => Object.entries(drawn).find(([k]) => k.includes(name))?.[1]);
        const scatteredOnScreen = !!(first && middle && last) && last.y < first.y && last.x < middle.x && middle.y > first.y && middle.x > first.x;
        check(
          '5 undoing Tidy up leaves the layout on screen stored',
          at(await stored()) === at(scattered) && scatteredOnScreen,
          { stored: at(await stored()), expected: at(scattered), drawn, sent },
        );
      });

      await step('6 one undo takes back a deleted step', async () => {
        await restore(baseline);
        await open();
        await stepCard('Done').click();
        await page.getByTestId('step-sheet').waitFor();
        await page.getByTestId('definition-node-delete').click();
        await page.getByTestId('step-sheet').waitFor({ state: 'hidden' });
        if ((await stepCard('Done').count()) !== 0) throw new Error('the step was not deleted');
        // The deletion is stored first, so the undo has to be stored as a change of its own.
        await until(async () => (await stored()).nodes.every((n) => n.id !== 'done'), 'the deletion to be stored', 15_000);
        await settle();
        const mid = saves.length;
        await page.getByTestId('definition-canvas').focus();
        await page.keyboard.press('Control+z');
        await until(async () => (await stepCard('Done').count()) === 1, 'the undone step to come back', 5_000).catch(() => undefined);
        const back = await stepCard('Done').count();
        await until(async () => saves.length > mid, 'the undo to be sent', 10_000).catch(() => undefined);
        await settle();
        // The stored copy, read back two ways after a reload: the API still holds the step and its link, and the page draws it.
        const shape = (d) => JSON.stringify({ nodes: d.nodes.map((n) => n.id).sort(), connections: d.connections.map((c) => `${c.from.node}>${c.to.node}`).sort() });
        await open();
        check(
          '6 one undo takes back a deleted step',
          back === 1 && (await stepCard('Done').count()) === 1 && shape(await stored()) === shape(baseline),
          { backBeforeReload: back, drawnAfterReload: await stepCard('Done').count(), stored: shape(await stored()), expected: shape(baseline) },
        );
      });

      await step('7 a drag of 4 px or more moves the step and saves once', async () => {
        await restore(baseline);
        await open();
        await settle();
        const before = saves.length;
        const box = await stepCard('Done').boundingBox();
        const drawnBefore = await onScreen();
        await page.mouse.move(box.x + 40, box.y + 12);
        await page.mouse.down();
        await page.mouse.move(box.x + 40, box.y + 12 + 12, { steps: 3 });
        await page.mouse.up();
        const moved = await until(async () => posOf(await stored(), 'done') !== posOf(baseline, 'done'), 'the 12 px move to be stored', 10_000).then(() => true, () => false);
        await settle();
        await page.waitForTimeout(IDLE_MS);
        const opened = await page.getByTestId('step-sheet').count();
        const drawnAfter = await onScreen();
        check('7 a drag of 4 px or more moves the step and saves once', moved && saves.length - before === 1 && opened === 0, { moved, saves: saves.length - before, opened, box, stored: posOf(await stored(), 'done'), base: posOf(baseline, 'done'), drawnBefore, drawnAfter });
      });

      // A drag of 4 px or more moves the step by what the pointer moved, not by what is left after the slip.
      for (const px of [4, 6]) {
        await step(`8 a drag of ${px} px moves the step by ${px} px and saves once`, async () => {
          await restore(baseline);
          await open();
          await settle();
          const before = saves.length;
          const yOf = async () => (await onScreen()).find((n) => n.name.includes('Done')).y;
          const box = await stepCard('Done').boundingBox();
          const was = await yOf();
          await page.mouse.move(box.x + 40, box.y + 12);
          await page.mouse.down();
          await page.mouse.move(box.x + 40, box.y + 12 + px, { steps: px });
          await page.mouse.up();
          await page.waitForTimeout(500);
          const drawn = (await yOf()) - was;
          await until(async () => saves.length > before, `the ${px} px move to be sent`, 10_000).catch(() => undefined);
          await settle();
          await page.waitForTimeout(IDLE_MS);
          check(`8 a drag of ${px} px moves the step by ${px} px and saves once`, Math.abs(drawn - px) <= 1 && saves.length - before === 1, { drawn, saves: saves.length - before });
        });
      }

      await step('9 undo takes back a move, a connection and an added step, each stored', async () => {
        await restore(baseline);
        await open();
        await settle();
        const counts = async () => {
          const d = await stored();
          return { nodes: d.nodes.length, links: d.connections.length, done: posOf(d, 'done') };
        };
        const base = await counts();
        const undo = async () => {
          await page.getByTestId('definition-canvas').focus();
          await page.keyboard.press('Control+z');
        };
        // A move.
        await dragStep('Done', 160);
        await until(async () => (await counts()).done !== base.done, 'the move to be stored', 10_000);
        await settle();
        await undo();
        await until(async () => (await counts()).done === base.done, 'the undone move to be stored', 10_000).catch(() => undefined);
        await settle();
        const afterMove = await counts();
        // A connection from the first step to the last, which the workflow does not have.
        const handle = (node, port) => page.locator(`.react-flow__handle[data-nodeid="${node}"][data-handleid="${port}"]`);
        const from = await handle('start', 'payload').boundingBox();
        const to = await handle('done', 'in').boundingBox();
        await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
        await page.mouse.down();
        await page.mouse.move(to.x + to.width / 2, to.y + to.height / 2, { steps: 12 });
        await page.mouse.up();
        await until(async () => (await counts()).links === base.links + 1, 'the new connection to be stored', 10_000);
        await settle();
        await undo();
        await until(async () => (await counts()).links === base.links, 'the undone connection to be stored', 10_000).catch(() => undefined);
        await settle();
        const afterConnect = await counts();
        // An added step.
        await page.keyboard.press('Escape');
        await page.getByTestId('definition-add-step').click();
        await page.locator('[data-type="ops.data.set"]').first().click();
        await until(async () => (await counts()).nodes === base.nodes + 1, 'the added step to be stored', 10_000);
        await settle();
        await page.keyboard.press('Escape');
        await undo();
        await until(async () => (await counts()).nodes === base.nodes, 'the undone add to be stored', 10_000).catch(() => undefined);
        await settle();
        const afterAdd = await counts();
        // Read back as a person sees it after a reload.
        await open();
        const drawn = await page.locator('[data-testid="definition-node"]').count();
        check(
          '9 undo takes back a move, a connection and an added step, each stored',
          afterMove.done === base.done && afterConnect.links === base.links && afterAdd.nodes === base.nodes && drawn === base.nodes,
          { base, afterMove, afterConnect, afterAdd, drawn },
        );
      });

      await step('10 Cmd+Z inside a panel field undoes the field, not the canvas', async () => {
        await restore(baseline);
        await open();
        await settle();
        // A canvas change to lose by mistake: the last step moved down.
        await dragStep('Done', 160);
        await until(async () => posOf(await stored(), 'done') !== posOf(baseline, 'done'), 'the move to be stored', 10_000);
        await settle();
        const moved = posOf(await stored(), 'done');
        await stepCard('Note the new limit').click();
        await page.getByTestId('step-sheet').waitFor();
        await nameField().click();
        await page.keyboard.press('End');
        await page.keyboard.type(' typed');
        const typed = await nameField().inputValue();
        // The field's own undo answers the platform's key: Command on a Mac, Control elsewhere.
        await page.keyboard.press('ControlOrMeta+z');
        const after = await nameField().inputValue();
        await nameField().blur();
        await settle();
        const still = posOf(await stored(), 'done');
        check('10 Cmd+Z inside a panel field undoes the field, not the canvas', typed.endsWith(' typed') && !after.endsWith(' typed') && still === moved && (await stepCard('Done').count()) === 1, { typed, after, moved, still });
      });

      await step('11 a touch drag at 390 wide moves a step', async () => {
        const context = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
        const phone = await context.newPage();
        phone.on('pageerror', (e) => errors.push(`touch: ${e.message}`));
        try {
          await restore(baseline);
          await phone.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await phone.getByLabel('Work email').fill(T.email);
          await phone.getByLabel('Password').fill(T.password);
          await phone.getByTestId('login-submit').click();
          await phone.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
          await phone.goto(`${consoleUrl}/build/workflows/definitions/${ID}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
          await phone.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
          await phone.waitForTimeout(800);
          // Any step drawn wholly inside the 390 px screen.
          const spot = await phone.locator('[data-testid="definition-node"]').evaluateAll((els) => {
            for (const e of els) {
              const b = e.getBoundingClientRect();
              if (b.x >= 0 && b.right <= 390 && b.y >= 0 && b.bottom <= 844) return { name: (e.textContent ?? '').trim(), x: b.x + b.width / 2, y: b.y + 10 };
            }
            return null;
          });
          if (!spot) throw new Error('no step is drawn inside the 390 px screen');
          const id = (await stored()).nodes.find((n) => spot.name.includes(n.name))?.id;
          const before = posOf(await stored(), id);
          const cdp = await context.newCDPSession(phone);
          const touch = (type, y) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: type === 'touchEnd' ? [] : [{ x: spot.x, y }] });
          await touch('touchStart', spot.y);
          for (let i = 1; i <= 8; i += 1) await touch('touchMove', spot.y + i * 12);
          await touch('touchEnd', spot.y + 96);
          const moved = await until(async () => posOf(await stored(), id) !== before, 'the touch move to be stored', 10_000).then(() => true, () => false);
          check('11 a touch drag at 390 wide moves a step', moved, { id, before, after: posOf(await stored(), id) });
        } finally {
          await context.close();
        }
      });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);
} finally {
  // Runs whether the checks passed or not: deletes everything the run's prefix made.
  T.cleanUp();
}

finish();
