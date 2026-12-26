// What the walks of a workflow step's sheet share: a small workflow to open, signing in, opening the editor, the
// sheet's text and a settled screenshot.
import path from 'node:path';

import { PASSWORD } from './workflow_ui.mjs';

export const node = (id, type, name, parameters = {}) => ({ id, type, typeVersion: 1, name, parameters });
export const wire = (a, port, b) => ({ from: { node: a, port }, to: { node: b, port: 'in' } });
export const refund = (id) => ({
  schemaVersion: 2,
  id,
  name: `Refund check ${id}`,
  nodes: [
    node('start', 'ops.trigger.request', 'Refund asked', { inputSchema: { type: 'object', properties: { amount: { type: 'number' }, customer: { type: 'string' } } } }),
    node('fields', 'ops.data.set', 'Fields', { values: { amount: '$.input.amount', contact: '$.input.customer' } }),
    node('done', 'ops.flow.end', 'Done', { outcome: 'ok' }),
  ],
  connections: [wire('start', 'payload', 'fields'), wire('fields', 'out', 'done')],
});

export async function signIn(browser, consoleUrl, email, width = 1440) {
  // A new schedule opens in the browser's own time zone and shows its name. On a machine in UTC that name is one of
  // CODE_WORDS, so the browser gets the same zone everywhere and the word stays refused in every text.
  const page = await (await browser.newContext({ viewport: { width, height: 1000 }, timezoneId: 'Europe/Paris' })).newPage();
  await page.goto(`${consoleUrl}/login`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(PASSWORD);
  await page.getByRole('button', { name: /^Sign in/ }).first().click();
  await page.waitForURL((u) => !u.pathname.startsWith('/login'), { timeout: 60_000 });
  return page;
}

export async function openEditor(page, consoleUrl, id) {
  await page.goto(`${consoleUrl}/build/workflows/definitions/${id}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
  await page.getByTestId('definition-node').first().waitFor({ timeout: 90_000 });
}

export const sheetText = async (page) => (await page.getByTestId('step-sheet').innerText()).replace(/\s+/g, ' ');
// Sheets and popovers slide and fade in; a screenshot waits for them to settle.
export const shotsTo = (folder) => async (page, name) => {
  await page.waitForTimeout(600);
  await page.screenshot({ path: path.join(folder, name) });
};
