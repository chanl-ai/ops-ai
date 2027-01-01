import assert from 'node:assert/strict';
import { test } from 'node:test';

import { actsAs, callFailure, failureWords } from './failure-words.ts';

test('a failed call reads in words by its code, else its own message, never the bare code', () => {
  assert.equal(failureWords('CONNECTION_NOT_LINKED'), 'This account is not connected yet. Connect it in Connectors.');
  // An app the team has off reads apart from one the install does not have, which only an operator installs.
  assert.equal(failureWords('APP_OFF_FOR_TEAM'), 'The app is turned off for this team. A team admin can turn it on.');
  assert.equal(failureWords('PLUGIN_DISABLED'), 'The app is not installed here. An admin needs to install it.');
  assert.equal(failureWords('SOMETHING_NEW', 'crm.bank.test answered 502'), 'crm.bank.test answered 502. If this was a change, check the app before trying again.');
  assert.equal(failureWords('SOMETHING_NEW', 'got SOMETHING_NEW'), 'The call failed. If this was a change, check the app before trying again.');
  // How a tool is added differs from tool to tool, so the gateway's message is what a person needs.
  const how = 'Website’s List a site’s pages is not added to this team; add it with `opsai apps add-tool plugin:opsai.web web_list_pages`.';
  // The gateway refuses that call rather than failing it, so the log's row is a refused one.
  assert.deepEqual(callFailure({ status: 'denied', errorCode: 'TOOL_NOT_ADDED', errorMessage: how, denyReason: how }), { label: 'Denied', words: how });
  assert.deepEqual(callFailure({ status: 'denied', denyReason: 'the same write is already running' }), { label: 'Denied', words: 'the same write is already running' });
  assert.deepEqual(callFailure({ status: 'denied', denyReason: 'no_approval' }), { label: 'Denied', words: 'no approval for this workflow' });
  assert.equal(callFailure({ status: 'denied' }), null);
  assert.equal(callFailure({ status: 'ok' }), null);
});

test('a sign-in request says whether the tool reads or changes something as the person', () => {
  assert.equal(actsAs({ app: 'Salesforce', access: 'read' }), 'This tool reads Salesforce as you');
  assert.equal(actsAs({ app: 'Salesforce', access: 'write' }), 'This tool makes the change in Salesforce in your name');
});
