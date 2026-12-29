// uc-612 an install turns a feature on or off from its config, ui layer:
// docs/usecases/tools-service/an-install-turns-a-feature-on.md. Priya signs in to a console on platform sign-in twice:
// on an install with no flags, nothing offers the MCP address or connecting an outside assistant; on one whose
// OPS_FLAGS names mcp_gateway, the same places show it. The flag reaches platform-service and tools-service from this
// process's environment, as the install config reaches them.
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';

import { absentAfter, check, chromium, consoleSignIn, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { PASSWORD, PRIYA } from '../../lib/workflow_ui.mjs';

// ⌘K opens on an address with no page of its own: every entry checked here is the console's own page or action.
const PALETTE_PAGE = '/uc-612-palette';
// The groups ⌘K draws of its own pages and actions; any other heading is a list of records or recent items.
const OWN_GROUPS = ['Actions', 'Work', 'Agent Builder', 'Data Gateway', 'Governance'];

/**
 * Opens ⌘K, searches, and answers the option labels once the search has settled. `shows` is an entry the query must
 * find on this install, so the list is read only after it drew; `without` names what must not be in it then.
 */
async function palette(page, query, shows, without) {
  await page.keyboard.press('Meta+k');
  const dialog = page.getByRole('dialog', { name: 'Search and commands' });
  const input = dialog.getByRole('combobox');
  await input.waitFor({ timeout: 30_000 });
  await input.fill(query);
  const entry = dialog.getByRole('option', { name: shows });
  await dialog.getByText('Searching…').waitFor({ state: 'hidden', timeout: 30_000 });
  if (without) await absentAfter(entry, dialog.getByRole('option', { name: without.what }), without.name, 30_000);
  else await entry.waitFor({ timeout: 30_000 }).catch(() => undefined);
  const labels = await dialog.getByRole('option').allInnerTexts();
  await page.keyboard.press('Escape');
  return labels.join(' | ');
}

/** What ⌘K asks for, the groups it draws before anything is typed, and the groups two searches draw. */
async function searchBox(page) {
  await page.keyboard.press('Meta+k');
  const dialog = page.getByRole('dialog', { name: 'Search and commands' });
  const input = dialog.getByRole('combobox');
  await input.waitFor({ timeout: 30_000 });
  await page.waitForLoadState('networkidle', { timeout: 30_000 }).catch(() => undefined);
  const headings = () => dialog.locator('[cmdk-group-heading]').filter({ visible: true }).allInnerTexts();
  const asks = await input.getAttribute('placeholder');
  const opened = await headings();
  await input.fill('knowledge bases');
  await dialog.getByRole('option', { name: /^Knowledge bases/ }).first().waitFor({ timeout: 30_000 });
  await dialog.getByText('Searching…').waitFor({ state: 'hidden', timeout: 30_000 });
  const typed = await headings();
  // A word of customer matters: the box answers it with its own pages, or says nothing matches.
  await input.fill('dispute');
  await dialog.getByRole('option', { name: /^Knowledge bases/ }).first().waitFor({ state: 'hidden', timeout: 30_000 });
  await dialog.getByText('Searching…').waitFor({ state: 'hidden', timeout: 30_000 });
  const matter = await headings();
  await page.keyboard.press('Escape');
  return { asks, opened, typed, matter };
}

/** What each place shows about the MCP address, for one install. */
async function walk(consoleUrl, step, shows, without) {
  const browser = await chromium.launch();
  const errors = [];
  const seen = {};
  try {
    const page = await consoleSignIn(browser, consoleUrl, PRIYA, PASSWORD, errors);
    await page.goto(`${consoleUrl}/channels`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByTestId('channel-gallery').waitFor({ timeout: 90_000 });
    await page.getByTestId('connect-channel').click();
    // Counted after the button, which needs the same answer as the MCP tab: the gallery draws before it.
    seen.tab = await page.getByTestId('channel-tab-mcp').count();
    seen.card = await page.getByTestId('gallery-mcp').count();
    seen.soon = (await page.getByText(/coming soon/).first().innerText()).trim();
    await page.keyboard.press('Escape');
    await page.goto(`${consoleUrl}${PALETTE_PAGE}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByTestId('header-search').waitFor({ timeout: 90_000 });
    if (without) seen.search = await searchBox(page);
    seen.palette = await palette(page, 'mcp', shows, without);
    await page.goto(`${consoleUrl}/channels/mcp`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByText('This page could not be found').or(page.getByTestId('channel-tab-mcp')).first().waitFor({ timeout: 90_000 });
    seen.notFound = await page.getByText('This page could not be found').count();
    await page.goto(`${consoleUrl}/tools/custom`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
    await page.getByRole('tab', { name: /^Workflows/ }).or(page.getByRole('button', { name: /^Workflows/ })).first().click({ timeout: 90_000 });
    await page.getByTestId('workflow-tools').waitFor({ timeout: 60_000 });
    seen.toolsLink = await page.getByTestId('workflow-tools-manage').count();
    mkdirSync(evidenceDir('612', 'screens'), { recursive: true });
    await page.screenshot({ path: join(evidenceDir('612', 'screens'), `${step}-tools.png`) });
  } finally {
    await browser.close();
  }
  return { seen, errors };
}

delete process.env.OPS_FLAGS;
const off = await withUiStack((url) => walk(url, 'off', /Connect a system/, { what: /^MCP/, name: '1 with no flags, ⌘K does not offer MCP links' }), { platform: true, tools: {} });
check('1 with no flags, Channels has no MCP tab or card', off.seen.tab === 0 && off.seen.card === 0, off.seen);
check('1 with no flags, the Connect channel menu does not name MCP as coming soon', !/MCP/.test(off.seen.soon), off.seen.soon);
check('1 with no flags, /channels/mcp is not found', off.seen.notFound === 1, off.seen);
check('1 with no flags, Tools does not link to the MCP tab', off.seen.toolsLink === 0, off.seen);
const { asks, opened, typed, matter } = off.seen.search;
check('1 ⌘K asks for pages and actions', asks === 'Search pages and actions…', asks);
check('1 ⌘K lists pages and actions, no record and nothing recent', opened.length === OWN_GROUPS.length && typed.length > 0 && [...opened, ...typed, ...matter].every((g) => OWN_GROUPS.includes(g)), { opened, typed, matter });
check('1 no page error', off.errors.length === 0, off.errors);

process.env.OPS_FLAGS = 'mcp_gateway';
const on = await withUiStack((url) => walk(url, 'on', /MCP links/), { platform: true, tools: {} });
check('2 with mcp_gateway on, ⌘K offers MCP links', /MCP links/.test(on.seen.palette), on.seen.palette);
// The links are listed on their own tab: a gallery card would count them as not set up (channel-gallery.tsx).
check('2 with mcp_gateway on, Channels has the MCP tab and no gallery card for it', on.seen.tab === 1 && on.seen.card === 0, on.seen);
check('2 with mcp_gateway on, /channels/mcp opens the MCP channel', on.seen.notFound === 0, on.seen);
check('2 with mcp_gateway on, Tools links to the MCP tab', on.seen.toolsLink === 1, on.seen);
check('2 no page error', on.errors.length === 0, on.errors);

finish();
