// uc-960 A developer uploads a Python function as a code tool, ui layer: docs/usecases/tools-service/a-developer-uploads-a-python-function.md
// steps 8 and 9. The platform stack with tools-service and the code runner. James makes a code module that scores a
// loan file, Security (Nadia) approves it, and James runs it from the tool page: Real runs the function in the sandbox,
// Mock answers the operation's mock response.
import { AGENTS_PORT, PLATFORM_PORT, TOOLS_PORT, check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';

const agents = `http://127.0.0.1:${AGENTS_PORT}`;
const tools = `http://127.0.0.1:${TOOLS_PORT}`;
const PASSWORD = 'northfield-demo';
const JAMES = 'j.richardson@harborpine.example';
const NADIA = 'n.petrov@harborpine.example';
const FUNCTION = 'uc951_ui_score';

const SOURCE = `
def main(input):
    payment = input["amount"] / input["months"]
    return {"payment": payment, "affordable": payment < 400}
`;

const tokenFor = async (email) => (await (await fetch(`http://127.0.0.1:${PLATFORM_PORT}/v1/auth/sign-in`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password: PASSWORD }) })).json()).data.token;
const as = (token, team = 'team_ops') => ({ Authorization: `Bearer ${token}`, 'X-Team-Id': team, 'Content-Type': 'application/json' });
const json = async (r) => (await r.json()).data;
const armed = (p) => (p.catch(() => undefined), p);

await withUiStack(
  async (consoleUrl) => {
    const james = as(await tokenFor(JAMES));
    const nadia = as(await tokenFor(NADIA), 'team_security');

    // Setup: the code module, published through Security's review.
    const function_ = {
      name: FUNCTION,
      description: 'Scores a loan file: the monthly payment and whether it is affordable',
      access: 'read',
      input: [
        { name: 'amount', type: 'number', required: true },
        { name: 'months', type: 'number', required: true },
      ],
      code: { source: SOURCE, bindings: [], secrets: [], limits: { memoryMb: 128, timeS: 2, calls: 5 } },
    };
    const made = await fetch(`${tools}/v1/tool-modules`, { method: 'POST', headers: james, body: JSON.stringify({ name: 'uc960-ui-scoring', displayName: 'Loan scoring', system: 'Lending', type: 'code', endpoint: '', function: function_ }) });
    const module = await json(made);
    if (made.status !== 201) throw new Error(`setup: the code module answered ${made.status} ${JSON.stringify(module).slice(0, 300)}`);
    await fetch(`${tools}/v1/tool-modules/${module.id}/reviews`, { method: 'POST', headers: james, body: JSON.stringify({ note: 'uc-960 ui' }) });
    const waiting = (await json(await fetch(`${tools}/v1/tool-modules/${module.id}`, { headers: james }))).versions.find((v) => v.status === 'in_review');
    const decided = await fetch(`${agents}/v1/publish-requests/${waiting.reviewId}/decision`, { method: 'POST', headers: nadia, body: JSON.stringify({ decision: 'approved' }) });
    if (decided.status !== 200) throw new Error(`setup: Security's approval answered ${decided.status} ${(await decided.text()).slice(0, 300)}`);

    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      page.setDefaultTimeout(60_000);
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.goto(`${consoleUrl}/data/tools/${module.id}/operations/${FUNCTION}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      const panel = page.getByTestId('module-test-panel');
      await panel.waitFor({ timeout: 120_000 });
      await panel.locator('#t-amount').fill('12000');
      await panel.locator('#t-months').fill('24');

      // 8 Real runs the function: one run call in real mode, answered by the sandbox (500 a month, not affordable).
      const runOnce = async (label) => {
        await panel.getByRole('radio', { name: label }).click();
        const res = armed(page.waitForResponse((r) => r.request().method() === 'POST' && r.url().includes(`/tool-modules/${module.id}/`) && /\/(run|test)$/.test(new URL(r.url()).pathname), { timeout: 60_000 }));
        await panel.getByTestId('workbench-run').click();
        const r = await res;
        return { status: r?.status(), body: r ? (await r.json()).data : undefined };
      };
      const real = await runOnce('Real');
      const realShown = await panel.getByText('"payment": 500').first().waitFor({ timeout: 30_000 }).then(() => true, () => false);
      check('8 Real on the tool page runs the function in the sandbox and shows its answer, not the mock', real.status === 200 && real.body?.output?.payment === 500 && real.body?.output?.affordable === false && realShown, { status: real.status, output: real.body?.output, log: real.body?.log?.map((l) => l.message), realShown });

      // 9 Mock answers the operation's mock response (none was written), so it never shows the function's answer.
      const mock = await runOnce('Mock');
      check('9 Mock answers the mock response without running the function', mock.status === 200 && mock.body?.output?.payment !== 500, { status: mock.status, output: mock.body?.output });

      await page.setViewportSize({ width: 390, height: 844 });
      const sideways = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
      check('9 no page errors on the tool page, and no sideways scroll at 390', errors.length === 0 && !sideways, { errors: errors.slice(0, 3), sideways });
    } finally {
      await browser.close();
    }
  },
  { platform: true, tools: { gateway: true, runner: true } },
);
finish();
