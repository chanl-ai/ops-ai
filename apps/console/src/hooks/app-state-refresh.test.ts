import assert from 'node:assert/strict';
import { test } from 'node:test';

import { QueryClient, QueryObserver } from '@tanstack/react-query';

import { refreshAppState } from './app-state-refresh.ts';

test('turning an app off and on is read again wherever its state or what it offers is on screen', async () => {
  const qc = new QueryClient({ defaultOptions: { queries: { gcTime: Infinity } } });
  let on = true;
  const team = { team: 'team_ops' };
  const keys = [
    ['app-resources', 'plugin:opsai.web'],
    ['tools', 'directory', {}],
    ['agent-grantable-tools'],
    ['agent', 'ag_1', 'tool-apps', 'apps', {}],
    ['tool-options', {}],
    ['link-tool-options', {}],
    ['skills', 'options'],
    ['references', 'agent', 'search', '', ''],
    ['templates', {}],
    ['engine', 'options', 'tools'],
    ['knowledge', 'source-kinds'],
  ].map((key) => [...key, team]);
  const shown = keys.map((queryKey) => new QueryObserver(qc, { queryKey, queryFn: () => on, staleTime: Infinity }));
  const stops = shown.map((o) => o.subscribe(() => {}));
  await qc.refetchQueries();
  for (const now of [false, true]) {
    on = now;
    await refreshAppState(qc);
    assert.deepEqual(shown.map((o) => o.getCurrentResult().data), keys.map(() => now), `what is shown after the app is turned ${now ? 'on' : 'off'}`);
  }
  stops.forEach((stop) => stop());
});
