// A page for tests that mount the console's components with react-dom. The console has no browser DOM package, so this
// is the part of one that react-dom, the menus, the canvas and focus need, by the HTML rules for focus: a control that
// leaves the page or is disabled does not hold it, and a disabled control does not take it. It measures nothing: every
// size is 0. Importing it sets the browser globals, so import it before the sources, which are loaded with `await import`.
import assert from 'node:assert/strict';

type Listener = ((event: PageEvent) => void) | { handleEvent: (event: PageEvent) => void };
type PageEvent = Record<string, unknown> & { type: string; target: El; stopped: boolean };

export class El {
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

export class InputEl extends El {
  text = '';
  selectionStart = 0;
  selectionEnd = 0;
  private first = '';
  get defaultValue() { return this.first; }
  set defaultValue(value: string) { this.first = value; }
  // A textarea's text is what it was first given, which is how react-dom knows to show it on a new one.
  get textContent() { return this.nodeName === 'TEXTAREA' ? this.first : super.textContent; }
  set textContent(text: string) {
    if (this.nodeName === 'TEXTAREA') this.first = text;
    else super.textContent = text;
  }
  private ticked = false;
  // On the prototype, as a browser's is: a switch or a checkbox in a form sets its hidden input through it.
  get checked() { return this.ticked; }
  set checked(ticked: boolean) { this.ticked = ticked; }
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
  createElement(tag: string) { return tag === 'input' || tag === 'textarea' ? new InputEl(1, tag.toUpperCase()) : new El(1, tag.toUpperCase()); }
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
export const page: Page = new Page(9, '#document');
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
  HTMLTextAreaElement: InputEl,
  HTMLSelectElement: class { get value() { return ''; } },
  HTMLFormElement: class {},
  HTMLIFrameElement: class {},
  DocumentFragment: El,
  IS_REACT_ACT_ENVIRONMENT: true,
});
