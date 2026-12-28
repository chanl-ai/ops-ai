// uc-959 steps 40 to 44: a plan step that waits for a person is drawn waiting, not failed, says who it waits for, and
// goes on or ends as the person decides. 1440 and 390 wide go on side by side, each in a window of its own;
// `UC_959_STEPS=waiting` runs these steps alone.
import { check, replyDone } from '@ops-ai/usecase-runner/harness';
import { join } from 'node:path';
import { specBody } from '../../lib/agent_save.mjs';
import { WIRE } from '../../lib/chat_replies.mjs';
import { PASSWORD, agents } from '../../lib/workflow_ui.mjs';

/** Every word these steps look for: what follows a step's title, and the state its icon's label gives. */
const WORDS = {
  team: 'waiting for Operations to approve',
  reviewer: 'waiting for a reviewer to approve',
  answer: 'waiting for you',
  approved: 'approved',
  refused: 'not approved',
  goesOn: 'continued in the next reply',
  waiting: 'Waiting',
  failed: 'Failed',
  done: 'Done',
};
const SIZES = [{ name: '1440', width: 1440, height: 1000 }, { name: '390', width: 390, height: 844 }];
// The team whose reviewers decide is Operations. The note's card names it too; the wire hold's card names Fraud
// Operations, which no check asks.
const NOTE_TOOL = 'add_customer_note';
const NOTE = `call ${NOTE_TOOL} {"customer_id": "CUS-1001", "note": "Called about the levy"}`;
const QUESTION = { question: 'Which day suits you?', fields: [{ key: 'day', label: 'Day', type: 'select', options: ['Thursday', 'Friday'], required: true }] };
const PLAN = { title: 'Book the visit', why: 'The day is not known.', steps: [{ title: 'Ask for the day', status: 'doing' }, { title: 'Book it', status: 'todo' }] };
const ASK = `make these calls ${JSON.stringify([{ tool: 'plan', arguments: PLAN }, { tool: 'ask_person', arguments: QUESTION }])}`;

