// `node scripts/videos/record.mjs --self-test`: plants the two ways an outline goes wrong on a page it builds, and
// checks the overlay frames the first whole and refuses the second; then plants what a viewer trips on (a raw id, a
// placeholder, off-screen or clipped text, a red error) and checks the probes name each and nothing on a clean page.
// Never reaches the stack.
import { chromium } from '@ops-ai/usecase-runner/harness';

import { frameOf } from './overlay.mjs';
import { feedbackVisible, pageFindings } from './probes.mjs';

const VIEWPORT = { width: 800, height: 500 };
const PAGE = `<style>body{margin:0;font:16px sans-serif}ul{list-style:none;margin:0;padding:0}
li{height:100px;border:1px solid #888;box-sizing:border-box}#wide{width:1200px;height:40px;background:#ccc}</style>
<div style="height:440px">above the fold</div>
<ul><li id="clip"><span id="inner">Wealth Advisory Guide</span></li></ul>
<div style="height:900px"></div>
<div id="wide">wider than the window</div>`;

const TROUBLED = `<style>body{margin:0;font:16px sans-serif}
#cut,#dots{width:80px;overflow:hidden;white-space:nowrap}#dots{text-overflow:ellipsis}
#away{position:absolute;left:900px;top:10px}#red{color:rgb(220,38,38)}</style>
<p>Saved agent ag_58057dc53f31 for usr_0123456789ab.</p><p>Call [phone] back.</p>
<div id="cut">A very long label that does not fit</div><div id="dots">Another long label that does not fit</div>
<span id="away">Text past the edge</span><p id="red">Error: could not save the agent</p>`;
const CLEAN = `<style>body{margin:0;font:16px sans-serif}.scroll{width:200px;overflow:auto}.badge{color:rgb(220,38,38)}</style>
<h1>Client Meeting Prep</h1><p>Error handling guide, in plain black text.</p><p class="badge">Draft</p>
<div class="scroll"><span>short</span></div><div role="alert">Heads up: the draft is only visible to you.</div><button>Publish</button>`;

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

    // Each thing a viewer trips on is planted once, and the probes must name every one.
    // The overlay checks above leave the window scrolled, and setContent keeps that offset.
    await page.setContent(TROUBLED);
    await page.evaluate(() => scrollTo(0, 0));
    const found = await pageFindings(page);
    const has = (kind, re) => found.some((f) => f.kind === kind && re.test(f.what));
    const wanted = [
      ['privacy', /ag_58057dc53f31/],
      ['privacy', /usr_0123456789ab/],
      ['privacy', /\[phone\]/],
      ['UX', /off the screen edge: Text past the edge/],
      ['UX', /clipped with no ellipsis: A very long label/],
      ['UX', /cut off with an ellipsis: Another long label/],
      ['bug', /red error is on screen: Error: could not save/],
    ];
    const missed = wanted.filter(([kind, re]) => !has(kind, re)).map(([kind, re]) => `${kind} ${re}`);
    check('probes report a raw id, a placeholder, off-screen text, a clipped line and a red error', missed.length === 0, `missed ${missed.join('; ')} in ${JSON.stringify(found)}`);

    // Ordinary text, an error word in black, red without an error word, a scroller that fits and a notice alert are not findings.
    await page.setContent(CLEAN);
    await page.evaluate(() => scrollTo(0, 0));
    const noise = await pageFindings(page);
    check('probes report nothing on a clean page', noise.length === 0, JSON.stringify(noise));

    await page.setContent('<div class="animate-spin" style="width:20px;height:20px;border:2px solid #888"></div>');
    const spinning = await feedbackVisible(page);
    await page.setContent('<p>Calendar and Mail</p><button aria-label="Stop">Stop</button>');
    const stoppable = await feedbackVisible(page);
    await page.setContent('<p>Your brief is ready.</p><button aria-label="Send">Send</button>');
    const idle = await feedbackVisible(page);
    check(
      'a spinner counts as progress and a plain page does not',
      spinning === true && stoppable === true && idle === false,
      `spinner ${spinning}, stop button ${stoppable}, plain page ${idle}`,
    );
  } finally {
    await browser.close();
  }
  return results.every(Boolean) ? 0 : 1;
}
