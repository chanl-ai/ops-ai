// Renders slides/*.html to PNG with Playwright's Chromium, converts the same DOM to .pptx with dom-to-pptx
// (injected as its browser bundle, because its CLI needs Puppeteer's own browser), and writes out/.
//   node build.mjs [--out out] [--fixes on|off] [--fonts http|file]
// dom-to-pptx and playwright-core come from experiments/risk-team/package.json (npm ci there); fonts from ../fonts/html.
import { createServer } from 'node:http';
import { mkdirSync, readFileSync, writeFileSync, existsSync, copyFileSync } from 'node:fs';
import { join, extname, dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const LAB = resolve(HERE, '../..');
const ORDER = ['cover', 'gap', 'capabilities', 'platform', 'a-chat'];
const arg = (k, d) => { const i = process.argv.indexOf('--' + k); return i > 0 ? process.argv[i + 1] : d; };
const OUT = resolve(HERE, arg('out', 'out'));
const FIXES = arg('fixes', 'on') === 'on';
const FONTS = arg('fonts', 'http');
const FONT_DIR = resolve(HERE, '../fonts/html/static'); // static cuts of the variable Public Sans; see README
mkdirSync(OUT, { recursive: true });

const MIME = { '.html': 'text/html', '.css': 'text/css', '.png': 'image/png', '.ttf': 'font/ttf', '.js': 'text/javascript' };
const server = createServer((req, res) => {
  const p = decodeURIComponent(new URL(req.url, 'http://x').pathname);
  const file = p.startsWith('/fonts/') ? join(FONT_DIR, p.slice(7)) : join(HERE, p);
  if (!file.startsWith(HERE) && !file.startsWith(FONT_DIR) || !existsSync(file)) { res.writeHead(404).end(); return; }
  res.writeHead(200, { 'content-type': MIME[extname(file)] || 'application/octet-stream', 'access-control-allow-origin': '*' });
  res.end(readFileSync(file));
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const base = `http://127.0.0.1:${server.address().port}`;

const fontBase = FONTS === 'file' ? pathToFileURL(FONT_DIR).href + '/' : `${base}/fonts/`;
writeFileSync(join(OUT, 'fonts.css'), `
@font-face { font-family: 'Public Sans'; font-style: normal; font-weight: 400; src: url('${fontBase}PublicSans-Regular.ttf') format('truetype'); }
@font-face { font-family: 'Public Sans'; font-style: normal; font-weight: 700; src: url('${fontBase}PublicSans-Bold.ttf') format('truetype'); }
@font-face { font-family: 'Public Sans'; font-style: italic; font-weight: 400; src: url('${fontBase}PublicSans-Italic.ttf') format('truetype'); }
@font-face { font-family: 'IBM Plex Mono'; font-style: normal; font-weight: 400; src: url('${fontBase}IBMPlexMono-Regular.ttf') format('truetype'); }
@font-face { font-family: 'IBM Plex Mono'; font-style: normal; font-weight: 700; src: url('${fontBase}IBMPlexMono-Bold.ttf') format('truetype'); }
`);
// Markup rule (not expressible in CSS): text sitting directly in a rounded box is placed by the converter inside a
// roundRect shape, whose preset text rectangle is inset by 0.29 x radius, so the text lands 4-5px right and low.
// Text in a block child stays a separate text box; the rounded box becomes a plain shape behind it.
const markupFixes = (html) => (FIXES ? html.replace(/<p class="(cpin|cppro)">(.*?)<\/p>/g, '<div class="$1"><p>$2</p></div>') : html);
const slides = ORDER.map((id) => `<div class="stage">\n${markupFixes(readFileSync(join(HERE, 'slides', id + '.html'), 'utf8')).replaceAll('src="img/', 'src="/slides/img/')}</div>`);
const tpl = readFileSync(join(HERE, 'template.html'), 'utf8')
  .replace('%%SLIDES%%', slides.join('\n'))
  .replace('href="/converter-fixes.css"', FIXES ? 'href="/converter-fixes.css"' : 'href="data:text/css,"');
writeFileSync(join(OUT, 'deck.html'), tpl);

const { chromium } = await import('playwright-core');
const exe = process.env.CHROMIUM_PATH;
const browser = await chromium.launch(exe ? { executablePath: exe, args: ['--no-sandbox'] } : {});
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
const logs = [];
page.on('console', (m) => logs.push(`[${m.type()}] ${m.text()}`));
page.on('pageerror', (e) => logs.push(`[pageerror] ${e.message}`));
page.on('requestfailed', (r) => logs.push(`[requestfailed] ${r.url()} ${r.failure()?.errorText}`));
const outRel = OUT.slice(HERE.length);
await page.goto(`${base}${outRel}/deck.html`, { waitUntil: 'networkidle' });
await page.evaluate(() => document.fonts.ready);
const fontsUsed = await page.evaluate(() => [...document.fonts].map((f) => `${f.family} ${f.style} ${f.weight} ${f.status}`));
console.log('fonts:', fontsUsed.join(' | '));

// Converter prepass (fix 3). Every text box the converter writes gets the exact width Chromium measured. With wrap on, a
// one-line label whose width is the text width wraps as soon as another renderer measures a fraction of a pixel more
// ("In concept" -> "In / concept"). One-line text therefore gets nowrap; multi-line text keeps pre-wrap (fix 1) and reflows.
if (FIXES) {
  const n = await page.evaluate(() => {
    let one = 0;
    for (const el of document.querySelectorAll('section h1, section h2, section h3, section p')) {
      const cs = getComputedStyle(el);
      const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.3;
      const r = document.createRange(); r.selectNodeContents(el);
      const rects = [...r.getClientRects()];
      if (!rects.length) continue;
      const h = Math.max(...rects.map((b) => b.bottom)) - Math.min(...rects.map((b) => b.top));
      if (h < lh * 1.5) { el.style.whiteSpace = 'nowrap'; one++; }
    }
    return one;
  });
  console.log(`prepass: ${n} one-line text elements set to nowrap`);
}
for (const id of ORDER) await page.locator(`section#${id}`).screenshot({ path: join(OUT, `browser-${id}.png`) });

// every rendered word with its box (1920x1080 slide coordinates), to measure drift against the pptx render
const domWords = await page.evaluate((ids) => Object.fromEntries(ids.map((id) => {
  const sec = document.querySelector(`section#${id}`);
  const o = sec.getBoundingClientRect();
  const out = [];
  const walk = document.createTreeWalker(sec, NodeFilter.SHOW_TEXT);
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    if (n.parentElement.closest('aside') || !n.textContent.trim()) continue;
    for (const m of n.textContent.matchAll(/\S+/g)) {
      const r = document.createRange(); r.setStart(n, m.index); r.setEnd(n, m.index + m[0].length);
      const b = r.getClientRects()[0];
      if (b && b.width) out.push({ w: m[0], x: b.left - o.left, y: b.top - o.top, r: b.right - o.left, b: b.bottom - o.top, cls: n.parentElement.className });
    }
  }
  return [id, out];
})), ORDER);
writeFileSync(join(OUT, 'dom-words.json'), JSON.stringify(domWords));
// DOM text per slide, for the editability diff
const domText = await page.evaluate((ids) => Object.fromEntries(ids.map((id) => {
  const s = document.querySelector(`section#${id}`);
  return [id, { text: s.innerText, imgs: s.querySelectorAll('img').length, svgs: s.querySelectorAll('svg').length }];
})), ORDER);
writeFileSync(join(OUT, 'dom-text.json'), JSON.stringify(domText, null, 1));

await page.addScriptTag({ path: join(LAB, 'node_modules/dom-to-pptx/dist/dom-to-pptx.bundle.js') });
const b64 = await page.evaluate(async () => {
  const blob = await window.domToPptx.exportToPptx(Array.from(document.querySelectorAll('section')), {
    skipDownload: true, width: 13.333, height: 7.5, svgAsVector: true, lang: 'en-US', fileName: 'deck.pptx',
  });
  const bytes = new Uint8Array(await blob.arrayBuffer());
  let s = ''; for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
});
writeFileSync(join(OUT, 'deck.pptx'), Buffer.from(b64, 'base64'));
writeFileSync(join(OUT, 'export-console.log'), logs.join('\n') + '\n');
console.log(`wrote ${join(OUT, 'deck.pptx')} (${Buffer.from(b64, 'base64').length} bytes), ${logs.length} console lines`);
for (const l of logs.slice(0, 25)) console.log(l);
await browser.close();
server.close();
