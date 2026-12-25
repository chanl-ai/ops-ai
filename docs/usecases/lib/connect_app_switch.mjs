// Whether the console's Add data source offers Connect an app: its one switch, read from the console's source
// (apps/console/src/components/knowledge/add-choices.ts). A ui script walks Connect an app only while it is on, and
// while it is off checks the menu does not offer it, with `notOffered`.
import { readFileSync } from 'node:fs';

const source = new URL('../../../apps/console/src/components/knowledge/add-choices.ts', import.meta.url);

export const CONNECT_APP = /export const CONNECT_APP_SHOWN = true;/.test(readFileSync(source, 'utf8'));

/** With the base's page open: true when its Add data source menu, opened here and closed again, has no Connect an app. */
export async function notOffered(page) {
  await page.getByTestId('kb-add-source').first().click({ timeout: 60_000 });
  await page.getByTestId('kb-add-files').waitFor({ timeout: 60_000 });
  const absent = (await page.getByTestId('kb-add-apps').count()) === 0;
  await page.keyboard.press('Escape');
  return absent;
}
