// uc-kb-4 search several knowledge bases in one call, ui layer:
// docs/usecases/kb-service/search-several-bases-at-once.md, steps 1 and 6 on the agent's Knowledge tab, and step 4's
// workflow step as its editor shows it: "Search with" and "Chunks per call".
// TODO manual: step 4, running the step after one of its bases is renamed, and the run naming the one not found.
import { AGENTS_PORT, check, chromium, consoleSignIn, finish, shootBothWidths, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD, PEOPLE, addKnowledgeBase, authHeaders, madeThings, publishAgent, setup, signInAs } from '@ops-ai/usecase-runner/steps';

const STAMP = Date.now().toString(36);
const QUERY = 'wire cost for {$.input.name}';
const WORKFLOW = `uckb4_${STAMP}`;
const node = (id, type, name, parameters = {}) => ({ id, type, typeVersion: 1, name, parameters });
const wire = (from, port, to) => ({ from: { node: from, port }, to: { node: to, port: 'in' } });

await withUiStack(
  async (consoleUrl) => {
    const made = madeThings();
    const james = await signInAs(PEOPLE.james);
    const browser = await chromium.launch();
    const errors = [];
    try {
      const base = async (name, threshold) => {
        const { kbId } = await addKnowledgeBase(james, {
          name: `${name} ${STAMP}`,
          owner: PEOPLE.james,
          items: [{ name: 'wire-fees', title: `${name} page`, text: 'A domestic wire is taken at the branch.' }],
          made,
        });
        await james.raw.kb.knowledge_bases_update({ path: { kb_id: kbId }, body: { retrieval: { searchMode: 'keyword', threshold } } });
        return kbId;
      };
      const strict = await base('Strict wire rules', 0.9);
      const loose = await base('Branch notes', 0);
      const { agentId } = await publishAgent(james, { name: `Wire desk ${STAMP}`, role: 'Answers questions about wires', made });
      await james.agents.update(agentId, { collections: [strict, loose] });

      const admin = await consoleSignIn(browser, consoleUrl, PEOPLE.james, PASSWORD, errors);
      await admin.goto(`${consoleUrl}/build/agents/${agentId}/knowledge`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await shootBothWidths(admin, 'kb-service', 'uc-kb-4-agent-knowledge', async () => {
        const line = admin.getByTestId('agent-knowledge-per-call');
        await line.waitFor({ timeout: 90_000 });
        const named = (name) => admin.getByText(`${name} ${STAMP}`).first().waitFor({ timeout: 45_000 }).then(() => true, () => false);
        const both = (await named('Strict wire rules')) && (await named('Branch notes'));
        const fits = await admin.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
        check(`1 and 6 at ${admin.viewportSize().width}: both bases are listed with the line saying up to 10 are searched in one call`, both && (await line.innerText()).includes('Up to 10') && fits, { both, fits });
      });
      await admin.setViewportSize({ width: 1440, height: 1000 });

      const agents = `http://127.0.0.1:${AGENTS_PORT}`;
      const headers = await authHeaders(PEOPLE.james);
      const definition = {
        schemaVersion: 2,
        id: WORKFLOW,
        name: `Wire lookup ${STAMP}`,
        nodes: [
          node('start', 'ops.trigger.request', 'Request', { inputSchema: { type: 'object', properties: { name: { type: 'string' } } } }),
          node('search', 'ops.ai.knowledge', 'Look up the rule', { kbIds: [strict, loose] }),
          node('done', 'ops.flow.end', 'Done', { outcome: 'ok' }),
        ],
        connections: [wire('start', 'payload', 'search'), wire('search', 'found', 'done'), wire('search', 'notFound', 'done')],
      };
      await setup(await fetch(`${agents}/v1/workflows/definitions`, { method: 'POST', headers, body: JSON.stringify({ definition }) }));

      await admin.goto(`${consoleUrl}/build/workflows/definitions/${WORKFLOW}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await admin.locator('[data-testid="definition-node"][data-node-id="search"]').dblclick({ timeout: 90_000 });
      const sheet = admin.getByTestId('step-sheet');
      const field = sheet.getByLabel('Search with');
      await field.waitFor({ timeout: 30_000 });
      const help = await sheet.innerText();
      check('4 the step has a "Search with" field saying that empty searches the step\'s input', help.includes('Search with') && help.includes("Empty searches the step's input"), help.slice(0, 500));
      const limit = sheet.getByLabel('Chunks per call');
      await limit.fill('50');
      check('4 Chunks per call takes no more than 20', (await limit.inputValue()) === '20', await limit.inputValue());
      await field.fill(QUERY);
      await admin.getByTestId('definition-save').first().click();
      let saved = '';
      for (let i = 0; i < 30 && !saved.includes(QUERY); i += 1) {
        await new Promise((r) => setTimeout(r, 1000));
        saved = await (await fetch(`${agents}/v1/workflows/definitions/${WORKFLOW}`, { headers })).text();
      }
      check('4 the query typed into "Search with" is saved on the step', saved.includes(QUERY), saved.slice(0, 500));
      check('no page errors', errors.length === 0, errors);
    } finally {
      await browser.close();
      await made.cleanUp();
    }
  },
  { platform: true, demo: true },
);

finish();
