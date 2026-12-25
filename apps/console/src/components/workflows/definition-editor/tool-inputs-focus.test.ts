// Where the keyboard is when a tool step's inputs come back after a failed read. The component as it ships, mounted by
// react-dom and read through the console's own client; only `fetch` answers from here. The console has no browser DOM
// package, so the page below is the part of one that react-dom and focus need, by the HTML rules for focus: a control
// that leaves the page or is disabled does not hold it, and a disabled control does not take it.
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
    const event: PageEvent = { type, target: this, stopped: false, bubbles: true, cancelable: true, defaultPrevented: false, timeStamp: Date.now(), preventDefault: () => undefined, stopPropagation: () => void (event.stopped = true), ...more };
    const path: El[] = [];
    for (let n: El | null = this; n; n = n.parentNode) path.push(n);
    for (const capture of [true, false])
      for (const node of capture ? [...path].reverse() : path)
        for (const l of node.listeners.filter((x) => x.type === type && x.capture === capture))
          if (!event.stopped) (typeof l.run === 'function' ? l.run : l.run.handleEvent)(Object.assign(event, { currentTarget: node }));
  }
  /** A list of plain selectors: a tag, `#id`, `.class`, `[name]` or `[name="value"]` in any mix, with no spaces between. */
  matches(selectors: string): boolean {
    return selectors.split(',').some((selector) => {
      const parts = selector.trim().match(/^[a-z*][\w-]*|#[\w-]+|\.[\w-]+|\[[\w-]+(?:="[^"]*")?\]/gi) ?? [];
      assert.equal(parts.join(''), selector.trim(), `the test page cannot read the selector ${selector}`);
      return parts.every((part) => {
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
  addEventListener: () => undefined,
  removeEventListener: () => undefined,
  getComputedStyle: () => ({ getPropertyValue: () => '' }),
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

/** A tool step's Input on the page, its first read refused; `serve` lets the next read of the action through. */
async function openStep(t: TestContext, saved: Record<string, unknown>, readOnly = false) {
  let up = false;
  globalThis.fetch = async (url) => {
    const { pathname } = new URL(String(url));
    if (pathname === '/v1/teams') return Response.json({ success: true, data: { data: [{ id: DEFAULT_TEAM_ID, name: 'Harbor' }], pagination: { total: 1 } } });
    assert.equal(pathname, `/v1/tools/${ACTION.id}`);
    return up ? Response.json({ success: true, data: ACTION }) : Response.json({ error: { message: 'unavailable' } }, { status: 503 });
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const step = page.body.appendChild(page.createElement('div'));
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
    for (let turn = 0; turn < 50 && !text.test(step.textContent); turn += 1) await React.act(() => new Promise<void>((done) => setImmediate(done)));
    assert.match(step.textContent, text);
  };
  let open = true;
  const close = async () => {
    if (!open) return;
    open = false;
    await React.act(async () => root.unmount());
    client.clear();
    page.body.removeChild(step);
  };
  // A cached read keeps the process alive, so a failed test closes its step too.
  t.after(close);
  await React.act(async () => root.render(React.createElement(QueryClientProvider, { client }, React.createElement(Step))));
  await shows(/could not be loaded/);
  return {
    step,
    held,
    shows,
    serve: () => void (up = true),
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

test('the inputs coming back while a person types leave the focus, caret and text in the field, and the next keys land in it', async (t) => {
  // One name the action has, and one named by hand that it does not.
  for (const name of ['customerId', 'legacy_note']) {
    const { step, held, shows, serve, readAgain, close } = await openStep(t, { legacy_note: 'AB-1042', customerId: 'AB-1042' });
    const box = step.querySelectorAll('input').filter((n) => (n as InputEl).value === 'AB-1042')[name === 'legacy_note' ? 0 : 1] as InputEl;
    await React.act(async () => {
      box.focus();
      box.setSelectionRange(3, 3);
    });
    await type('77');
    assert.deepEqual(focus(), { on: 'INPUT', text: 'AB-771042', caret: 5 }, `${name}: typing while the read fails`);

    serve();
    await readAgain();
    await shows(/Reason/);
    assert.deepEqual(focus(), { on: 'INPUT', text: 'AB-771042', caret: 5 }, `${name}: the inputs came back`);
    await type('88');
    assert.deepEqual(held.value, { legacy_note: 'AB-1042', customerId: 'AB-1042', [name]: 'AB-77881042' }, `${name}: the next keys land in it`);
    await close();
  }
});

test('after a Try again that works, the focus is inside the step, for a builder and for a viewer', async (t) => {
  const landed: Record<string, boolean> = {};
  for (const who of ['builder', 'viewer']) {
    const { step, shows, serve, close } = await openStep(t, { customerId: 'C-1042' }, who === 'viewer');
    const again = step.querySelectorAll('button, [role="button"]').find((n) => /Try again/.test(n.textContent))!;
    serve();
    await React.act(async () => {
      again.focus();
      assert.equal(page.activeElement, again, `${who}: Try again takes the focus`);
      again.fire('click', { button: 0 });
    });
    await shows(/Reason/);
    landed[who] = step.contains(page.activeElement);
    await close();
  }
  assert.deepEqual(landed, { builder: true, viewer: true });
});