export async function waitingSteps({ call, thread, open, admin, shots }) {
  // An agent of its own that may write a note.
  const made = await call('/v1/agents', { method: 'POST', body: JSON.stringify({ name: 'Visit planner', role: 'Books visits and keeps notes' }) }, admin);
  const id = made.body.data?.id;
  if (!id) throw new Error(`setup: the agent was not created (${made.status} ${JSON.stringify(made.body).slice(0, 300)})`);
  const saved = await call(`/v1/agents/${id}/spec`, { method: 'PUT', body: JSON.stringify(await specBody(agents, admin, id, { toolIds: [NOTE_TOOL] })) }, admin);
  const live = await call(`/v1/agents/${id}/publish-requests`, { method: 'POST', body: JSON.stringify({ version: saved.body.data?.version, note: 'uc-959' }) }, admin);
  if (live.status >= 300) throw new Error(`setup: the agent was not published (${saved.status}, ${live.status} ${JSON.stringify(live.body).slice(0, 300)})`);

  const decide = async (tid, body) => {
    const up = await call('/v1/auth/step-up', { method: 'POST', body: JSON.stringify({ password: PASSWORD }) }, admin);
    return (await call(`/reviews/${tid}/decision`, { method: 'POST', body: JSON.stringify({ ...body, stepUpToken: up.body.data?.token }) }, admin)).status;
  };

  const atWidth = async ({ name: at, width, height }) => {
    const w = await open();
    const { page } = w;
    await page.setViewportSize({ width, height });
    const plans = page.locator('[data-testid="widget"][data-shape="steps"]');
    /** Each plan card's steps, oldest card first: `{state, text}`, the state from the icon's label. */
    const read = () => plans.evaluateAll((cards) => cards.map((c) => [...c.querySelectorAll('li')].map((li) => ({ state: li.querySelector('svg[aria-label]')?.getAttribute('aria-label') ?? '', text: li.textContent.trim() }))));
    /** The cards once `ready` holds, or as they still are after `ms`. */
    const cardsWhen = async (ready, ms = 20_000) => {
      let cards = [];
      for (const end = Date.now() + ms; Date.now() < end; await page.waitForTimeout(300)) if (((cards = await read()), ready(cards))) break;
      return cards;
    };
    const has = (cards, card, words, state) => !!cards[card]?.some((s) => s.state === state && s.text.endsWith(`: ${words}`));
    const allDone = (steps) => !!steps?.length && steps.every((s) => s.state === WORDS.done);
    const ask = async (tid, text) => replyDone(await w.askIn(tid, text), 60_000);
    /** The first card with its step waiting in `words`: as the reply drew it, and after a reload. */
    const waitsInBoth = async (words, picture) => {
      const drawn = await cardsWhen((c) => has(c, 0, words, WORDS.waiting));
      await plans.last().scrollIntoViewIfNeeded().catch(() => undefined);
      await page.screenshot({ path: join(shots, `${picture}-${at}.png`) });
      await w.reload();
      const kept = await cardsWhen((c) => has(c, 0, words, WORDS.waiting));
      const failed = [drawn, kept].flat(2).filter((s) => s.state === WORDS.failed).length;
      return { ok: has(drawn, 0, words, WORDS.waiting) && has(kept, 0, words, WORDS.waiting) && failed === 0, drawn, kept };
    };

    const noted = await thread(id);
    await ask(noted, NOTE);
    const team = await waitsInBoth(WORDS.team, 'waiting-team');
    check(`40 at ${at} a step that waits for a team's approval is drawn waiting and names the team, before and after a reload`, team.ok, team);

    const yes = await decide(noted, { decision: 'approved' });
    await w.reload();
    const after = await cardsWhen((c) => has(c, 0, WORDS.approved, WORDS.done) && allDone(c[1]));
    check(`41 at ${at} once approved, that step says so and the next reply's plan goes on to its end`, yes === 200 && after.length === 2 && has(after, 0, WORDS.approved, WORDS.done) && allDone(after[1]), { yes, after });

    const held = await thread('ag_fraud');
    await ask(held, WIRE);
    const card = await page.getByTestId('approval-waiting-on').last().innerText({ timeout: 15_000 }).catch(() => '');
    const reviewer = await waitsInBoth(WORDS.reviewer, 'waiting-reviewer');
    check(`42 at ${at} a step whose card names another decider than the check asks says a reviewer`, /Fraud Operations/.test(card) && reviewer.ok, { card, ...reviewer });

    const no = await decide(held, { decision: 'rejected', reason: 'The payee is known' });
    await w.reload();
    const refused = await cardsWhen((c) => has(c, 1, WORDS.refused, WORDS.failed));
    await page.screenshot({ path: join(shots, `refused-${at}.png`) });
    check(`43 at ${at} once refused, both cards say not approved as failed, and the second says no step was done`, no === 200 && refused.length === 2 && has(refused, 0, WORDS.refused, WORDS.failed) && has(refused, 1, WORDS.refused, WORDS.failed) && refused[1].every((s) => s.state !== WORDS.done), { no, refused });

    const booking = await thread(id);
    await ask(booking, ASK);
    const asked = await waitsInBoth(WORDS.answer, 'waiting-answer');
    await ask(booking, 'Thursday');
    const went = await cardsWhen((c) => has(c, 0, WORDS.goesOn, WORDS.done) && allDone(c[1]), 45_000);
    await page.screenshot({ path: join(shots, `answered-${at}.png`) });
    check(`44 at ${at} a step that waits for the person's answer is drawn waiting, after a reload too, and goes on once they answer`, asked.ok && went.length === 2 && has(went, 0, WORDS.goesOn, WORDS.done) && allDone(went[1]), { ...asked, went });
    await w.close();
  };
  await Promise.all(SIZES.map(atWidth));
}
