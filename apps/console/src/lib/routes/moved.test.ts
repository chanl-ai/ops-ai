import assert from 'node:assert/strict';
import { test } from 'node:test';

import { movedTo } from './moved.ts';

test('an old sources address reaches the sources list in Knowledge, and an old source page that source', () => {
  assert.equal(movedTo('/integrations/sources'), '/data/knowledge');
  assert.equal(movedTo('/integrations/sources/src_1'), '/data/sources/src_1');
  assert.equal(movedTo('/integrations/sources/src_1/items'), '/data/sources/src_1/items');
});

test('every old My apps address reaches /work/connections in one hop, keeping an app id', () => {
  assert.equal(movedTo('/work/apps'), '/work/connections');
  assert.equal(movedTo('/work/apps/plugin%3Acrm'), '/work/connections/plugin%3Acrm');
  assert.equal(movedTo('/settings/account/connectors'), '/work/connections');
  assert.equal(movedTo('/integrations/my-accounts'), '/work/connections');
  assert.equal(movedTo('/settings/account/connectors/plugin%3Acrm'), '/work/connections/plugin%3Acrm');
});
