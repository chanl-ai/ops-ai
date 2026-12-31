// An app's own form, mounted by react-dom: its fields are shared with the agent's question card.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import '../../../lib/test-loader.ts';
import { El, InputEl, page } from '../../../lib/test-page.ts';

const React = await import('react');
const { createRoot } = await import('react-dom/client');
const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query');
const { FormKind } = await import('./app-cards');

test('an app form still sends a switch as true or false and a number as a number', async (t) => {
  const node = {
    type: 'form' as const,
    fields: [
      { name: 'urgent', label: 'Urgent', type: 'boolean' as const },
      { name: 'count', label: 'Count', type: 'number' as const, value: 3 },
    ],
    submit: { label: 'Create' },
  };
  const sent: unknown[] = [];
  const box = page.createElement('div');
  page.body.appendChild(box);
  const root = createRoot(box as unknown as HTMLElement);
  const act = (run: () => void) => React.act(async () => run());
  const form = React.createElement(FormKind, { node: node as never, onSubmit: async (values) => void sent.push(values) });
  await act(() => root.render(React.createElement(QueryClientProvider, { client: new QueryClient({ defaultOptions: { queries: { gcTime: Infinity, retry: false, enabled: false } } }) }, form)));
  t.after(async () => {
    await act(() => root.unmount());
    box.remove();
  });
  await act(() => void (box.querySelector('[role="switch"]') as El).fire('click'));
  const count = box.querySelector('[data-testid="card-form-count"]') as InputEl;
  await act(() => {
    count.text = '7';
    count.fire('input');
  });
  await act(() => void (box.querySelector('form') as El).fire('submit'));
  assert.deepEqual(sent, [{ urgent: true, count: 7 }]);
});
