// Where the keyboard is when a tool step's inputs come back after a failed read, and what its keys do then. The field
// and the workflow editor as they ship, mounted by react-dom and read through the console's own client; only `fetch`
// and the page's router answer from here, on the stand-in page of lib/test-page.ts.
import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';

import '../../../lib/test-loader.ts';
import { InputEl, page } from '../../../lib/test-page.ts';

const React = await import('react');
const { createRoot } = await import('react-dom/client');
const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query');
const { ToolInputsField } = await import('./tool-inputs-field');
const { FieldSourceContext } = await import('./field-picker');
const { DEFAULT_TEAM_ID } = await import('@/lib/api/team-context');
const { api } = await import('@/lib/api');
const { createHttpApi } = await import('@/lib/api/http');
// With no address set the console answers from its sample data; here it reads over HTTP, as it does beside a service.
Object.assign(api, createHttpApi('https://ops.example.com/v1'));

const ACTION = { id: 'get_customer', inputSchema: { type: 'object', required: ['customerId'], properties: { customerId: { type: 'string' }, reason: { type: 'string' } } } };

/**
 * Lets what is queued run: a menu taking the focus, a read reaching the screen (React Query tells its readers on a
 * timer), the canvas deciding about a key. A check that something did not happen waits this long first.
 */
const settle = async () => {
  for (let turn = 0; turn < 4; turn += 1) await React.act(() => new Promise<void>((done) => setTimeout(done, 5)));
};

/**
 * A tool step's Input on the page, its first read refused. `serve` lets the next read of the action through, `hold`
 * keeps that read waiting until the function it returns is called, and `served` counts the reads that listed the inputs.
 */
