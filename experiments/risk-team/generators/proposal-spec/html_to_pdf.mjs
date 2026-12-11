// HTML to PDF in headless Chromium, the same launch as ops-ai/scripts/agents/ui_walk.mjs (playwright's chromium.launch()).
// playwright-core comes from experiments/risk-team/package.json; CHROMIUM_PATH names the browser (the image sets it).
// Every request other than the page itself and inline data is refused, so a spec cannot make the browser fetch anything.
//   node html_to_pdf.mjs in.html out.pdf [screens-dir]
// With a third argument it also writes full-page screenshots of the on-screen layout at 1280 and 390 px wide.
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const { chromium } = await import('playwright-core');
const [input, output, screens] = process.argv.slice(2);
if (!input || !output) {
  console.error('usage: node html_to_pdf.mjs in.html out.pdf [screens-dir]');
  process.exit(2);
}

const exe = process.env.CHROMIUM_PATH;
const browser = await chromium.launch(exe ? { executablePath: exe, args: ['--no-sandbox'] } : {});
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const home = pathToFileURL(resolve(input)).href;
  await page.route('**/*', (route) => {
    const url = route.request().url();
    return url === home || url.startsWith('data:') ? route.continue() : route.abort();
  });
  await page.goto(home);
  await page.evaluate(() => document.fonts.ready);
  if (screens) {
    mkdirSync(screens, { recursive: true });
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.screenshot({ path: `${screens}/screen-${width}.png`, fullPage: true });
      const wide = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
      if (wide) console.error(`sideways scroll at ${width}px`);
    }
  }
  await page.emulateMedia({ media: 'print' });
  await page.pdf({ path: output, format: 'Letter', printBackground: true, preferCSSPageSize: true });
  console.log(`wrote ${output}`);
} finally {
  await browser.close();
}
