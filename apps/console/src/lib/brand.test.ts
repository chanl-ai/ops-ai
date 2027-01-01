import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { themeCss } from './brand.ts';
import { THEMES } from './themes.ts';

test('a value that is not a colour is ignored, so it cannot start a rule of its own', () => {
  assert.equal(themeCss({ primary: 'red}body{display:none' }), '');
  assert.equal(themeCss({ primary: 'url(https://evil.example)' }), '');
});

const luminance = (value: string) => {
  const [l, c, h] = value.match(/[\d.]+/g)!.map(Number) as [number, number, number];
  const a = c * Math.cos((h * Math.PI) / 180);
  const b = c * Math.sin((h * Math.PI) / 180);
  const L = (l + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const M = (l - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const S = (l - 0.0894841775 * a - 1.291485548 * b) ** 3;
  const [r, g, bl] = [4.0767416621 * L - 3.3077115913 * M + 0.2309699292 * S, -1.2684380046 * L + 2.6097574011 * M - 0.3413193965 * S, -0.0041960863 * L - 0.7034186147 * M + 1.707614701 * S].map((x) => Math.min(1, Math.max(0, x))) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
};
const contrast = (x: string, y: string) => {
  const [dark, light] = [luminance(x), luminance(y)].sort((p, q) => p - q) as [number, number];
  return (light + 0.05) / (dark + 0.05);
};
/** Words, and what they are read on. */
const READ: [string, string[]][] = [
  ['foreground', ['background', 'card', 'muted']],
  ['muted-foreground', ['background', 'card', 'muted', 'popover']],
  ['popover-foreground', ['popover']],
  ['primary', ['background', 'card']],
  ['primary-foreground', ['primary']],
  ['secondary-foreground', ['secondary']],
  ['accent-foreground', ['accent']],
  ['sidebar-foreground', ['sidebar']],
  ['sidebar-accent-foreground', ['sidebar-accent']],
];

/** Lines that must be seen, and what they are drawn on. */
const SEEN: [string, string[]][] = [
  ['ring', ['background', 'card']],
  ['sidebar-ring', ['sidebar']],
];
/** The app's own words for an error, a warning and a success, which no theme sets. */
const OWN = ['destructive-text', 'warning-text', 'success-text'];

test('every theme sets the same colours, all known to the console, and its words and focus ring are readable', () => {
  const css = readFileSync(new URL('../app/globals.css', import.meta.url), 'utf8');
  const names = Object.keys(THEMES['modern-minimal']!.light).sort();
  for (const name of names) assert.ok(css.includes(`--${name}:`), `globals.css has no --${name}`);
  const own = { light: css.slice(css.indexOf(':root,'), css.indexOf('\n.dark {')), dark: css.slice(css.indexOf('\n.dark {')) };
  for (const [theme, modes] of Object.entries(THEMES))
    for (const [mode, set] of Object.entries(modes)) {
      const colours: Record<string, string> = { ...set };
      for (const name of OWN) colours[name] = own[mode as 'light' | 'dark'].match(new RegExp(`--${name}: ([^;]+);`))![1]!;
      assert.deepEqual(Object.keys(set).sort(), names, `${theme} ${mode}`);
      for (const [words, grounds] of [...READ, ...OWN.map((o): [string, string[]] => [o, ['background', 'card']])])
        for (const ground of grounds) {
          const at = contrast(colours[words]!, colours[ground]!);
          assert.ok(at >= 4.5, `${theme} ${mode}: ${words} on ${ground} is ${at.toFixed(2)}:1`);
        }
      for (const [line, grounds] of SEEN) for (const ground of grounds) assert.ok(contrast(colours[line]!, colours[ground]!) >= 3, `${theme} ${mode}: ${line} on ${ground}`);
    }
});
