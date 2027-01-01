// The card an agent's question is answered on, mounted by react-dom as the chat draws it.
import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';

import '../../lib/test-loader.ts';
import { El, page } from '../../lib/test-page.ts';

const React = await import('react');
const { createRoot } = await import('react-dom/client');
const { ChatWidgetView } = await import('./widgets');

const select = (key: string, label: string, options: string[], required = true) => ({ key, label, type: 'select' as const, options, required });
const CARD = {
  id: 'wg_1',
  kind: 'form' as const,
  title: 'A question from Dispatch',
  app: 'kernel',
  tool: 'ask_person',
  toolLabel: 'Asked you',
  asOf: '2026-01-01T00:00:00Z',
  description: 'Before I rebook the deliveries:',
  submitLabel: 'Send answer',
  state: 'open' as const,
  fields: [select('which', 'Which deliveries?', ['Today only', 'All this week']), select('what', 'What should I do?', ['Rebook', 'Only tell them']), select('note', 'Anything to add?', ['An apology'], false)],
};

const words = (node: El) => node.textContent.replace(/\s+/g, ' ').trim();

/** The clock the card reads: it moves only when a press says how long the person waited. */
let now = 1000;

/** The card on a page: `press` a button by its words `after` so many milliseconds,  */
async function mount(t: TestContext, widget: unknown, onAction?: (action: unknown) => Promise<unknown>, arriving?: boolean) {
  const box = page.createElement('div');
  page.body.appendChild(box);
  const root = createRoot(box as unknown as HTMLElement);
  const act = (run: () => void) => React.act(async () => run());
  t.mock.method(performance, 'now', () => now);
  await act(() => root.render(React.createElement(ChatWidgetView, { widget: widget as never, onAction, arriving })));
  t.after(async () => {
    await act(() => root.unmount());
    box.remove();
  });
  const button = (name: string) => box.querySelectorAll('button').find((b) => words(b) === name);
  return {
    box,
    button,
    /** The reply that asks has ended. */
    ended: (answer: (action: unknown) => Promise<unknown>) => act(() => root.render(React.createElement(ChatWidgetView, { widget: widget as never, onAction: answer }))),
    text: () => words(box),
    /** `ago`: how long before the page handled it the press was made, as on a page too busy to answer at once. */
    press: (name: string, times = 1, after = 400, ago = 0) => act(() => {
      const found = button(name);
      assert.ok(found, `no "${name}" button in: ${words(box)}`);
      now += after;
      for (let n = 0; n < times; n += 1) found.fire('click', { timeStamp: now - ago });
    }),
  };
}

test('one question at a time, Back keeps what was picked, and all the answers go together, once, after the last', async (t) => {
  const sent: unknown[] = [];
  let answer = (_refused?: Error) => undefined as void;
  const card = await mount(t, CARD, (action) => {
    sent.push(action);
    return new Promise<void>((done, refuse) => void (answer = (refused) => (refused ? refuse(refused) : done())));
  });
  assert.match(card.text(), /Which deliveries\? 1 of 3/);
  assert.doesNotMatch(card.text(), /What should I do/);
  await card.press('Today only');
  assert.match(card.text(), /What should I do\? 2 of 3/);
  assert.equal(words(page.activeElement), 'Rebook', 'focus is on the first choice of the next question');
  // The next rows are drawn where the pressed one was: a press just after the question changes is not for them, nor is
  // a held Enter, nor a press made before the question was on the page.
  await card.press('Rebook', 1, 0);
  assert.equal(card.button('Rebook')!.fire('keydown', { key: 'Enter', repeat: true }).defaultPrevented, true);
  await card.press('Rebook', 1, 1000, 990);
  assert.match(card.text(), /What should I do\? 2 of 3/);
  await card.press('Back');
  assert.equal(card.button('Today only')?.getAttribute('aria-pressed'), 'true');
  await card.press('All this week');
  await card.press('Only tell them');
  assert.match(card.text(), /3 of 3/);
  assert.deepEqual(sent, [], 'nothing is sent before the last press');

  await card.press('Not sure', 2);
  const all = { type: 'submit', values: { which: 'All this week', what: 'Only tell them', note: '' } };
  assert.deepEqual(sent, [all]);
  // Refused: the card stays, shows the question the service named and what it said, with the answers kept.
  await React.act(async () => answer(new Error('What should I do? takes one of its choices')));
  assert.match(card.text(), /2 of 3.*takes one of its choices/);
  assert.equal(card.button('Only tell them')?.getAttribute('aria-pressed'), 'true');
});

const ask = (fields: unknown[]) => ({ ...CARD, fields });

test('a card with one question of choices sends on the press, once, also on a double press', async (t) => {
  const sent: unknown[] = [];
  const card = await mount(t, ask([select('secured', 'What secures the loan?', ['The ovens', 'Nothing'])]), (action) => {
    sent.push(action);
    return new Promise<void>(() => undefined);
  });
  assert.ok(!card.button('Send answer'));
  await card.press('The ovens', 2);
  assert.deepEqual(sent, [{ type: 'submit', values: { secured: 'The ovens' } }]);
});

test('a press the moment the reply ends is not for the question that has just come on', async (t) => {
  const sent: unknown[] = [];
  const card = await mount(t, ask([select('secured', 'What secures the loan?', ['The ovens', 'Nothing'])]), undefined, true);
  now += 5000;
  await card.ended(async (action) => void sent.push(action));
  await card.press('The ovens', 1, 0);
  assert.deepEqual(sent, []);
  await card.press('The ovens', 1, 300);
  assert.equal(sent.length, 1);
});
