// uc-1330 a chat reply survives rare connection faults, ui layer:
// docs/usecases/agents-service/a-chat-reply-survives-rare-connection-faults.md. Headless Chromium against the console with
// platform sign-in, on the scripted model. Steps 1 to 6 are a page that joined a running reply after a reload: she
// leaves between two connections, the connection keeps dropping, the server closes its stream, the cancel fails, the
// reply goes quiet, and another run takes it over. Steps 7 to 12 are the page that sent the message: the message never
// arrived, Retry is refused, a second tab did not know of the reply, and the reply reads as ended or goes quiet. Steps
// 13 to 20 are a stop that is slow, late or never confirmed, and what becomes of a message then.
// Each step has a window of its own and waits mostly for a held reply, so the lanes at the end go on side by side.
import { check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { CANCEL, FOLLOW, HELP, MESSAGES, NEXT, NOT_CONFIRMED, READ, STOPPED, WIRE, armed, chatReplies, isGet, isPost, pause, refuseWith, seen, sideBySide, startRelay, waitFor, whole } from '../../lib/chat_replies.mjs';
import { agents } from '../../lib/workflow_ui.mjs';

const SHOTS = evidenceDir('uc-1330', 'ui');
mkdirSync(SHOTS, { recursive: true });
const NOT_STOPPED = 'The reply could not be stopped. Try again.';
const DROPPED = 'The connection dropped before the reply finished. Reload the page to see how it ended.';
const NOT_ARRIVED = 'The connection dropped before the message arrived. Send it again.';
const LOST = 'The connection is lost. Waiting for it to come back…';
const closedStream = { status: 200, contentType: 'text/event-stream', body: '' };
const afterOf = (request) => Number(new URL(request.url()).searchParams.get('after'));
/** Answers reads of the conversation as they were before its first message. */
const asBefore = async (route) => {
  const answer = await route.fetch();
  const body = await answer.json();
  if (body.data?.messages) body.data.messages = [];
  return route.fulfill({ response: answer, json: body });
};

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    const { maya, call, thread, stored, last, asked, over, running, askElsewhere, endReply, open, warmUp } = await chatReplies({ browser, consoleUrl, errors });
    const shot = (page, name) => page.screenshot({ path: join(SHOTS, `${name}.png`) });

    // 1 Leaving between two connections. The follow is answered with a stream that closes with no last frame, so the
    // page reads the conversation and, finding the reply still running, pauses a second before it follows again.
    const leftBetweenConnections = async () => {
      const w = await open();
      const { page } = w;
      const follows = [];
      const heldFollows = [];
      const heldReads = [];
      const connected = new Set();
      let emptyFollows = Infinity;
      let holdReads = false;
      page.on('requestfailed', (r) => connected.delete(r));
      await page.route(FOLLOW, (route) => {
        if (!isGet(route)) return route.continue();
        follows.push(route.request());
        if (follows.length <= emptyFollows) return route.fulfill(closedStream);
        // Left unanswered: the page closes a connection it still owns when the person leaves, and it is counted then.
        connected.add(route.request());
        heldFollows.push(route);
      });
      await page.route(READ, (route) => (holdReads && follows.length > 0 && isGet(route) ? void heldReads.push(route) : route.continue()));
      const leave = async () => {
        await w.leaveChat();
        await w.box.waitFor({ state: 'detached', timeout: 20_000 });
        // The chat page closes its replies from a timer it sets as it goes; these are queued behind that one.
        await page.evaluate(() => new Promise((r) => setTimeout(() => setTimeout(r, 0), 0)));
      };

      // During the read: the conversation read is held, she leaves, and the read is answered afterwards.
      const reading = await w.begin(60);
      holdReads = true;
      await w.reload();
      const readHeld = await waitFor(() => heldReads.length > 0, 45_000);
      await leave();
      const before = follows.length;
      holdReads = false;
      for (const route of heldReads.splice(0)) await route.continue().catch(() => undefined);
      const afterRead = (await waitFor(() => follows.length > before, 5_000)) ? follows.length - before : 0;
      const readingStill = (await last(reading.tid))?.running === true;

      // During the pause: the read is answered at once and she leaves within the second after it. A page slower than
      // that has opened its next connection before she is gone, which says nothing about the pause: tried again.
      let pausing;
      let paused = false;
      let leftInPause = false;
      let leftAfterMs = 0;
      let followsInPause = 0;
      emptyFollows = 1;
      for (let go = 0; go < 3 && !leftInPause; go++) {
        if (pausing) await endReply(pausing.tid);
        pausing = await w.begin(60);
        follows.length = 0;
        const reread = armed(page.waitForResponse((r) => r.request().method() === 'GET' && READ.test(r.url()) && follows.length > 0, { timeout: 45_000 }));
        await w.reload();
        paused = await reread.then((r) => r.finished().then(() => true), () => false);
        const readAt = Date.now();
        await leave();
        leftAfterMs = Date.now() - readAt;
        leftInPause = follows.length === 1;
        // One trip through the network, so a request the page made as she left has been seen here.
        await page.evaluate(() => fetch(window.location.href).then(() => undefined, () => undefined));
        followsInPause = (await waitFor(() => follows.length > 1, 3_000)) ? follows.length - 1 : 0;
      }
      await waitFor(() => connected.size === 0, 5_000);
      const leftOpen = connected.size;
      const pausingStill = (await last(pausing.tid))?.running === true;
      for (const route of heldFollows.splice(0)) await route.abort().catch(() => undefined);
      await w.close();
      await endReply(reading.tid);
      await endReply(pausing.tid);
      check('1 a person who leaves chat while a rejoined reply is between two connections leaves no follow behind: none after the conversation read, none open after the pause', reading.running && readHeld && readingStill && afterRead === 0 && pausing.running && paused && leftInPause && followsInPause === 0 && pausingStill && leftOpen === 0, {
        running: reading.running && pausing.running,
        readHeld,
        followsAfterRead: afterRead,
        paused,
        leftInPause,
        leftAfterMs,
        followsInPause,
        leftOpen,
        stillRunning: readingStill && pausingStill,
      });
    };

    // 2 A connection that keeps dropping: every follow fails as it does with the network gone. The page tries three
    // times more, a little longer apart each time, then stops saying the reply is being written and says it stopped part-way.
    const keepsDropping = async () => {
      const w = await open();
      const { page } = w;
      const drops = [];
      await page.route(FOLLOW, (route) => (isGet(route) ? (drops.push(route.request()), route.abort('connectionreset')) : route.continue()));
      const dropping = await w.begin(60);
      await w.reload();
      const saidWorking = await seen(w.working, 25_000);
      const gaveUp = await seen(page.getByText('The answer stopped part-way'), 30_000);
      const tries = drops.length;
      const triedOn = await waitFor(() => drops.length > tries, 5_000);
      const stillRunning = (await last(dropping.tid))?.running === true;
      const told = {
        why: await page.getByText(DROPPED).count(),
        shown: await page.getByTestId('reply-error').last().innerText().catch(() => ''),
        retry: await w.log.getByRole('button', { name: 'Retry' }).count(),
        sendAgain: (await w.notSent.count()) + (await page.getByText(/send it again/i).count()),
        stillWorking: await w.working.count(),
        stop: await page.getByRole('button', { name: 'Stop' }).count(),
      };
      await shot(page, 'connection-dropped');
      await w.close();
      await endReply(dropping.tid);
      check('2 a rejoined reply whose connection keeps dropping is tried three times more, then the page stops saying it is working and says the answer stopped part-way, with nothing offered to send or run again', dropping.running && saidWorking && gaveUp && tries === 4 && !triedOn && stillRunning && told.why === 1 && told.retry === 0 && told.sendAgain === 0 && told.stillWorking === 0 && told.stop === 0, { running: dropping.running, saidWorking, gaveUp, follows: tries, triedOn, stillRunning, ...told });
    };

    // 3 A stream the server closes while the reply runs. The first follow is answered with the frames the run has
    // logged so far and then closed, as a server that restarts mid-reply closes it; the four after it are closed with
    // no frame, more closes in a row than a dropped connection gets tries. Later ones reach the service.
    const serverCloses = async () => {
      const w = await open();
      const { page } = w;
      const closes = [];
      const closing = await w.begin(35);
      const run = (await last(closing.tid))?.runId;
      // The run is stored before its first frame is, so the frames are read until there is one.
      let logged = '';
      let lastSeq = 0;
      await waitFor(async () => {
        logged = await fetch(`${agents}/v1/threads/${closing.tid}/runs/${run}/events?after=0&follow=false`, { headers: maya }).then((r) => r.text(), () => '');
        lastSeq = Math.max(0, ...[...logged.matchAll(/"seq":\s*(\d+)/g)].map((m) => Number(m[1])));
        return lastSeq > 0;
      }, 15_000);
      await page.route(FOLLOW, (route) => {
        if (!isGet(route)) return route.continue();
        closes.push(afterOf(route.request()));
        if (closes.length > 5) return route.continue();
        return route.fulfill({ ...closedStream, body: closes.length === 1 ? logged : '' });
      });
      await w.reload();
      const workingThrough = (await seen(w.working, 25_000)) && (await waitFor(() => closes.length > 5, 30_000)) && (await w.working.count()) === 1;
      await w.mark();
      const afterCloses = await w.ended(closing.tid);
      const afters = closes.slice(0, 6);
      // The reply has ended: a page opened on it now follows nothing.
      const followed = closes.length;
      await w.reload();
      const drawnAgain = await seen(w.log.getByText(afterCloses.content, { exact: true }), 30_000);
      const followsEnded = (await waitFor(() => closes.length > followed, 4_000)) ? closes.length - followed : 0;
      await w.close();
      check('3 a stream the server closes mid-reply, five times in a row, is joined again from the last frame read each time, and the reply ends whole, shown once; reloaded after its end, it is not followed', closing.running && lastSeq > 0 && workingThrough && afters[0] === 0 && afters.slice(1).every((a) => a === lastSeq) && whole(afterCloses) && drawnAgain && followsEnded === 0, { running: closing.running, lastSeq, workingThrough, afters, ...afterCloses, drawnAgain, followsEnded });
    };

    // 4 A Stop the server fails: the first cancel is answered 500. The run goes on, so she is told and Stop is
    // offered again; the second press reaches the service.
    const stopFails = async () => {
      const w = await open();
      const { page } = w;
      const failing = await w.reloadOnto(60);
      let failures = 0;
      await page.route(CANCEL, (route) => (isPost(route) && failures++ === 0 ? refuseWith(route, 500, 'internal', 'The run was not stopped.') : route.continue()));
      await w.press(w.stop);
      const toldFailed = await seen(page.getByText(NOT_STOPPED), 15_000);
      const offeredAgain = (await seen(w.stop, 5_000)) && (await w.stop.isEnabled().catch(() => false));
      const lineAfter = await w.line.innerText().catch(() => '');
      const then = await last(failing.tid);
      const runsOn = then?.stopping !== true && then?.running === true;
      await shot(page, 'stop-failed');
      // Pressed once the message has slid in: one that comes to rest over the button takes the press.
      await page.waitForTimeout(800);
      await w.press(w.stop);
      const secondKept = (await seen(w.stopping, 5_000)) && (await waitFor(async () => { const m = await last(failing.tid); return m?.stopping === true || m?.stopped === true; }, 15_000));
      await w.close();
      check('4 a Stop whose cancel fails says the reply could not be stopped and offers Stop again, and the second press asks the service to stop the run', failing.running && failing.joined && toldFailed && offeredAgain && /Still working/.test(lineAfter) && runsOn && secondKept && w.cancels.length === 2, { running: failing.running, joined: failing.joined, toldFailed, offeredAgain, lineAfter, runsOn, secondKept, cancels: w.cancels.length });
    };

    // 5 Two silent minutes. The window's clock is under the script's hand; its follow is left unanswered, as a
    // connection that stays open and carries nothing, and the clock is moved on two minutes.
    const twoQuietMinutes = async () => {
      const w = await open(undefined, { clock: true });
      const { page } = w;
      const silent = [];
      const silentRoutes = [];
      let readsAfterJoin = 0;
      await page.route(FOLLOW, (route) => {
        if (!isGet(route)) return route.continue();
        silent.push(afterOf(route.request()));
        return silent.length === 1 ? void silentRoutes.push(route) : route.continue();
      });
      page.on('request', (r) => r.method() === 'GET' && READ.test(r.url()) && silent.length > 0 && readsAfterJoin++);
      const tid = await thread('ag_fraud');
      askElsewhere(tid, `${HELP} (hold 30 seconds)`);
      const runs = await running(tid);
      await w.visit(tid);
      const joinedQuiet = (await seen(w.line, 45_000)) && (await waitFor(() => silent.length === 1, 10_000));
      const readsBefore = readsAfterJoin;
      await page.clock.fastForward(121_000);
      const joinedAgain = await waitFor(() => silent.length === 2, 15_000);
      const lineQuiet = await w.line.innerText().catch(() => '');
      const offered = (await w.notSent.count()) + (await page.getByText(/send it again/i).count());
      const runningQuiet = (await last(tid))?.running === true;
      const done = await over(tid, 120_000);
      const text = (await last(tid))?.content ?? '';
      const quietWhole = !!text && (await waitFor(async () => (await w.times(text)) === 1 && (await w.line.count()) === 0, 30_000));
      const failed = (await w.notSent.count()) + (await page.getByTestId('reply-error').count());
      for (const route of silentRoutes.splice(0)) await route.abort().catch(() => undefined);
      await w.close();
      check('5 a rejoined reply that says nothing for two minutes is looked up and followed again, still reads as working with nothing offered to send again, and ends whole', runs && joinedQuiet && joinedAgain && readsAfterJoin > readsBefore && /Still working/.test(lineQuiet) && offered === 0 && runningQuiet && done && quietWhole && failed === 0, { runs, joinedQuiet, joinedAgain, follows: silent, reads: readsAfterJoin - readsBefore, lineQuiet, offered, runningQuiet, done, quietWhole, failed });
    };

    // 6 Another run takes the reply over, as after its process died. No public route ends a process, so the browser
    // stands in for the service: the first run's stream closes with no last frame, the conversation then names the
    // reply under a second run, and what the page asks of that run goes to the one really writing the reply.
    const takenOver = async () => {
      const w = await open();
      const { page } = w;
      const taken = 'run_takenover';
      const followed = [];
      const stops = [];
      const heldFirst = [];
      const moving = await w.begin(30, WIRE);
      const dead = (await last(moving.tid))?.runId;
      const runOf = (request) => request.url().match(/\/runs\/([^/]+)\//)[1];
      const real = (request) => request.url().replace(`/runs/${taken}/`, `/runs/${dead}/`);
      await page.route(FOLLOW, (route) => {
        if (!isGet(route)) return route.continue();
        followed.push([runOf(route.request()), afterOf(route.request())]);
        return runOf(route.request()) === taken ? route.continue({ url: real(route.request()) }) : void heldFirst.push(route);
      });
      await page.route(CANCEL, (route) => {
        if (!isPost(route)) return route.continue();
        stops.push(runOf(route.request()));
        if (stops.at(-1) === taken) return route.continue({ url: real(route.request()) });
        // The stop named the run that died, so it reached nobody.
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { threadId: moving.tid, runId: dead, status: 'stopping' } }) });
      });
      let moved = false;
      await page.route(READ, async (route) => {
        if (!moved || !isGet(route)) return route.continue();
        const answer = await route.fetch();
        const body = await answer.json();
        const messages = body.data?.messages ?? [];
        const at = messages.findIndex((m) => m.running && m.runId === dead);
        if (at >= 0) messages.splice(at, 1, { ...messages[at], running: null, stopped: true }, { ...messages[at], id: 'm_takenover', runId: taken });
        return route.fulfill({ response: answer, json: body });
      });
      await w.reload();
      const joinedFirst = (await seen(w.line, 45_000)) && (await waitFor(() => heldFirst.length > 0, 10_000));
      await w.press(w.stop);
      await waitFor(() => stops.length > 0, 10_000);
      moved = true;
      for (const route of heldFirst.splice(0)) await route.fulfill(closedStream);
      const secondAsked = await waitFor(() => stops.length > 1 && followed.length > 1, 15_000);
      const keptAcross = await w.stopping.isVisible().catch(() => false);
      // The notice can show from the stand-in's own answer before the Stop has reached the run, so the stored ending
      // is waited for first, and the page is judged after it.
      await waitFor(async () => { const m = await last(moving.tid); return m?.stopped === true && !m.running; }, 90_000);
      const movedNotice = await seen(page.getByText(STOPPED), 90_000);
      const movedReply = await last(moving.tid);
      await shot(page, 'taken-over');
      await w.close();
      await endReply(moving.tid);
      check('6 a joined reply another run takes over is followed there from its first frame, a Stop already pressed is asked of that run too, and the reply ends stopped', moving.running && joinedFirst && secondAsked && JSON.stringify(followed) === JSON.stringify([[dead, 0], [taken, 0]]) && JSON.stringify(stops) === JSON.stringify([dead, taken]) && keptAcross && movedNotice && movedReply?.stopped === true && !movedReply.running, { running: moving.running, joinedFirst, follows: followed, cancels: stops, keptAcross, movedNotice, stopped: movedReply?.stopped });
    };

    // 7 Offline before the message leaves: nothing was stored, which only the read made once back can say.
    const offlineBeforeSend = async () => {
      const w = await open();
      const { page } = w;
      const tid = await w.visitEmpty();
      await w.mark();
      await w.box.fill(HELP);
      await page.context().setOffline(true);
      await w.send.click();
      const saysLost = await seen(page.getByText(LOST), 5_000);
      await page.waitForTimeout(3_000);
      const offeredOffline = (await w.notSent.count()) + (await w.retry.count());
      await page.context().setOffline(false);
      const offeredBack = await seen(w.notSent.getByText(NOT_ARRIVED), 15_000);
      const storedNone = (await asked(tid)) === 0;
      await shot(page, 'not-arrived');
      await w.press(w.retry);
      const afterRetry = await w.ended(tid);
      const questions = await w.times(HELP);
      const storedOnce = await asked(tid);
      await w.close();
      check('7 a message sent with the connection gone is offered to send again only once the page is back and the conversation does not hold it, and Retry sends it once', saysLost && offeredOffline === 0 && offeredBack && storedNone && whole(afterRetry) && questions === 1 && storedOnce === 1, { saysLost, offeredOffline, offeredBack, storedNone, ...afterRetry, questions, storedOnce });
    };

    // 8 The message arrives though its connection drops, and the read that follows is answered from before it was
    // stored, so Retry is offered; the read Retry makes is still answered so, and the service refuses the message, a
    // reply to that very message being written.
    const retryRefused = async () => {
      const w = await open();
      const { page } = w;
      const tid = await w.visitEmpty();
      await w.mark();
      const QUESTION = `${HELP} (hold 35 seconds)`;
      const answers = [];
      let early = true;
      let passed = 0;
      await page.route(MESSAGES, async (route) => {
        if (!isPost(route)) return route.continue();
        passed += 1;
        if (passed === 1) {
          route.fetch().catch(() => undefined);
          await running(tid, 30_000);
          return route.abort('connectionreset');
        }
        early = false;
        return route.continue();
      });
      page.on('response', (r) => r.request().method() === 'POST' && MESSAGES.test(r.url()) && answers.push(r.status()));
      await page.route(READ, (route) => (early && isGet(route) ? asBefore(route) : route.continue()));
      await w.box.fill(QUESTION);
      await w.send.click();
      const offeredEarly = await seen(w.retry, 45_000);
      await w.press(w.retry);
      const joinedOwn = await seen(w.working, 15_000);
      const ownStillRuns = (await last(tid))?.running === true;
      const questions = await w.times(QUESTION);
      await shot(page, 'retry-refused');
      const afterRefusal = await w.ended(tid);
      const questionsAtEnd = await w.times(QUESTION);
      const storedOnce = await asked(tid);
      await w.close();
      check('8 a Retry refused because the reply to that message is being written joins that reply, and the question shows once throughout', offeredEarly && answers.join() === '409' && joinedOwn && ownStillRuns && questions === 1 && whole(afterRefusal) && questionsAtEnd === 1 && storedOnce === 1, { offeredEarly, answers, joinedOwn, ownStillRuns, questions, ...afterRefusal, questionsAtEnd, storedOnce });
    };

    // 9 A second tab opened before the first message was sent still shows an empty conversation. What is sent there
    // is refused, and that refusal has the tab read the conversation and join the reply it did not know of.
    const unawareTab = async () => {
      const w = await open();
      const shared = await thread('ag_fraud');
      const other = await w.page.context().newPage();
      const otherReads = [];
      other.on('pageerror', (e) => errors.push(`second tab: ${e.message}`));
      other.on('requestfinished', (r) => r.method() === 'GET' && READ.test(r.url()) && otherReads.push(r.url()));
      const answers = [];
      other.on('response', (r) => r.request().method() === 'POST' && MESSAGES.test(r.url()) && answers.push(r.status()));
      await other.goto(`${consoleUrl}/chat/${shared}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const empty = other.getByText('No messages yet. Ask something below.');
      await empty.waitFor({ timeout: 120_000 });
      const FIRST = `${HELP} (hold 30 seconds)`;
      const SECOND = 'What do you need from me to hold a wire?';
      w.askIn(shared, FIRST).catch(() => undefined);
      const sharedRuns = await running(shared);
      const stillEmpty = await empty.isVisible();
      const otherLog = other.getByRole('log');
      const readsFirst = otherReads.length;
      await other.getByRole('textbox', { name: 'Message' }).fill(SECOND);
      await other.getByRole('button', { name: 'Send', exact: true }).click();
      const otherJoined = (await seen(other.getByText('Still working'), 15_000)) && (await other.getByRole('button', { name: 'Stop' }).isVisible());
      const otherRead = otherReads.length - readsFirst;
      const otherToast = await seen(other.getByText('A reply is already being written in this conversation.'), 5_000);
      const otherRunning = (await last(shared))?.running === true;
      const firstShown = await otherLog.getByText(FIRST, { exact: true }).count();
      await shot(other, 'second-tab-refused');
      const otherOffered = await seen(other.getByTestId('send-failed').getByText('Another reply was being written when you sent it. Send it again.'), 90_000);
      const firstReply = (await last(shared))?.content ?? '';
      const firstReplyShown = firstReply ? await otherLog.getByText(firstReply, { exact: true }).count() : 0;
      await other.getByRole('button', { name: 'Retry', exact: true }).click({ timeout: 5_000 }).catch(() => undefined);
      const secondAnswered = await waitFor(async () => (await asked(shared)) === 2 && (await over(shared, 1)), 90_000);
      const secondShown = (await seen(otherLog.getByText(SECOND, { exact: true }), 10_000)) ? await otherLog.getByText(SECOND, { exact: true }).count() : 0;
      await w.close();
      check('9 a message sent from a tab that did not know of the running reply is refused, and that tab then reads the conversation once, shows the reply with Stop, and offers the message again when it ends', sharedRuns && stillEmpty && answers[0] === 409 && otherJoined && otherRunning && otherRead === 1 && otherToast && firstShown === 1 && otherOffered && firstReplyShown === 1 && secondAnswered && secondShown === 1, { sharedRuns, stillEmpty, answers, otherJoined, otherRunning, reads: otherRead, otherToast, firstShown, otherOffered, firstReplyShown, secondAnswered, secondShown });
    };

    // 10 A reply whose process died reads as ended until another run takes it over. The browser stands in for that
    // gap: the reads leave the running reply out, then name it again. The open page finds it without a reload.
    const gapBetweenRuns = async () => {
      const w = await open();
      const { page } = w;
      const gap = await w.begin(35);
      let inGap = true;
      let gapReads = 0;
      await page.route(READ, async (route) => {
        if (!inGap || !isGet(route)) return route.continue();
        gapReads += 1;
        const answer = await route.fetch();
        const body = await answer.json();
        if (body.data?.messages) body.data.messages = body.data.messages.filter((m) => !m.running);
        return route.fulfill({ response: answer, json: body });
      });
      await w.reload();
      const question = w.log.getByText(`${HELP} (hold 35 seconds)`, { exact: true });
      await question.waitFor({ timeout: 60_000 });
      await w.mark();
      const sendInGap = (await seen(w.send, 5_000)) && (await w.working.count()) === 0;
      const lookedAgain = await waitFor(() => gapReads > 1, 10_000);
      inGap = false;
      const foundIt = await seen(w.working, 15_000);
      const gapRuns = (await last(gap.tid))?.running === true;
      const recovered = await w.ended(gap.tid);
      const questions = await question.count();
      await w.close();
      check('10 an open page whose reply read as ended while no run wrote it shows the reply another run goes on with, without a reload', gap.running && sendInGap && lookedAgain && foundIt && gapRuns && whole(recovered) && questions === 1, { running: gap.running, sendInGap, lookedAgain, foundIt, gapRuns, ...recovered, questions });
    };

    // 11 The service stores a message only after it has read the conversation's history and files, so a page back
    // online sooner reads that it never arrived. The reply is written and over by the time Retry is pressed.
    const retryReadsFirst = async () => {
      const w = await open();
      const { page } = w;
      const tid = await w.visitEmpty();
      await w.mark();
      let notYet = true;
      let posts = 0;
      await page.route(MESSAGES, (route) => {
        if (!isPost(route)) return route.continue();
        posts += 1;
        if (posts > 1) return route.continue();
        route.fetch().catch(() => undefined);
        return route.abort('connectionreset');
      });
      await page.route(READ, (route) => (notYet && isGet(route) ? asBefore(route) : route.continue()));
      await w.box.fill(HELP);
      await w.send.click();
      const offered = await seen(w.notSent.getByText(NOT_ARRIVED), 45_000);
      const done = await over(tid, 60_000);
      notYet = false;
      const readsBefore = w.reads.length;
      await w.press(w.retry);
      const readFirst = await waitFor(() => w.reads.length > readsBefore, 10_000);
      const afterRetry = await w.ended(tid);
      await page.waitForTimeout(2_000);
      const questions = await w.times(HELP);
      await shot(page, 'retry-reads-first');
      const storedOnce = await asked(tid);
      await w.close();
      check('11 Retry on a message that arrived after all reads the conversation first and shows its reply: the message is not sent again, and the question is shown and stored once', offered && done && readFirst && posts === 1 && whole(afterRetry) && questions === 1 && storedOnce === 1, { offered, done, readFirst, posts, ...afterRetry, questions, storedOnce });
    };

    // 12 Two minutes with no word of the reply on the page that sent the message, while the server's keep-alives go on
    // arriving, in a window whose clock the script moves on: three jumps of 70 seconds, with a wait for a
    // keep-alive between them.
    const quietSender = async () => {
      const tid = await thread('ag_fraud');
      const w = await open(tid, { clock: true });
      const { page } = w;
      const QUESTION = `${HELP} (hold 60 seconds)`;
      await w.box.fill(QUESTION);
      await w.send.click();
      const runs = await running(tid, 30_000);
      await page.waitForTimeout(2_000);
      await page.clock.fastForward(70_000);
      // The service sends a keep-alive every 15 seconds.
      for (let jump = 0; jump < 2; jump += 1) {
        await page.waitForTimeout(17_000);
        await page.clock.fastForward(70_000);
      }
      await page.waitForTimeout(2_000);
      const offered = (await w.notSent.count()) + (await w.retry.count());
      const stop = await w.stop.count();
      const stillRuns = (await last(tid))?.running === true;
      await shot(page, 'quiet-sender');
      const done = await over(tid, 60_000);
      const text = (await last(tid))?.content ?? '';
      const shown = !!text && (await waitFor(async () => (await w.times(text)) === 1, 30_000));
      const questions = await w.times(QUESTION);
      const storedOnce = await asked(tid);
      await w.close();
      check('12 a reply that says nothing for two minutes while the server keeps its connection alive goes on in the page that asked for it, and arrives whole, with nothing offered to send again', runs && offered === 0 && stop === 1 && stillRuns && done && shown && w.sends.length === 1 && questions === 1 && storedOnce === 1, { runs, offered, stop, stillRuns, done, shown, posts: w.sends.length, questions, storedOnce });
    };

    // 13 Stop on the page's own reply whose model call goes on for 75 seconds more. Until the run has ended the service
    // refuses a new message and does not name the reply stopped, so the page offers Send and reads "Stopped." only
    // then, without a reload, and the next message is answered.
    const slowStop = async () => {
      const w = await open();
      const { page } = w;
      const tid = await thread('ag_fraud');
      await w.askIn(tid, `${WIRE} (hold 75 seconds)`);
      await w.mark();
      const runs = await running(tid, 30_000);
      await w.press(w.stop);
      const pressedAt = Date.now();
      const sendSeen = [];
      let settled = false;
      const watching = (async () => {
        for (; !settled; await page.waitForTimeout(100)) if (await w.send.isVisible().catch(() => false)) sendSeen.push(Date.now() - pressedAt);
      })();
      const runEnded = await waitFor(async () => (await last(tid))?.running !== true, 110_000);
      const endedAfter = Date.now() - pressedAt;
      const letGo = await seen(w.send, 5_000);
      const saysStopped = await seen(page.getByText(STOPPED), 5_000);
      settled = true;
      await watching;
      // The conversation is read several times a second, so the end is known up to a second late.
      const tooEarly = sendSeen.filter((at) => at < endedAfter - 1_500);
      const stillStopping = await w.stopping.count();
      await w.say(NEXT);
      const next = await w.ended(tid);
      await w.close();
      check('13 a stopped reply whose model call goes on reads Stopping until its run has ended, then reads Stopped without a reload and the next message is answered', runs && runEnded && endedAfter > 60_000 && tooEarly.length === 0 && letGo && saysStopped && stillStopping === 0 && w.cancels.length === 1 && whole(next), { runs, runEnded, endedAfter, tooEarly: tooEarly.slice(0, 3), letGo, saysStopped, stillStopping, cancels: w.cancels.length, ...next });
    };

    // 14 A stop that reaches nobody: the browser answers the cancel itself, so the run goes on and its keep-alives go
    // on arriving. The page's clock is moved past the longest a reply may take, and the page stops waiting, in words.
    const stopReachesNobody = async () => {
      const tid = await thread('ag_fraud');
      const w = await open(undefined, { clock: true });
      const { page } = w;
      await page.route(CANCEL, (route) =>
        isPost(route)
          ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { threadId: tid, runId: route.request().url().split('/').at(-2), status: 'stopping' } }) })
          : route.continue(),
      );
      await w.visit(tid);
      await w.box.fill(`${HELP} (hold 75 seconds)`);
      await w.send.click();
      const runs = await running(tid, 30_000);
      await w.press(w.stop);
      const waits = await seen(w.stopping, 5_000);
      await page.clock.fastForward(70_000);
      await page.waitForTimeout(17_000);
      const waitsOn = await w.stopping.isVisible();
      await page.clock.fastForward(70_000);
      const saysSo = await seen(page.getByText(NOT_CONFIRMED), 10_000);
      const sendBack = await w.send.isVisible();
      const leftStopping = (await w.stopping.count()) === 0;
      const stillRuns = (await last(tid))?.running === true;
      await shot(page, 'stop-not-confirmed');
      // The run is stopped for real now and still waits for its model call: a message sent meanwhile is refused.
      await endReply(tid);
      await w.say(NEXT);
      const stillEnding = await seen(page.getByText('The last reply is still ending.'), 10_000);
      const keptMessage = await seen(page.getByText(NEXT, { exact: true }), 120_000);
      const keptRetry = await seen(w.retry, 120_000);
      await w.close();
      check('14 a stop the run never confirms does not hold the page on Stopping: after two and a half minutes it says so in words and offers Send', runs && waits && waitsOn && saysSo && sendBack && leftStopping && stillRuns && stillEnding && keptMessage && keptRetry, { runs, waits, waitsOn, saysSo, sendBack, leftStopping, stillRuns, stillEnding, keptMessage, keptRetry });
    };

    // 15 Think harder stores no question of its own: it answers the last one again. Its connection is cut in the middle
    // of the reply, with the first try to pick it up again, then once more before the page got a word of it.
    const thinkHarderDropped = async () => {
      const tid = await thread('ag_fraud');
      const w = await open(tid);
      const relay = await startRelay();
      const QUESTION = `${HELP} (hold 10 seconds)`;
      await w.say(QUESTION);
      const first = await over(tid);
      const again = async (drop) => {
        const [before, posts] = [(await last(tid))?.id, w.sends.length];
        await drop();
        const offered = await seen(w.retry, 6_000);
        if (offered) await w.press(w.retry);
        const done = await waitFor(async () => { const m = await last(tid); return m?.role === 'assistant' && m.id !== before && !m.running && !!m.content; }, 60_000);
        const text = (await last(tid))?.content ?? '';
        const shown = await waitFor(async () => (await w.send.isVisible()) && (await w.times(QUESTION)) === 1, 20_000);
        return { offered, done, shown, posts: w.sends.length - posts, questions: await asked(tid), replies: (await stored(tid)).length - (await asked(tid)), hasText: !!text, failed: await w.notSent.count() };
      };
      await w.send.waitFor({ timeout: 30_000 }).catch(() => undefined);
      await w.page.route(MESSAGES, relay.route('POST'));
      const middle = await again(async () => {
        await w.say('Think harder');
        await running(tid);
        await pause(2_000);
        let tries = 0;
        await w.page.route(FOLLOW, (route) => (isGet(route) && tries++ === 0 ? route.abort('connectionreset') : route.continue()));
        relay.cut();
      });
      await w.page.unroute(MESSAGES);
      await w.page.unroute(FOLLOW);
      let dropNext = true;
      await w.page.route(MESSAGES, async (route) => {
        if (!isPost(route) || !dropNext) return route.continue();
        dropNext = false;
        route.fetch().catch(() => undefined);
        await running(tid);
        return route.abort('connectionreset');
      });
      const early = await again(() => w.say('Think harder'));
      await w.page.screenshot({ path: join(SHOTS, 'think-harder-dropped.png') });
      relay.close();
      await w.close();
      const once = (r) => !r.offered && r.done && r.shown && r.posts === 1 && r.questions === 1 && r.replies === 1 && r.hasText && r.failed === 0;
      check('15 Think harder whose connection drops, in the middle or before its first word, is followed to its end: no Retry, one more reply in place of the last, and the question once', first && once(middle) && once(early), { first, middle, early });
    };

    // 16 Stop pressed while Retry still reads what became of the message: the message never arrived and is not sent.
    const stopDuringRetry = async () => {
      const tid = await thread('ag_fraud');
      const w = await open(tid);
      let refuse = true;
      await w.page.route(MESSAGES, (route) => (isPost(route) && refuse ? route.abort('connectionreset') : route.continue()));
      await w.say(HELP);
      const offered = await seen(w.retry, 20_000);
      refuse = false;
      const held = [];
      let hold = true;
      await w.page.route(READ, (route) => (hold && isGet(route) ? void held.push(route) : route.continue()));
      await w.press(w.retry);
      const checking = await waitFor(() => held.length > 0, 10_000);
      const pressed = await w.press(w.stop);
      hold = false;
      for (const route of held) await route.continue().catch(() => undefined);
      await pause(4_000);
      const sent = w.sends.length - 1;
      const kept = await w.times(HELP);
      const offeredStill = await w.retry.count();
      const none = await asked(tid);
      await w.page.screenshot({ path: join(SHOTS, 'stop-during-retry.png') });
      await w.press(w.retry);
      const answered = await over(tid);
      const once = await asked(tid);
      await w.close();
      check('16 Stop pressed while Retry reads the conversation sends nothing: the message stays with Retry, which then sends it once', offered && checking && pressed && sent === 0 && kept === 1 && offeredStill === 1 && none === 0 && answered && once === 1, { offered, checking, pressed, sent, kept, offeredStill, none, answered, once });
    };

    // 17 A message refused for a reply another page asked for is kept however the page's wait for that reply ends: its
    // connection drops for good, or a stop pressed on it is never confirmed.
    const refusedKept = async () => {
      const refusedThen = async (options, end) => {
        const tid = await thread('ag_fraud');
        const w = await open(tid, options);
        await w.log.getByText('No messages yet. Ask something below.').waitFor({ timeout: 60_000 });
        askElsewhere(tid, `${HELP} (hold 75 seconds)`);
        const runs = await running(tid);
        const letGo = await end.before(w);
        await w.say(NEXT);
        const refused = await seen(w.page.getByText('A reply is already being written in this conversation.'), 30_000);
        const joined = await seen(w.page.getByText('Still working'), 15_000);
        await end.after(w);
        const offered = await seen(w.retry, 20_000);
        const kept = await w.times(NEXT);
        const says = await w.notSent.innerText().catch(() => '');
        await w.page.screenshot({ path: join(SHOTS, `refused-kept-${end.name}.png`) });
        const runsOn = (await last(tid))?.running === true;
        await letGo();
        const done = await over(tid, 120_000);
        await w.press(w.retry);
        const answered = done && (await waitFor(async () => (await asked(tid)) === 2 && (await last(tid))?.role === 'assistant' && !(await last(tid)).running, 60_000));
        await w.close();
        return { ok: runs && refused && joined && offered && kept === 1 && says.includes(end.words) && runsOn && answered, runs, refused, joined, offered, kept, says, runsOn, answered };
      };
      const droppedEnd = refusedThen({}, {
        name: 'dropped',
        words: 'The answer stopped part-way',
        before: async (w) => {
          await w.page.route(FOLLOW, (route) => (isGet(route) ? route.abort('connectionreset') : route.continue()));
          return () => w.page.unroute(FOLLOW);
        },
        after: () => pause(8_000),
      });
      const unconfirmedEnd = refusedThen({ clock: true }, {
        name: 'unconfirmed',
        words: 'Stop is not confirmed',
        before: async (w) => {
          await w.page.route(CANCEL, (route) => (isPost(route) ? route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ success: true, data: { status: 'stopping' } }) }) : route.continue()));
          return () => w.page.unroute(CANCEL);
        },
        after: async (w) => {
          await w.press(w.stop);
          await w.passStopLimit();
        },
      });
      const [dropped, unconfirmed] = await Promise.all([droppedEnd, unconfirmedEnd]);
      check('17 a message refused because another reply was being written keeps its text and Retry when the page loses that reply or its stop is not confirmed, and says which', dropped.ok && unconfirmed.ok, { dropped, unconfirmed });
    };

    // 18 The answer to a Stop comes after its reply has ended and the next message was sent: that message's reply is not
    // this stop's to close. The browser holds the cancel and answers it as the service answers for an ended run.
    const lateStop = async () => {
      const tid = await thread('ag_fraud');
      const w = await open(tid);
      const held = [];
      await w.page.route(CANCEL, (route) => (isPost(route) ? void held.push(route) : route.continue()));
      await w.say(`${HELP} (hold 8 seconds)`);
      await running(tid);
      await w.press(w.stop);
      const first = await over(tid);
      const free = await seen(w.send, 20_000);
      await w.say(`${NEXT} (hold 15 seconds)`);
      const second = await waitFor(async () => (await asked(tid)) === 2 && (await last(tid))?.running === true, 30_000);
      await pause(1_500);
      const follows = w.follows.length;
      for (const route of held) await refuseWith(route, 409, 'run_finished', 'The run has already ended.');
      await pause(3_000);
      const stillOn = await w.stop.isVisible();
      const joined = w.follows.length - follows;
      const done = await over(tid);
      const text = (await last(tid))?.content ?? '';
      const shown = !!text && (await seen(w.log.getByText(text, { exact: true }), 20_000));
      await w.close();
      check('18 the late answer to a Stop leaves the reply to the next message alone: its stream stays open and brings it whole', first && free && second && held.length === 1 && stillOn && joined === 0 && done && shown, { first, free, second, cancels: held.length, stillOn, joined, done, shown });
    };

    // 19 The reply a page has joined moves to another run whose stop was pressed elsewhere. The browser stands in for the
    // second run, as in step 6, under the first one's stream, so its stop is never confirmed.
    const movedToStopped = async () => {
      const tid = await thread('ag_fraud');
      askElsewhere(tid, `${HELP} (hold 75 seconds)`);
      const runs = await running(tid);
      const [real, taken] = [(await last(tid))?.runId, 'run_takenover'];
      const w = await open(tid, { clock: true });
      const firstFollow = [];
      let moved = false;
      await w.page.route(FOLLOW, (route) => {
        if (!isGet(route)) return route.continue();
        if (route.request().url().includes(`/runs/${taken}/`)) return route.continue({ url: route.request().url().replace(`/runs/${taken}/`, `/runs/${real}/`) });
        return void firstFollow.push(route);
      });
      await w.page.route(READ, async (route) => {
        if (!moved || !isGet(route)) return route.continue();
        const answer = await route.fetch();
        const body = await answer.json();
        for (const m of body.data?.messages ?? []) if (m.runId === real) Object.assign(m, { id: 'm_takenover', runId: taken, stopping: true });
        return route.fulfill({ response: answer, json: body });
      });
      await w.page.reload({ waitUntil: 'domcontentloaded' });
      const joined = await waitFor(() => firstFollow.length > 0, 45_000);
      moved = true;
      for (const route of firstFollow) await route.fulfill(closedStream).catch(() => undefined);
      const waits = await seen(w.stopping, 15_000);
      await w.passStopLimit();
      const saysSo = await seen(w.page.getByText(NOT_CONFIRMED), 10_000);
      const free = await w.send.isVisible();
      const runsOn = (await last(tid))?.running === true;
      await w.close();
      await endReply(tid);
      check('19 a joined reply that moves to a run stopped elsewhere reads Stopping no longer than any other stop: then the page says it is not confirmed and offers Send', runs && joined && waits && saysSo && free && runsOn, { runs, joined, waits, saysSo, free, runsOn });
    };

    // 20 Two minutes in which the connection brings nothing at all, not even a keep-alive: the relay takes the message
    // and never answers. Retry finds the reply being written and shows that one.
    const twoSilentMinutes = async () => {
      const tid = await thread('ag_fraud');
      const w = await open(tid, { clock: true });
      const relay = await startRelay();
      relay.silent = true;
      await w.page.route(MESSAGES, relay.route('POST'));
      const QUIET = `${HELP} (hold 30 seconds)`;
      await w.say(QUIET);
      const runs = await running(tid);
      await w.page.clock.fastForward(121_000);
      const gaveUp = await seen(w.notSent.getByText('No reply after 2 minutes. The agent may be busy; send it again.'), 10_000);
      relay.silent = false;
      await w.press(w.retry);
      const joined = await seen(w.page.getByText('Still working'), 15_000);
      const runsOn = (await last(tid))?.running === true;
      const done = await over(tid);
      const text = (await last(tid))?.content ?? '';
      const shown = !!text && (await waitFor(async () => (await w.times(text)) === 1, 20_000));
      const questions = await w.times(QUIET);
      relay.close();
      await w.close();
      check('20 after two minutes without a word the page offers Retry, which joins the reply still being written: one message sent, the question and the reply once', runs && gaveUp && joined && runsOn && done && shown && questions === 1 && w.sends.length === 1 && (await asked(tid)) === 1, { runs, gaveUp, joined, runsOn, done, shown, questions, posts: w.sends.length, stored: await asked(tid) });
    };

    try {
      await warmUp();
      await sideBySide([
        [[1, leftBetweenConnections], [4, stopFails], [13, slowStop], [7, offlineBeforeSend]],
        [[2, keepsDropping], [3, serverCloses], [8, retryRefused], [16, stopDuringRetry]],
        [[5, twoQuietMinutes], [10, gapBetweenRuns], [15, thinkHarderDropped], [18, lateStop]],
        [[6, takenOver], [9, unawareTab], [12, quietSender], [11, retryReadsFirst]],
        [[14, stopReachesNobody], [17, refusedKept]],
        [[20, twoSilentMinutes], [19, movedToStopped]],
      ]);
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true },
);

finish();
