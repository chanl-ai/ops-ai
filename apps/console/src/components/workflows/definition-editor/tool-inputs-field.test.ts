// What a person reads and types in a tool step's Input, from the components as they ship: drawn to HTML by react-dom,
// with the action's row already in the query cache. No module is replaced and nothing is fetched.
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import * as React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';

type Props = Record<string, unknown>;
/** Every element the last `draw` made, so a test can fire the change event of a control a person would use. */
let drawn: { type: unknown; props: Props }[] = [];
Object.assign(globalThis, {
  drawElement: (type: React.ElementType, props: Props | null, ...children: React.ReactNode[]) => {
    drawn.push({ type, props: props ?? {} });
    return React.createElement(type, props, ...children);
  },
  drawFragment: React.Fragment,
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
    const compilerOptions = { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React, jsxFactory: 'globalThis.drawElement', jsxFragmentFactory: 'globalThis.drawFragment' };
    return { format: 'module', source: ts.transpileModule(readFileSync(fileURLToPath(url), 'utf8'), { compilerOptions, fileName: url }).outputText, shortCircuit: true };
  },
});

const { MappingInput } = await import('./node-form');
const { ToolInputsField } = await import('./tool-inputs-field');
const { missingRequired } = await import('../run-input-form');
const { FieldSourceContext } = await import('./field-picker');
const { teamKey } = await import('@/hooks/team-query');
const { teamStore } = await import('@/lib/api/team-context');

/** The text a person reads, tags dropped. */
const draw = (element: React.ReactElement): string => {
  drawn = [];
  return renderToStaticMarkup(element).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
};

/** The console's cached read of one action, by the key its query hook uses. */
const rowKey = (action: string) => teamKey(['tools', 'one', action], teamStore.getServer());
const drawInput = (client: QueryClient, action: string, value: Props) =>
  draw(React.createElement(QueryClientProvider, { client }, React.createElement(ToolInputsField, { id: 'input', label: 'Input', action, value, onChange: () => undefined })));

test('an empty required input shows its own description beside the line asking to fill it in', () => {
  const description = 'The number printed on the wire receipt.';
  const inputSchema = { type: 'object', required: ['wireId'], properties: { wireId: { type: 'string', description } } };
  const client = new QueryClient();
  client.setQueryData(rowKey('place_wire_hold'), { id: 'place_wire_hold', inputSchema });
  const field = (value: Props) => drawInput(client, 'place_wire_hold', value);
  const times = (text: string) => text.split(description).length - 1;
  const empty = field({});
  assert.match(empty, /Fill in wire id\./);
  assert.equal(times(empty), 1, `the description shows once beside the problem: ${empty}`);
  assert.equal(times(field({ wireId: 'W-88213' })), 1, 'the description shows once when nothing is wrong');
});

test('a number box holding only a space is empty, and 1.5, -2 and 0 save as typed', () => {
  const saves = (props: { value?: unknown; kind?: 'number' }, fire: (made: typeof drawn) => void): unknown => {
    const saved: unknown[] = [];
    draw(React.createElement(MappingInput, { id: 'hours', value: undefined, ...props, onChange: (v: unknown) => saved.push(v) }));
    fire(drawn);
    assert.equal(saved.length, 1, 'the control saved once');
    return saved[0];
  };
  const typed = (value: string) =>
    saves({ kind: 'number' }, (made) => (made.find((e) => e.type === 'input')?.props.onChange as (e: unknown) => void)({ target: { value } }));
  // A text value turned into a number by the kind list beside it.
  const turned = (value: string) => saves({ value }, (made) => (made.find((e) => e.props.value === 'text' && e.props.onValueChange)?.props.onValueChange as (kind: string) => void)('number'));
  assert.deepEqual(
    { typed: [' ', '1.5', '-2', '0'].map(typed), turned: [' ', '1.5', '-2', '0'].map(turned) },
    { typed: [undefined, 1.5, -2, 0], turned: [undefined, 1.5, -2, 0] },
  );
});

test('a saved list or object names the step and field it reads, never the stored path', () => {
  const source = { steps: [], loading: false, unsaved: false, names: { draft: 'Draft reply' } };
  const value = { to: 'Harbor Pine', lines: ['$.nodes.draft.out.body', 'Thanks'] };
  const text = draw(React.createElement(FieldSourceContext.Provider, { value: source }, React.createElement(MappingInput, { id: 'message', value, onChange: () => undefined })));
  assert.match(text, /Draft reply → body/);
  assert.doesNotMatch(text, /\$\./);
  assert.match(text, /Harbor Pine.*Thanks/, 'the fixed values still show');
});

test('after a failed read the hand-named rows stay while the console asks again, and the inputs replace them once a read works', async () => {
  const client = new QueryClient();
  const queryKey = rowKey('get_customer');
  const value = { customerId: 'C-1042', legacy_note: 'Keep me' };
  const screen = () => {
    drawInput(client, 'get_customer', value);
    const boxes = drawn.filter((e) => e.type === 'input').map((e) => e.props.value);
    return { loading: drawn.some((e) => e.props['data-testid'] === 'input-loading'), boxes };
  };
  const asking = () => void client.fetchQuery({ queryKey, queryFn: () => new Promise<never>(() => undefined) });
  const rows = { loading: false, boxes: ['customerId', 'C-1042', 'legacy_note', 'Keep me'] };

  await assert.rejects(client.fetchQuery({ queryKey, queryFn: () => Promise.reject(Object.assign(new Error('unavailable'), { status: 503 })) }));
  assert.deepEqual(screen(), rows, 'the read failed');
  asking();
  assert.deepEqual(screen(), rows, 'the console asks again');
  client.setQueryData(queryKey, { id: 'get_customer', inputSchema: { type: 'object', required: ['customerId'], properties: { customerId: { type: 'string' } } } });
  assert.deepEqual(screen(), { loading: false, boxes: ['C-1042', 'Keep me'] }, 'a read worked');

  const first = new QueryClient();
  void first.fetchQuery({ queryKey, queryFn: () => new Promise<never>(() => undefined) });
  drawInput(first, 'get_customer', value);
  assert.ok(drawn.some((e) => e.props['data-testid'] === 'input-loading'), 'the first read still shows loading bars');
});

test('a required list saved empty is not asked for in a step, and still is in a hosted form', () => {
  const inputSchema = { type: 'object', required: ['tags', 'wireId'], properties: { tags: { type: 'array' }, wireId: { type: 'string' } } };
  const client = new QueryClient();
  client.setQueryData(rowKey('tag_wire'), { id: 'tag_wire', inputSchema });
  // The gateway takes [] for a required list and refuses only a missing, null or blank value.
  const text = drawInput(client, 'tag_wire', { tags: [] });
  assert.match(text, /Fill in wire id\./i, 'an input with no value is still asked for');
  assert.doesNotMatch(text, /Fill in tags\./i);
  assert.deepEqual(Object.keys(missingRequired(inputSchema, { tags: [], wireId: 'W-88213' })), ['tags']);
});
