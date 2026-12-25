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
const { FieldSourceContext } = await import('./field-picker');
const { teamKey } = await import('@/hooks/team-query');
const { teamStore } = await import('@/lib/api/team-context');

/** The text a person reads, tags dropped. */
const draw = (element: React.ReactElement): string => {
  drawn = [];
  return renderToStaticMarkup(element).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
};

test('an empty required input shows its own description beside the line asking to fill it in', () => {
  const description = 'The number printed on the wire receipt.';
  const inputSchema = { type: 'object', required: ['wireId'], properties: { wireId: { type: 'string', description } } };
  const client = new QueryClient();
  client.setQueryData(teamKey(['tools', 'one', 'place_wire_hold'], teamStore.getServer()), { id: 'place_wire_hold', inputSchema });
  const field = (value: Props) => draw(React.createElement(QueryClientProvider, { client }, React.createElement(ToolInputsField, { id: 'input', label: 'Input', action: 'place_wire_hold', value, onChange: () => undefined })));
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
