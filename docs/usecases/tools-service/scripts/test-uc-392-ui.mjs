// uc-392 a tool signs in with a bearer token from its connection, ui layer: docs/usecases/tools-service/connections-bearer.md.
// Priya, an Operations admin, chooses Test now in the account row's menu on a bearer app's page: the live account's token works and never
// shows; after its token is replaced with one the bank does not know, Test fails with the bank's 401. Apps are set up through the API (connection_ui.mjs).
import { check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { CONNECTION_STACK, allowBank, connection, replaceKeys, testTeamAccount } from '../../lib/connection_ui.mjs';
import { PASSWORD, PRIYA, as } from '../../lib/workflow_ui.mjs';

const RUN = Math.random().toString(36).slice(2, 6);
const bearer = (token) => ({ secretValues: { token } });

await withUiStack(
  async (consoleUrl, stack) => {
    await allowBank(stack.bank);
    const P = await as(PRIYA);
    const at = { baseUrl: `https://${stack.bank.host}`, testPath: '/auth/bearer' };
    const right = await connection(P, `uc392 bearer ${RUN}`, 'bearer', { sandbox: bearer('test-bearer-token'), live: bearer('prod-bearer-token') }, at);
    // A key account offers Test now only once a test of it has passed (ops_tools/connections/records.py,
    // account_state), so the second app works first and its token is replaced afterwards, as api step 2 replaces one.
    const wrong = await connection(P, `uc392 wrong ${RUN}`, 'bearer', { live: bearer('prod-bearer-token') }, at);
    await replaceKeys(P, wrong, bearer('not-the-token'), at);

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
      const r = await testTeamAccount(page, consoleUrl, right);
      check('4 the live account tests Working with the team account, answered 200', r.status === 'ok' && /\b200\b/.test(r.said) && /team login/.test(r.said), r.said);
      check('4 neither token shows on its page', !r.page.includes('test-bearer-token') && !r.page.includes('prod-bearer-token'), r.page.slice(0, 300));
      const w = await testTeamAccount(page, consoleUrl, wrong);
      check("5 a token the bank does not know tests Failed with the bank's 401", w.status !== 'ok' && /Failed/.test(w.said) && /\b401\b/.test(w.said), w.said);
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  CONNECTION_STACK,
);

finish();
