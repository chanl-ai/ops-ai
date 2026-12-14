// The recorder's own check, run by `node scripts/videos/record.mjs --self-test` or `make video-self-test`: plants the two
// ways an outline goes wrong on a page built here and fails unless the outline refuses each one and the probes report each.
//   wide: the element is wider than the window, so it cannot be outlined whole (overlay.planFrame, "does not fit")
//   cut:  the element sits past the window edge and scrolling cannot bring it in (planFrame, "still cut off")
// A control page with a caption and an element that fits proves the probes are silent on a good take, so a probe that
// reported everything would fail here too.

import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const SIZE = { width: 1440, height: 900 };

const page =(body) => `<!doctype html><meta charset="utf-8"><body style="margin:0;font:16px sans-serif">${body}</body>`;

const WIDE = 'Wide card runs past the window';
const CUT = 'Cut off card sits past the edge';
const FITS = 'Card that fits the window';

const PLANTS = [
  {
    name: 'wide',
    html: page(`<div id="subject" style="width:1700px;padding:8px">${WIDE}</div>`),
    text: WIDE,
    refusal: /does not fit a 1440x900 window/,
  },
  {
    name: 'cut',
    // Fixed, so scrollIntoView cannot move it: its left edge stays past the window.
    html: page(`<div id="subject" style="position:fixed;top:200px;left:-200px;width:400px;padding:8px">${CUT}</div>`),
    text: CUT,
    refusal: /still cut off by the window edge after scrolling/,
  },
];

// BRAND=<file>: a brand file that is missing or wrong is refused with its path named, a good one colours the caption and
// the outline and puts the logo and the names on screen, and no brand leaves today's colours and nothing else.
async function brandChecks(tab, overlay, expect) {
  const { frameOf, showCaption, loadBrand, useBrand } = overlay;
  const dir = mkdtempSync(join(tmpdir(), 'video-brand-'));
  const write = (name, body) => {
    const file = join(dir, name);
    writeFileSync(file, typeof body === 'string' ? body : JSON.stringify(body));
    return file;
  };
  write('mark.svg', '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"><rect width="40" height="40" fill="#0b5d3b"/></svg>');
  const good = { productName: 'Acme Assist', companyName: 'Acme Corp', primary: '#0b5d3b', accent: '#e11d48', logo: 'mark.svg' };
  const refused = [
    ['a file that is not there', join(dir, 'nope.json'), 'nope.json'],
    ['a file that is not JSON', write('bad.json', '{not json'), 'bad.json'],
    ['a colour that is not a hex colour', write('colour.json', { ...good, accent: 'orange' }), 'accent'],
    ['a logo that is not there', write('logo.json', { ...good, logo: 'gone.svg' }), 'gone.svg'],
    ['no product name', write('name.json', { ...good, productName: '' }), 'productName'],
  ];
  for (const [what, file, named] of refused) {
    let refusal = '';
    try {
      loadBrand(file);
    } catch (e) {
      refusal = String(e?.message ?? e);
    }
    expect(refusal.startsWith('FAIL brand') && refusal.includes(file) && refusal.includes(named), `brand: ${what} is refused with its path named (${refusal || 'it was accepted'})`);
  }

  const look = () =>
    tab.evaluate(() => {
      const caption = document.getElementById('__story-caption');
      const logo = document.getElementById('__story-logo');
      return {
        background: getComputedStyle(caption).backgroundColor,
        text: caption.textContent,
        outline: getComputedStyle(document.getElementById('__story-hl')).borderTopColor,
        logo: logo ? { src: logo.getAttribute('src'), right: logo.getBoundingClientRect().right, top: logo.getBoundingClientRect().top } : null,
      };
    });
  const film = async () => {
    await tab.setContent(page(`<div id="subject" style="width:600px;padding:8px">${FITS}</div>`));
    await frameOf(tab, tab.locator('#subject'));
    await showCaption(tab, 'Open the agent list', 'Step 1');
    return look();
  };

  useBrand(loadBrand(write('acme.json', good)));
  const branded = await film();
  expect(branded.background === 'rgba(11, 93, 59, 0.92)', `brand: the caption takes the primary colour (${branded.background})`);
  expect(branded.outline === 'rgb(225, 29, 72)', `brand: the outline takes the accent colour (${branded.outline})`);
  expect(branded.text.includes('Acme Assist') && branded.text.includes('Acme Corp'), `brand: the caption names the product and the company (${branded.text})`);
  expect(Boolean(branded.logo?.src.startsWith('data:image/svg+xml')) && branded.logo.right <= SIZE.width && branded.logo.top < 100, `brand: the logo sits in the corner (${JSON.stringify(branded.logo)})`);

  useBrand(null);
  const plain = await film();
  expect(
    plain.background === 'rgba(17, 24, 39, 0.92)' && plain.outline === 'rgb(245, 158, 11)' && plain.text === 'Step 1Open the agent list' && plain.logo === null,
    `brand: with none, the caption, outline and page are as they were (${JSON.stringify(plain)})`,
  );
}

export async function selfTest() {
  const [{ chromium }, overlay, { pageFindings }] = await Promise.all([
    import('@ops-ai/usecase-runner/harness'),
    import('../overlay.mjs'),
    import('../probes.mjs'),
  ]);
  const { frameOf, showCaption } = overlay;
  const failures = [];
  const expect = (ok, what) => {
    console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}`);
    if (!ok) failures.push(what);
  };
  let browser;
  try {
    browser = await chromium.launch();
    const context = await browser.newContext({ viewport: SIZE });
    const tab = await context.newPage();

    for (const plant of PLANTS) {
      await tab.setContent(plant.html);
      let refusal = '';
      try {
        await frameOf(tab, tab.locator('#subject'));
      } catch (e) {
        refusal = String(e?.message ?? e);
      }
      expect(plant.refusal.test(refusal) && refusal.startsWith('FAIL frame'), `${plant.name}: the outline refuses it (${refusal || 'it drew an outline'})`);
      const found = await pageFindings(tab);
      const reported = found.filter((f) => f.kind === 'UX' && f.what.startsWith('text runs off the screen edge') && f.what.includes(plant.text));
      expect(reported.length === 1, `${plant.name}: the probes report it (${found.map((f) => f.what).join(' | ') || 'nothing reported'})`);
    }

    await tab.setContent(page(`<div id="subject" style="width:600px;padding:8px">${FITS}</div>`));
    const rect = await frameOf(tab, tab.locator('#subject'));
    // The caption holds an id the privacy probe would flag on the page itself; the overlay's own text is not the page's.
    await showCaption(tab, 'Agent ag_0123456789ab is saved', 'Step');
    const quiet = await pageFindings(tab);
    expect(rect.width > 0 && quiet.length === 0, `control: a card that fits is outlined, and neither it nor the caption is reported (${quiet.map((f) => f.what).join(' | ') || 'nothing'})`);
    try {
      await brandChecks(tab, overlay, expect);
    } catch (e) {
      expect(false, `brand: the checks could not run: ${String(e?.message ?? e).split('\n')[0]}`);
    }
  } catch (e) {
    expect(false, `the page could not be built or read: ${String(e?.message ?? e).split('\n')[0]}`);
  } finally {
    await browser?.close().catch(() => {});
  }
  console.log(failures.length ? `self-test: ${failures.length} failed` : 'self-test: both plants refused and reported, control quiet, brand applied and refused');
  return failures.length ? 1 : 0;
}