async function openStep(t: TestContext, saved: Record<string, unknown>, readOnly = false) {
  let up = false;
  let served = 0;
  let waits: Promise<void> | null = null;
  globalThis.fetch = async (url) => {
    const { pathname } = new URL(String(url));
    if (pathname === '/v1/teams') return Response.json({ success: true, data: { data: [{ id: DEFAULT_TEAM_ID, name: 'Harbor' }], pagination: { total: 1 } } });
    assert.equal(pathname, `/v1/tools/${ACTION.id}`);
    if (!up) return Response.json({ error: { message: 'unavailable' } }, { status: 503 });
    await waits;
    served += 1;
    return Response.json({ success: true, data: ACTION });
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const step = page.body.appendChild(page.createElement('div'));
  // A control of the page that is no part of the step, for the focus to leave to.
  const elsewhere = page.body.appendChild(page.createElement('button'));
  const root = createRoot(step as unknown as HTMLElement);
  const held = { value: saved };
  function Step() {
    const [value, setValue] = React.useState(saved);
    held.value = value;
    const field = React.createElement(ToolInputsField, { id: 'input', label: 'Input', action: ACTION.id, value, onChange: setValue });
    // The step sheet locks its settings for a viewer with a disabled fieldset.
    return React.createElement(FieldSourceContext.Provider, { value: { steps: [], loading: false, unsaved: false, names: {}, readOnly } }, React.createElement('fieldset', { disabled: readOnly }, field));
  }
  const shows = async (text: RegExp) => {
    for (let turn = 0; turn < 100 && !text.test(step.textContent); turn += 1) await React.act(() => new Promise<void>((done) => setTimeout(done, 2)));
    assert.match(step.textContent, text);
  };
  let open = true;
  const close = async () => {
    if (!open) return;
    open = false;
    await React.act(async () => root.unmount());
    client.clear();
    page.body.removeChild(step);
    page.body.removeChild(elsewhere);
  };
  // A cached read keeps the process alive, so a failed test closes its step too.
  t.after(close);
  await React.act(async () => root.render(React.createElement(QueryClientProvider, { client }, React.createElement(Step))));
  await shows(/could not be loaded/);
  return {
    step,
    elsewhere,
    held,
    shows,
    served: () => served,
    serve: () => void (up = true),
    hold: () => {
      let answer = () => undefined as void;
      waits = new Promise<void>((done) => (answer = done));
      return answer;
    },
    readAgain: () => React.act(() => client.refetchQueries()),
    close,
  };
}

/** Keys go to whatever has the focus, at its caret; the page itself takes none. */
const type = (keys: string) =>
  React.act(async () => {
    for (const key of keys) {
      const at = page.activeElement;
      if (!(at instanceof InputEl)) return;
      const caret = at.selectionStart;
      // The browser changes the text itself, past the setter React puts on each input to notice its own writes.
      Object.getOwnPropertyDescriptor(InputEl.prototype, 'value')!.set!.call(at, at.value.slice(0, caret) + key + at.value.slice(at.selectionEnd));
      at.setSelectionRange(caret + 1, caret + 1);
      at.fire('input');
    }
  });

const focus = () => {
  const at = page.activeElement;
  return at instanceof InputEl ? { on: at.nodeName, text: at.value, caret: at.selectionStart } : { on: at.nodeName };
};

/** A key that edits no text, pressed and let go wherever the focus is; on the page's body when nothing has it. */
const press = async (key: string) => {
  for (const half of ['keydown', 'keyup']) {
    await React.act(async () => void page.activeElement.fire(half, { key, code: key }));
    await settle();
  }
};

const STEP_TYPE = {
  id: 'ops.action.tool',
  version: 1,
  group: 'action',
  label: 'Use a tool',
  description: '',
  inputs: [{ name: 'in', connection: 'main', label: 'In' }],
  outputs: [{ name: 'out', connection: 'main', label: 'Out' }],
  outputsFrom: null,
  parameters: { type: 'object', properties: { tool: { type: 'string' }, input: { type: 'object' } } },
  ui: { order: ['tool', 'input'], fields: { tool: { label: 'Tool', widget: 'text' }, input: { label: 'Input', widget: 'mappings', schemaOf: 'tool' } } },
};

/**
 * The workflow editor on the page with two tool steps, "Look up" then "Write back", the first with a hand-named input
 * whose action cannot be read. `open` clicks a step, which opens its panel. Only `fetch` and the page's router are
 * stand-ins: the canvas, its keys and the panel are the editor's own.
 */
async function openEditor(t: TestContext) {
  const { DefinitionEditor } = await import('./definition-editor');
  const { AppRouterContext } = await import('next/dist/shared/lib/app-router-context.shared-runtime.js');
  const { PathnameContext, SearchParamsContext } = await import('next/dist/shared/lib/hooks-client-context.shared-runtime.js');
  globalThis.fetch = async (url) => {
    const { pathname } = new URL(String(url));
    if (pathname === '/v1/teams') return Response.json({ success: true, data: { data: [{ id: DEFAULT_TEAM_ID, name: 'Harbor' }], pagination: { total: 1 } } });
    if (pathname === `/v1/tools/${ACTION.id}`) return Response.json({ error: { message: 'unavailable' } }, { status: 503 });
    return Response.json({ success: true, data: {} });
  };
  const definition = {
    schemaVersion: 2,
    id: 'wf_refunds',
    name: 'Refunds',
    nodes: [
      { id: 'look_up', type: STEP_TYPE.id, typeVersion: 1, name: 'Look up', position: { x: 0, y: 0 }, parameters: { tool: ACTION.id, input: { cust: 'AB-1042' } } },
      { id: 'write_back', type: STEP_TYPE.id, typeVersion: 1, name: 'Write back', position: { x: 600, y: 0 } },
    ],
    connections: [],
  };
  const props = {
    definition,
    types: [STEP_TYPE],
    validation: { ok: true, workflowId: definition.id, digest: 'd1', checks: [] },
    startRun: async () => undefined,
    lifecycle: { name: definition.name, definition, version: 1, stage: 'draft', liveVersion: null, paused: false, review: null, startForm: null },
    requestPublish: async () => ({ status: 'approved' }),
    setPaused: async () => undefined,
    pausing: false,
  };
  const router = { push: () => undefined, replace: () => undefined, refresh: () => undefined, back: () => undefined, forward: () => undefined, prefetch: () => undefined };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const host = page.body.appendChild(page.createElement('div'));
  const root = createRoot(host as unknown as HTMLElement);
  let open = true;
  const close = async () => {
    if (!open) return;
    open = false;
    await React.act(async () => root.unmount());
    client.clear();
    page.body.removeChild(host);
  };
  t.after(close);
  const editor = React.createElement(DefinitionEditor, props as unknown as React.ComponentProps<typeof DefinitionEditor>);
  const routed = React.createElement(PathnameContext.Provider, { value: `/workflows/${definition.id}` }, React.createElement(SearchParamsContext.Provider, { value: new URLSearchParams() as never }, editor));
  await React.act(async () => root.render(React.createElement(QueryClientProvider, { client }, React.createElement(AppRouterContext.Provider, { value: router as never }, routed))));
  await settle();
  const one = (selector: string, what: string) => {
    const found = page.body.querySelector(selector);
    assert.ok(found, `the page shows ${what}`);
    return found;
  };
  return {
    panel: () => one('[data-testid="step-sheet"]', "the step's panel"),
    canvas: () => one('[data-testid="definition-canvas"]', 'the canvas'),
    inputs: () => one('[role="group"][aria-label="Input"]', "the step's inputs"),
    /** A control of the panel that is no text box and no part of the inputs. */
    button: () => one('[data-testid="definition-node-all-settings"]', "the panel's All settings button"),
    /** The name in the panel's title: the step it shows. */
    opened: () => one('[data-testid="detail-sheet-title"]', "the panel's title").textContent.trim(),
    /** The steps drawn on the canvas. */
    steps: () => page.body.querySelectorAll('.react-flow__node').map((n) => n.getAttribute('data-id')),
    open: async (id: string) => {
      await React.act(async () => one(`.react-flow__node[data-id="${id}"]`, `the step ${id}`).fire('click', { button: 0 }));
      await settle();
    },
    close,
  };
}

test('inputs that arrive while a person types in a hand-named row leave the row as it is, and are listed once the focus has left', async (t) => {
  for (const where of ['Name', 'value']) {
    const { step, elsewhere, held, shows, served, serve, readAgain, close } = await openStep(t, { cust: 'AB-1042' });
    const box = (where === 'Name' ? step.querySelector('input[aria-label="Name"]') : page.getElementById('input-0')) as InputEl;
    const typed = where === 'Name' ? { text: 'cust', caret: 4, keys: 'omerId', saves: { customerId: 'AB-1042' } } : { text: 'AB-1042', caret: 3, keys: '77', saves: { cust: 'AB-771042' } };
    await React.act(async () => {
      box.focus();
      box.setSelectionRange(typed.caret, typed.caret);
    });

    serve();
    await readAgain();
    await settle();
    assert.equal(served(), 1, `${where} box: the inputs arrived`);
    assert.doesNotMatch(step.textContent, /Reason/, `${where} box: the rows stay while the focus is in them`);
    assert.equal(page.activeElement, box, `${where} box: the focus stays in the box`);
    assert.deepEqual(focus(), { on: 'INPUT', text: typed.text, caret: typed.caret }, `${where} box: its text and caret stay`);
    await type(typed.keys);
    assert.deepEqual(held.value, typed.saves, `${where} box: the next letters land where they are typed`);
    assert.equal(page.activeElement, box, `${where} box: the focus is still in the box after them`);

    await React.act(async () => elsewhere.focus());
    await shows(/Reason/);
    assert.equal(served(), 1, `${where} box: the inputs are listed from the read that had arrived`);
    assert.deepEqual(held.value, typed.saves, `${where} box: listing the inputs changes nothing saved`);
    const [name, value] = Object.entries(typed.saves)[0];
    assert.equal((page.getElementById(`input-${name}`) as InputEl | null)?.value, value, `${where} box: the listed input ${name} holds what was typed`);
    await close();
  }
});

test('inputs that arrive while the "Use a field" menu of a hand-named row is open leave the menu open with the focus in it', async (t) => {
  const { step, elsewhere, held, shows, served, serve, readAgain, close } = await openStep(t, { cust: 'AB-1042' });
  const opener = step.querySelectorAll('button').find((n) => /Use a field/.test(n.textContent))!;
  await React.act(async () => {
    opener.focus();
    opener.fire('click', { button: 0 });
  });
  await settle();
  const search = page.activeElement as InputEl;
  assert.ok(search.closest('[data-testid="field-picker"]') && !step.contains(search), 'the menu is drawn outside the step and takes the focus');

  serve();
  await readAgain();
  await settle();
  assert.equal(served(), 1, 'the inputs arrived');
  assert.doesNotMatch(step.textContent, /Reason/, 'the rows stay while their menu has the focus');
  assert.equal(page.activeElement, search, 'the focus stays in the menu');
  await type('re');
  assert.deepEqual(focus(), { on: 'INPUT', text: 're', caret: 2 }, 'the next letters land in the menu');
  assert.deepEqual(held.value, { cust: 'AB-1042' }, 'and nowhere in the step');

  await React.act(async () => elsewhere.focus());
  await shows(/Reason/);
  await close();
});

test('Try again lists the inputs when they arrive and has the focus on the group meanwhile, for a builder and for a viewer', async (t) => {
  const onGroup: Record<string, { reading: boolean; listed: boolean }> = {};
  for (const locked of [false, true]) {
    const who = locked ? 'viewer' : 'builder';
    const { step, shows, serve, hold, close } = await openStep(t, { customerId: 'C-1042' }, locked);
    const again = step.querySelectorAll('button, [role="button"]').find((n) => /Try again/.test(n.textContent))!;
    const group = step.querySelector('[role="group"]')!;
    const answer = hold();
    serve();
    await React.act(async () => {
      again.focus();
      assert.equal(page.activeElement, again, `${who}: Try again takes the focus`);
      again.fire('click', { button: 0 });
    });
    await settle();
    assert.doesNotMatch(step.textContent, /Reason/, `${who}: the read has not answered yet`);
    const reading = page.activeElement === group;
    answer();
    await shows(/Reason/);
    onGroup[who] = { reading, listed: page.activeElement === group };
    await close();
  }
  assert.deepEqual(onGroup, { builder: { reading: true, listed: true }, viewer: { reading: true, listed: true } });
});

test('Backspace with a step open removes the step only when the focus is on its panel or on the canvas', async (t) => {
  const kept: Record<string, boolean> = {};
  for (const at of ['on the panel', 'on the canvas', 'in the inputs', 'on a button of the panel', 'lost to the page']) {
    const { panel, canvas, inputs, button, steps, open, close } = await openEditor(t);
    await open('look_up');
    assert.equal(page.activeElement, panel(), 'an opened step has the focus on its panel');
    await React.act(async () => {
      if (at === 'on the canvas') canvas().focus();
      if (at === 'in the inputs') inputs().focus();
      if (at === 'on a button of the panel') button().focus();
      if (at === 'lost to the page') page.activeElement.blur();
    });
    const holds = { 'on the panel': panel(), 'on the canvas': canvas(), 'in the inputs': inputs(), 'on a button of the panel': button(), 'lost to the page': page.body }[at];
    assert.equal(page.activeElement, holds, `the focus is ${at}`);
    assert.deepEqual(steps(), ['look_up', 'write_back']);
    await press('Backspace');
    kept[at] = steps().includes('look_up');
    await close();
  }
  assert.deepEqual(kept, { 'on the panel': false, 'on the canvas': false, 'in the inputs': true, 'on a button of the panel': true, 'lost to the page': true });
});

test('j or an arrow key pressed with the focus on a step\'s inputs leaves the panel on that step', async (t) => {
  const { panel, inputs, opened, open } = await openEditor(t);
  await open('look_up');
  await React.act(async () => inputs().focus());
  assert.equal(page.activeElement, inputs(), "the focus is on the step's inputs");
  await press('j');
  assert.equal(opened(), 'Look up', 'j pressed on the inputs');
  await press('ArrowDown');
  assert.equal(opened(), 'Look up', 'the down arrow pressed on the inputs');

  // The same key from the panel itself is the shortcut, so the checks above are not passing on a key that does nothing.
  await React.act(async () => panel().focus());
  await press('j');
  assert.equal(opened(), 'Write back', 'j pressed on the panel moves to the next step');
});

test('a key pressed in a list or menu of a panel, open or closed, is its own and never changes the record shown', async (t) => {
  const { DetailSheet } = await import('@/components/shared/detail-sheet');
  const { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } = await import('@/components/ui/select');
  const { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } = await import('@/components/ui/dropdown-menu');
  const h = React.createElement;
  const moved: string[] = [];
  let shown = true;
  const items = ['Fixed text', 'From a step'];
  // As the step panel draws them: the list (Value kind) and the menu (a text editor's toolbar) sit outside the panel.
  const list = h(Select, { defaultValue: items[0] }, h(SelectTrigger, { id: 'kind' }, h(SelectValue)), h(SelectContent, null, items.map((i) => h(SelectItem, { key: i, value: i }, i))));
  const menu = h(DropdownMenu, null, h(DropdownMenuTrigger, { id: 'more' }, 'More'), h(DropdownMenuContent, null, items.map((i) => h(DropdownMenuItem, { key: i }, i))));
  const navigation = { currentIndex: 1, totalCount: 3, onPrev: () => void moved.push('previous'), onNext: () => void moved.push('next') };
  const host = page.body.appendChild(page.createElement('div'));
  const root = createRoot(host as unknown as HTMLElement);
  t.after(async () => {
    await React.act(async () => root.unmount());
    page.body.removeChild(host);
  });
  const props = { open: true, onOpenChange: (open: boolean) => void (shown = open), title: 'Look up', navigation, modal: false, testId: 'panel' };
  const panel = h(DetailSheet, props as unknown as React.ComponentProps<typeof DetailSheet>, list, menu);
  await React.act(async () => root.render(panel));
  await settle();

  const keys = ['ArrowDown', 'ArrowUp', 'j', 'k'];
  const jumps: Record<string, string[]> = {};
  for (const [id, role] of [['kind', 'listbox'], ['more', 'menu']]) {
    const closed = page.getElementById(id)!;
    const drawn = () => page.body.querySelector(`[role="${role}"]`);
    for (const key of keys) {
      await React.act(async () => closed.focus());
      moved.length = 0;
      await press(key);
      jumps[`${key} on the closed ${role}`] = [...moved];
      if (drawn()) await press('Escape');
      assert.ok(!drawn(), `the ${role} is closed again`);

      await React.act(async () => closed.focus());
      await press('Enter');
      assert.ok(drawn()?.contains(page.activeElement), `Enter opens the ${role} and gives it the focus`);
      moved.length = 0;
      await press(key);
      jumps[`${key} in the open ${role}`] = [...moved];
      assert.ok(drawn(), `${key} leaves the ${role} open`);
      await press('Escape');
      assert.ok(!drawn(), `Escape closes the ${role}`);
      assert.ok(shown, `Escape in the ${role} leaves the panel open`);
    }
  }
  assert.deepEqual(Object.fromEntries(Object.entries(jumps).filter(([, to]) => to.length)), {}, 'keys that changed the record');

  // The same keys from the panel itself are the shortcut, and Escape there closes it.
  await React.act(async () => page.body.querySelector('[data-testid="panel"]')!.focus());
  moved.length = 0;
  for (const key of keys) await press(key);
  assert.deepEqual(moved, ['next', 'previous', 'next', 'previous']);
  await press('Escape');
  assert.ok(!shown, 'Escape on the panel closes it');
});
