// `node scripts/videos/record.mjs --self-test`: plants the two ways an outline goes wrong on a page it builds, and
// checks the overlay frames the first whole and refuses the second. Never reaches the stack.
import { chromium } from '@ops-ai/usecase-runner/harness';

import { frameOf } from './overlay.mjs';

const VIEWPORT = { width: 800, height: 500 };
const PAGE = `<style>body{margin:0;font:16px sans-serif}ul{list-style:none;margin:0;padding:0}
li{height:100px;border:1px solid #888;box-sizing:border-box}#wide{width:1200px;height:40px;background:#ccc}</style>
<div style="height:440px">above the fold</div>
<ul><li id="clip"><span id="inner">Wealth Advisory Guide</span></li></ul>
<div style="height:900px"></div>
<div id="wide">wider than the window</div>`;

const results = [];
const check = (name, ok, detail = '') => {
  results.push(ok);
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${ok ? '' : `: ${detail}`}`);
};

export async function selfTest() {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: VIEWPORT });
    await page.setContent(PAGE);

    // The row's lower edge sits below the window; its text is what the story names. The whole row is framed.
    const rect = await frameOf(page, page.locator('#inner')).catch((e) => ({ error: String(e.message) }));
    const row = await page.locator('#clip').boundingBox();
    const inside = rect && !rect.error && rect.x >= 0 && rect.y >= 0 && rect.x + rect.width <= VIEWPORT.width && rect.y + rect.height <= VIEWPORT.height;
    const whole = inside && row && rect.x <= row.x && rect.y <= row.y && rect.x + rect.width >= row.x + row.width && rect.y + rect.height >= row.y + row.height;
    check('clipped element framed whole', Boolean(whole), `frame ${JSON.stringify(rect)} row ${JSON.stringify(row)}`);

    // An element wider than the window cannot be framed whole, so the take fails instead of filming half a box.
    let refused = '';
    await frameOf(page, page.locator('#wide')).catch((e) => { refused = String(e.message); });
    check('wider than the viewport fails', /^FAIL frame /.test(refused), refused || 'no error');
  } finally {
    await browser.close();
  }
  return results.every(Boolean) ? 0 : 1;
}
