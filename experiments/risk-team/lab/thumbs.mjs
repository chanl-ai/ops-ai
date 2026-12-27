// Redraws the card thumbnails in lab/assets/thumbs/ from a running lab.
// Usage: OPS_RISK_LAB_USER=... OPS_RISK_LAB_KEY=... CHROMIUM_PATH=... node experiments/risk-team/lab/thumbs.mjs [http://127.0.0.1:8790]
import { readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const here = dirname(fileURLToPath(import.meta.url));
const { chromium } = createRequire(join(here, "..", "package.json"))("playwright-core");
const base = process.argv[2] || "http://127.0.0.1:8790";
const out = join(here, "assets", "thumbs");
const shots = {
  screens: "/risk-lab/screens/overview.html",
  prototype: "/risk-lab/prototype/",
  deck: "/risk-lab/deck/slide/" + "SLIDE1",
  generate: "/risk-lab/generate",
  "split-view": "/risk-lab/split-view/document.html",
  "bake-off": "/risk-lab/reading-bake-off/",
  documents: "/risk-lab/plans/documents-and-files/",
};
for (const f of readdirSync(join(here, "..", "pages", "screens"))) {
  if (f.endsWith(".html") && f !== "index.html") shots[`screen-${f.replace(".html", "")}`] = `/risk-lab/screens/${f}`;
}
const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
const httpCredentials = { username: process.env.OPS_RISK_LAB_USER, password: process.env.OPS_RISK_LAB_KEY };
const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 0.5, httpCredentials });
const page = await context.newPage();
const order = await (await page.request.get(`${base}/risk-lab/deck-files/deck.json`)).json();
shots.deck = `/risk-lab/deck/slide/${order.order[0]}`;
for (const [name, path] of Object.entries(shots)) {
  const r = await page.goto(base + path, { waitUntil: "networkidle", timeout: 30000 }).catch(() => null);
  if (!r || r.status() !== 200) { console.log(`skip ${name}: ${r ? r.status() : "no response"}`); continue; }
  await page.waitForTimeout(300);
  await page.screenshot({ path: join(out, `${name}.jpg`), type: "jpeg", quality: 70 });
}
console.log(`thumbs: ${Object.keys(shots).length}`);
await browser.close();
