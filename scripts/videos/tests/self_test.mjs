// The recorder's own check, run by `node scripts/videos/record.mjs --self-test` or `make video-self-test`: plants the two
// ways an outline goes wrong on a page built here and fails unless the outline refuses each one and the probes report each.
//   wide: the element is wider than the window, so it cannot be outlined whole (overlay.planFrame, "does not fit")
//   cut:  the element sits past the window edge and scrolling cannot bring it in (planFrame, "still cut off")
// A control page with a caption and an element that fits proves the probes are silent on a good take, so a probe that
// reported everything would fail here too.

const SIZE = { width: 1440, height: 900 };

const page = (body) => `<!doctype html><meta charset="utf-8"><body style="margin:0;font:16px sans-serif">${body}</body>`;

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

export async function selfTest() {
  const [{ chromium }, { frameOf, showCaption }, { pageFindings }] = await Promise.all([
    import('@ops-ai/usecase-runner/harness'),
    import('../overlay.mjs'),
    import('../probes.mjs'),
  ]);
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
  } catch (e) {
    expect(false, `the page could not be built or read: ${String(e?.message ?? e).split('\n')[0]}`);
  } finally {
    await browser?.close().catch(() => {});
  }
  console.log(failures.length ? `self-test: ${failures.length} failed` : 'self-test: both plants refused and reported, control quiet');
  return failures.length ? 1 : 0;
}
