import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

// Read through a variable so the type check does not need the module before it exists.
const MODULE = './phone-menu.ts';

test('a click on a link in a phone menu closes it; other clicks and the desktop sidebar do not', async () => {
  const { closesPhoneMenu } = (await import(MODULE)) as { closesPhoneMenu: (phone: boolean, target: unknown) => boolean };
  const inLink = { closest: (selector: string) => (selector === 'a[href]' ? {} : null) };
  const button = { closest: () => null };
  assert.equal(closesPhoneMenu(true, inLink), true);
  assert.equal(closesPhoneMenu(true, button), false);
  assert.equal(closesPhoneMenu(false, inLink), false);
  // Both sidebars that open as a sheet on a phone hold their links inside the closer.
  for (const file of ['../components/app-sidebar.tsx', '../components/settings/settings-sidebar.tsx']) {
    assert.match(readFileSync(new URL(file, import.meta.url), 'utf8'), /<ClosesOnLink>[\s\S]*<\/ClosesOnLink>\s*<\/Sidebar>/, file);
  }
});
