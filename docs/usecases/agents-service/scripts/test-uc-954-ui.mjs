// uc-954 a builder brings an agent in from a file or a blank start, ui layer:
// docs/usecases/agents-service/a-builder-brings-an-agent-in.md, steps 4 to 7. James uploads a file that is not YAML,
// one naming a tool his team lacks and a clean one, then starts a blank agent. Platform sign-in, demo team.
import { check, chromium, consoleSignIn, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { JAMES, PASSWORD } from '../../lib/workflow_ui.mjs';

const tag = Math.random().toString(16).slice(2, 6);
const file = (name, text) => ({ name, mimeType: 'application/yaml', buffer: Buffer.from(text) });
const BROKEN = file('broken.yaml', 'apiVersion: ops.ai/v2\nname: "Clinic rebooking\nrole: [unclosed\n');
const UNKNOWN = file('unknown-tool.yaml', `apiVersion: ops.ai/v2\nname: Clinic rebooking desk ${tag}\nrole: Rebooks missed appointments.\ntoolIds:\n  - no_such_tool\n`);
const CLEAN = file('clinic.yaml', `apiVersion: ops.ai/v2\nname: Clinic rebooking desk ${tag}\nrole: Rebooks missed appointments.\ninstructions: Offer the next two open slots.\n`);

await withUiStack(
  async (consoleUrl) => {
    const browser = await chromium.launch();
    const errors = [];
    try {
      const page = await consoleSignIn(browser, consoleUrl, JAMES, PASSWORD, errors);
      await page.goto(`${consoleUrl}/build/agents/describe`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('builder-upload').click({ timeout: 120_000 });
      const input = page.getByTestId('upload-input');
      const create = page.getByTestId('upload-create');

      await input.setInputFiles(BROKEN);
      const broken = await page.getByTestId('upload-problems').innerText({ timeout: 20_000 });
      check('4 a file that is not YAML names the line it breaks on, and Create agent is off', /line \d+/.test(broken) && (await create.isDisabled()), { broken });

      await input.setInputFiles(UNKNOWN);
      await page.getByTestId('upload-problems').getByText('/toolIds/0').waitFor({ timeout: 30_000 });
      check('5 a tool the team lacks is listed with its path, and Create agent is off', await create.isDisabled(), { problems: await page.getByTestId('upload-problems').innerText() });

      await input.setInputFiles(CLEAN);
      await page.getByTestId('upload-file').getByText('Ready to create').waitFor({ timeout: 30_000 });
      const posts = [];
      page.on('request', (r) => r.method() === 'POST' && /\/v1\/agents$/.test(r.url()) && posts.push(r.postDataJSON()));
      await create.click();
      await page.waitForURL(/\/build\/agents\/[^/]+\/instructions/, { timeout: 60_000 });
      check('6 a clean file creates the agent with one POST and opens its Instructions', posts.length === 1 && posts[0]?.spec?.name === `Clinic rebooking desk ${tag}`, { url: page.url(), posts: posts.length });

      await page.goto(`${consoleUrl}/build/agents/describe`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('builder-blank').click({ timeout: 120_000 });
      await page.getByLabel('Name').fill(`Blank desk ${tag}`);
      await page.getByLabel('Role').fill('Answers clinic questions.');
      await page.getByTestId('blank-create').click();
      await page.waitForURL(/\/build\/agents\/[^/]+\/instructions/, { timeout: 60_000 });
      check('7 a blank agent with a name and a role opens on its Instructions', /\/instructions$/.test(new URL(page.url()).pathname), { url: page.url() });

      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
    }
  },
  { platform: true, demo: true },
);

finish();
