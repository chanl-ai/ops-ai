// Prints an HTML file to a PDF with headless Chromium: node render_pdf.mjs <in.html> <out.pdf>
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';

import { chromium } from '@ops-ai/usecase-runner/harness';

const [input, output] = process.argv.slice(2);
if (!input || !output) {
  console.error('usage: node render_pdf.mjs <in.html> <out.pdf>');
  process.exit(2);
}
const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  await page.goto(pathToFileURL(resolve(input)).href, { waitUntil: 'load' });
  await page.pdf({ path: resolve(output), format: 'A4', printBackground: true, preferCSSPageSize: true });
} finally {
  await browser.close();
}
console.log(`rendered ${output}`);
