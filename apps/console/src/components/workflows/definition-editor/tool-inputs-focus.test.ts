// Where the keyboard is when a tool step's inputs come back after a failed read, and what its keys do then. The field
// and the workflow editor as they ship, mounted by react-dom and read through the console's own client; only `fetch`
// and the page's router answer from here. The console has no browser DOM package, so the page below is the part of one
// that react-dom, the menus, the canvas and focus need, by the HTML rules for focus: a control that leaves the page or
// is disabled does not hold it, and a disabled control does not take it. It measures nothing: every size is 0.
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { test, type TestContext } from 'node:test';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

type Listener = ((event: PageEvent) => void) | { handleEvent: (event: PageEvent) => void };
type PageEvent = Record<string, unknown> & { type: string; target: El; stopped: boolean };

class El {
  childNodes: El[] = [];
  parentNode: El | null = null;
  attributes = new Map<string, string>();
  listeners: { type: string; run: Listener; capture: boolean }[] = [];
  style = { setProperty: () => undefined, removeProperty: () => undefined };
  nodeType: number;
  nodeName: string;
  data: string;
  namespaceURI = 'http://www.w3.org/1999/xhtml';
  // React puts both back on the ancestors of a control it gives the focus back to.
  scrollTop = 0;
  scrollLeft = 0;
  constructor(nodeType = 11, nodeName = '#document-fragment', data = '') {
    this.nodeType = nodeType;
    this.nodeName = nodeName;
    this.data = data;
  }
  get ownerDocument() { return page; }
  get tagName() { return this.nodeName; }
  get parentElement(): El | null { return this.parentNode?.nodeType === 1 ? this.parentNode : null; }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get firstChild(): El | null { return this.childNodes[0] ?? null; }
  get lastChild(): El | null { return this.childNodes.at(-1) ?? null; }
  get nextSibling(): El | null { return this.parentNode?.childNodes[this.parentNode.childNodes.indexOf(this) + 1] ?? null; }
  /** A native select's choices: the list control draws a hidden one. */
  get options() { return this.querySelectorAll('option'); }
  get isConnected() { return page.contains(this); }
  get nodeValue() { return this.data; }
  set nodeValue(text: string) { this.data = text; }
  get textContent(): string { return this.nodeType === 3 ? this.data : this.childNodes.map((n) => n.textContent).join(' '); }
  set textContent(text: string) {
    for (const n of [...this.childNodes]) this.removeChild(n);
    if (text) this.appendChild(new El(3, '#text', text));
  }
  get id() { return this.getAttribute('id') ?? ''; }
  get disabled(): boolean { return this.hasAttribute('disabled'); }
  contains(node: El | null): boolean {
    for (let n = node; n; n = n.parentNode) if (n === this) return true;
    return false;
  }
  insertBefore(node: El, before: El | null) {
    node.parentNode?.removeChild(node);
    this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, node);
    node.parentNode = this;
    return node;
  }
  appendChild(node: El) { return this.insertBefore(node, null); }
  removeChild(node: El) {
    this.childNodes.splice(this.childNodes.indexOf(node), 1);
    node.parentNode = null;
    return node;
  }
  getAttribute(name: string) { return this.attributes.get(name.toLowerCase()) ?? null; }
  hasAttribute(name: string) { return this.attributes.has(name.toLowerCase()); }
  setAttribute(name: string, value: unknown) { this.attributes.set(name.toLowerCase(), String(value)); }
  removeAttribute(name: string) { this.attributes.delete(name.toLowerCase()); }
  addEventListener(type: string, run: Listener, options?: boolean | { capture?: boolean }) {
    this.listeners.push({ type, run, capture: typeof options === 'object' ? !!options.capture : !!options });
  }
  removeEventListener(type: string, run: Listener) { this.listeners = this.listeners.filter((l) => l.type !== type || l.run !== run); }
  fire(type: string, more: Record<string, unknown> = {}) {
    const event: PageEvent = { type, target: this, stopped: false, bubbles: true, cancelable: true, defaultPrevented: false, timeStamp: Date.now(), preventDefault: () => void (event.defaultPrevented = true), stopPropagation: () => void (event.stopped = true), ...more };
    const path: El[] = [];
    for (let n: El | null = this; n; n = event.bubbles ? n.parentNode : null) path.push(n);
    for (const capture of [true, false])
      for (const node of capture ? [...path].reverse() : path)
        for (const l of node.listeners.filter((x) => x.type === type && x.capture === capture))
          if (!event.stopped) (typeof l.run === 'function' ? l.run : l.run.handleEvent)(Object.assign(event, { currentTarget: node }));
    return event;
  }
  /** An event a package made itself (the menu's "opened, where does the focus go"). */
  dispatchEvent(made: Event) {
    const event = this.fire(made.type, { bubbles: made.bubbles, detail: (made as CustomEvent).detail });
    if (event.defaultPrevented) made.preventDefault();
    return !event.defaultPrevented;
  }
  remove() { this.parentNode?.removeChild(this); }
  insertAdjacentElement(where: string, node: El) { return where === 'afterbegin' ? this.insertBefore(node, this.firstChild) : this.appendChild(node); }
  getBoundingClientRect() { return { x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
  getClientRects() { return []; }
  get offsetWidth() { return 0; }
  get offsetHeight() { return 0; }
  get clientWidth() { return 0; }
  get clientHeight() { return 0; }
  get offsetParent(): El | null { return null; }
  get hidden() { return this.hasAttribute('hidden'); }
  set hidden(hidden: boolean) { if (hidden) this.setAttribute('hidden', ''); else this.removeAttribute('hidden'); }
  get isContentEditable() { return this.getAttribute('contenteditable') === 'true'; }
  get tabIndex() { return this.hasAttribute('tabindex') ? Number(this.getAttribute('tabindex')) : this.matches('input, button, select, textarea') ? 0 : -1; }
  set tabIndex(index: number) { this.setAttribute('tabindex', index); }
  getRootNode() { return page; }
  /** A list of plain selectors: a tag, `#id`, `.class`, `[name]`, `[name="value"]` or `:not(…)` in any mix, and `parent > child`. */
  matches(selectors: string): boolean {
    return selectors.split(',').some((selector) => {
      const steps = selector.trim().split(/\s*>\s*/);
      if (steps.length > 1) return this.matches(steps.at(-1)!) && !!this.parentElement?.matches(steps.slice(0, -1).join(' > '));
      const parts = selector.trim().match(/^[a-z*][\w-]*|#[\w-]+|\.[\w-]+|\[[\w-]+(?:="[^"]*")?\]|:not\([^)]*\)/gi) ?? [];
      assert.equal(parts.join(''), selector.trim(), `the test page cannot read the selector ${selector}`);
      return parts.every((part) => {
        if (part[0] === ':') return !this.matches(part.slice(5, -1));
        if (part[0] === '#') return this.id === part.slice(1);
        if (part[0] === '.') return (this.getAttribute('class') ?? '').split(' ').includes(part.slice(1));
        if (part[0] !== '[') return part === '*' || this.nodeName.toLowerCase() === part.toLowerCase();
        const [name, value] = part.slice(1, -1).split(/=(.*)/s);
        return value === undefined ? this.hasAttribute(name) : this.getAttribute(name) === value.slice(1, -1);
      });
    });
  }
  closest(selectors: string): El | null { return this.nodeType !== 1 ? null : this.matches(selectors) ? this : (this.parentNode?.closest(selectors) ?? null); }
  querySelectorAll(selectors: string): El[] { return this.children.flatMap((n) => [...(n.matches(selectors) ? [n] : []), ...n.querySelectorAll(selectors)]); }
  querySelector(selectors: string): El | null { return this.querySelectorAll(selectors)[0] ?? null; }
  get canHoldFocus(): boolean {
    const control = this.matches('input, button, select, textarea');
    if (control && (this.disabled || this.closest('fieldset[disabled]'))) return false;
    return this.isConnected && (control || this.hasAttribute('tabindex'));
  }
  focus() {
    const from = page.activeElement;
    if (from === this || !this.canHoldFocus) return;
    page.focused = this;
    if (from !== page.body) from.fire('focusout', { relatedTarget: this });
    this.fire('focusin', { relatedTarget: from });
  }
  blur() {
    if (page.activeElement !== this) return;
    page.focused = null;
    this.fire('focusout', { relatedTarget: null });
  }
  scrollIntoView() {}
  scrollTo() {}
}

class InputEl extends El {
  text = '';
  selectionStart = 0;
  selectionEnd = 0;
  defaultValue = '';
  checked = false;
  get type() { return this.getAttribute('type') ?? 'text'; }
  set type(type: string) { this.setAttribute('type', type); }
  get value() { return this.text; }
  set value(value: string) {
    if (value === this.text) return;
    this.text = value;
    this.setSelectionRange(value.length, value.length);
  }
  setSelectionRange(start: number, end: number) { [this.selectionStart, this.selectionEnd] = [start, end]; }
  select() { this.setSelectionRange(0, this.text.length); }
}

class Page extends El {
  focused: El | null = null;
  oninput = null;
  visibilityState = 'visible';
  documentElement = new El(1, 'HTML');
  head = new El(1, 'HEAD');
  body = new El(1, 'BODY');
  get ownerDocument() { return null as unknown as Page; }
  get defaultView() { return globalThis; }
  get activeElement(): El { return this.focused?.canHoldFocus ? this.focused : this.body; }
  createElement(tag: string) { return tag === 'input' ? new InputEl(1, 'INPUT') : new El(1, tag.toUpperCase()); }
  createElementNS(namespace: string, tag: string) { return Object.assign(new El(1, tag), { namespaceURI: namespace }); }
  createTextNode(text: string) { return new El(3, '#text', text); }
  getElementById(id: string) { return this.querySelectorAll('[id]').find((n) => n.id === id) ?? null; }
  /** The elements under `root` a filter accepts, in page order: how a menu finds its first control. */
  createTreeWalker(root: El, _show: number, filter: { acceptNode: (n: El) => number }) {
    const left = root.querySelectorAll('*').filter((n) => filter.acceptNode(n) === 1);
    const walker: { currentNode: El; nextNode: () => El | null } = { currentNode: root, nextNode: () => (left.length ? (walker.currentNode = left.shift()!) : null) };
    return walker;
  }
}
const page: Page = new Page(9, '#document');
page.appendChild(page.documentElement);
page.documentElement.appendChild(page.head);
page.documentElement.appendChild(page.body);

// Set before any import: react-dom, React Query and the console each ask once whether they run in a browser.
Object.assign(globalThis, {
  window: globalThis,
  document: page,
  location: { pathname: '/', search: '', href: 'https://ops.example.com/' },
  // A key or a focus change reaches the window last, after the page.
  addEventListener: (...on: Parameters<El['addEventListener']>) => page.addEventListener(...on),
  removeEventListener: (...off: Parameters<El['removeEventListener']>) => page.removeEventListener(...off),
  getComputedStyle: () => new Proxy({}, { get: (_, name) => (name === 'getPropertyValue' ? () => '' : '') }),
  ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
  MutationObserver: class { observe() {} disconnect() {} takeRecords() { return []; } },
  NodeFilter: { SHOW_ELEMENT: 1, FILTER_ACCEPT: 1, FILTER_SKIP: 3 },
  requestAnimationFrame: (run: () => void) => setTimeout(run, 0),
  cancelAnimationFrame: (id: ReturnType<typeof setTimeout>) => clearTimeout(id),
  Node: El,
  Element: El,
  HTMLElement: El,
  HTMLInputElement: InputEl,
  HTMLSelectElement: class { get value() { return ''; } },
  HTMLFormElement: class {},
  HTMLIFrameElement: class {},
  DocumentFragment: El,
  IS_REACT_ACT_ENVIRONMENT: true,
});

// Node runs neither `@/…` imports nor TSX: both are resolved and compiled as the console's bundler does.
const src = new URL('../../../', import.meta.url);
registerHooks({
  resolve(specifier, context, next) {
    const base = specifier.startsWith('@/') ? new URL(specifier.slice(2), src) : specifier.startsWith('.') && context.parentURL ? new URL(specifier, context.parentURL) : null;
    if (/^next\/[a-z]+$/.test(specifier)) return next(`${specifier}.js`, context);
    if (!base || !base.href.startsWith(src.href)) return next(specifier, context);
    const found = ['', '.ts', '.tsx', '/index.ts', '/index.tsx'].map((end) => new URL(`${base.href}${end}`)).find((url) => /\.tsx?$/.test(url.pathname) && existsSync(fileURLToPath(url)));
    return found ? next(found.href, context) : next(specifier, context);
  },
  load(url, context, next) {
    if (url.endsWith('.css')) return { format: 'module', source: '', shortCircuit: true };
    if (url.startsWith(src.href) && url.endsWith('.json')) return { format: 'json', source: readFileSync(fileURLToPath(url), 'utf8'), shortCircuit: true };
    if (!url.startsWith(src.href) || !/\.tsx?$/.test(url)) return next(url, context);
    const compilerOptions = { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX };
    return { format: 'module', source: ts.transpileModule(readFileSync(fileURLToPath(url), 'utf8'), { compilerOptions, fileName: url }).outputText, shortCircuit: true };
  },
});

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
