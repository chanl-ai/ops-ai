// uc-1016 a builder opens every step type in the workflow editor and reads only plain words, ui layer:
// docs/usecases/agents-service/a-builder-opens-every-step-type.md, steps 20 to 22. One workflow holds one step of every installed type; James opens
// each with every list open and presses every Fix. Platform sign-in and the console. No model is called and nothing runs.
import fs from 'node:fs';
import path from 'node:path';

import { check, chromium, evidenceDir, finish, withUiStack } from '@ops-ai/usecase-runner/harness';
import { node, openEditor, refund, sheetText, shotsTo, signIn, wire } from '../../lib/step_sheet.mjs';
import { JAMES, agents, as, saveAndPublish } from '../../lib/workflow_ui.mjs';

const TAG = Math.random().toString(36).slice(2, 6);
const SHOTS = evidenceDir('uc-1016');
fs.mkdirSync(SHOTS, { recursive: true });
const shot = shotsTo(SHOTS);

// The sheet without the fields of other steps (What it receives, What it gives): those are data names, not the sheet's words.
const wordsOf = (page) =>
  page.evaluate(() => {
    const sheet = document.querySelector('[data-testid="step-sheet"]');
    const hidden = ['step-receives', 'step-what-it-gives'].map((id) => sheet.querySelector(`[data-testid="${id}"]`)).filter(Boolean);
    hidden.forEach((el) => { el.style.display = 'none'; });
    const text = sheet.innerText.replace(/\s+/g, ' ');
    hidden.forEach((el) => { el.style.display = ''; });
    return text;
  });
// Every kind of code word the sheet and its open lists must never show: type ids, paths, port words, schema words,
// backticks, operator codes, snake_case and camelCase names, an `[object Object]` and the scan's own step ids.
const CODE_WORDS = [
  /\bops\.[a-z]/i, /\$\./, /\bports?\b/i, /json/i, /\bschemas?\b/i, /`/, /\b(?:Eq|Ne|Gt|Gte|Lt|Lte)\b/, /\b(?:eq|ne|gt|gte|lt|lte)\b/,
  /\b[a-z]+_[a-z]+\b/, /\b[a-z]+[A-Z][a-zA-Z]+\b/, /\[object Object\]/, /zz\d\d/i, /\bnodes?\b/i, /\bnull\b/i, /\bpayloads?\b/i,
  /\{id, version\}/, /\bUTC\b/, /\btokens?\b/i, /\bchild(?:ren)?\b/i, /\bkeys?\b/i, /\b[a-z]+\([^)]*\)/, /\bregistry\b/i, /\bgateway\b/i,
  /does not match|is not valid|is not one of|is a required property|should not|\(\d+\.\w+\)/i,
];
// A list of choices must also show no id of an agent or another record (lowercase words joined by a hyphen).
const LIST_WORDS = [...CODE_WORDS, /\b[a-z]{3,}-[a-z]{3,}\b/];
const codeIn = (t, words = CODE_WORDS) => words.map((re) => re.exec(t)).filter(Boolean).map((m) => `${m[0]} in "${t.slice(Math.max(0, m.index - 40), m.index + 40)}"`);

await withUiStack(
  async (consoleUrl) => {
    const H = await as(JAMES);
    // E holds one step of every installed type, so the lists of every type can be opened. The tool step and the review
    // carry names, the rest the type's own name.
    const E = `uc1016_all_${TAG}`;
    const e = await saveAndPublish(H, refund(E));
    const ev = (await (await fetch(`${agents}/v1/workflows/definitions/${E}`, { headers: H })).json()).data;
    const installed = (await (await fetch(`${agents}/v1/workflows/node-types`, { headers: H })).json()).data;
    const newest = [...new Map(installed.sort((x, y) => x.version - y.version).map((t) => [t.id, t])).values()].sort((x, y) => x.group.localeCompare(y.group) || x.id.localeCompare(y.id));
    const NAMED = { 'ops.action.tool': 'Pay the refund', 'ops.flow.humanReview': 'Check the refund', 'ops.ai.classify': 'Sort the mail', 'ops.data.match': 'Match payers', 'ops.ai.extract': 'Read the invoice', 'ops.flow.if': 'Check the amount' };
    // A value for a setting, from its schema: the first listed choice, one entry of a list, the required fields of an object.
    const sample = (sc) => {
      if (!sc || typeof sc !== 'object') return 'sample';
      const titled = (sc.oneOf ?? []).find((o) => o.const !== undefined);
      if (titled) return titled.const;
      if (sc.enum) return sc.enum[0];
      if (sc.anyOf) return sample(sc.anyOf[0]);
      if (sc.type === 'string') return sc.format === 'file' ? '$.input.amount' : 'sample';
      if (sc.type === 'number' || sc.type === 'integer') return Math.max(1, sc.minimum ?? 1);
      if (sc.type === 'boolean') return true;
      if (sc.type === 'array') return [sample(sc.items)];
      if (sc.type === 'object') return Object.fromEntries((sc.required ?? []).map((k) => [k, sample(sc.properties?.[k])]));
      return 'sample';
    };
    const filled = (t) => {
      const props = t.parameters.properties ?? {};
      const need = [...(t.parameters.required ?? [])];
      if (t.parameters.anyOf?.every((o) => o.required)) need.push(...t.parameters.anyOf[0].required);
      return Object.fromEntries(need.map((k) => [k, sample(props[k])]));
    };
    // Settings a person might mistype, to read what Problems say about them.
    const MISTYPED = {
      'ops.ai.classify': { categories: [{ name: 'otherwise' }, { name: 'billing' }] },
      'ops.data.match': { item: '$.input.amount', candidates: '$.input.amount', all: [{ left: '$.input.amount', op: 'equals', right: 'amount' }] },
      'ops.ai.extract': { file: '$.input.amount', read: '$.input.read', fields: [{ key: 'Bad Key', type: 'text' }] },
      // A tool the saved copy names that the list does not offer (a platform tool a system workflow uses).
      'ops.action.tool': { operation: 'apply_tool_access' },
      'ops.flow.if': { conditions: [{ left: 1, op: 'big' }] },
    };
    const every = refund(E);
    every.nodes = newest.map((t, i) => ({ ...node(`zz${String(i).padStart(2, '0')}`, t.id, NAMED[t.id], { ...filled(t), ...MISTYPED[t.id] }), typeVersion: t.version, position: { x: (i % 6) * 320, y: Math.floor(i / 6) * 200 } }));
    // One chain from the Request trigger through every step to End, each by its first way out, so every step has a step
    // before it and the field picker has something to list. The other triggers stand alone.
    const chain = every.nodes.filter((n) => n.type !== 'ops.trigger.request' && !n.type.startsWith('ops.trigger.') && n.type !== 'ops.flow.end');
    const order = [every.nodes.find((n) => n.type === 'ops.trigger.request'), ...chain, every.nodes.find((n) => n.type === 'ops.flow.end')];
    const firstOut = (n) => {
      const t = newest.find((x) => x.id === n.type);
      const list = t.outputsFrom ? n.parameters[t.outputsFrom] : undefined;
      if (Array.isArray(list) && list.length) return typeof list[0] === 'string' ? list[0] : list[0].name;
      return t.outputs[0]?.name ?? t.extraOutputs?.[0] ?? 'out';
    };
    every.connections = order.slice(0, -1).map((n, i) => wire(n.id, firstOut(n), order[i + 1].id));
    const putAll = await fetch(`${agents}/v1/workflows/definitions/${E}/working-copy`, { method: 'PUT', headers: H, body: JSON.stringify({ definition: every, baseVersion: ev.saveBase.version, baseDigest: ev.saveBase.digest }) });
    if (!e.live || !putAll.ok) throw new Error(`setup: E ${e.live} ${putAll.status}`);

    const browser = await chromium.launch();
    try {
      const page = await signIn(browser, consoleUrl, JAMES);
      const errors = [];
      page.on('pageerror', (e) => errors.push(e.message));

      // 20. Every installed step type, opened one after the other with every list open: no code word anywhere.
      // The checks the editor shows come with the working copy (a save) or with a validation; the newest says which
      // setting each problem is about.
      let checksNow = [];
      page.on('response', async (r) => {
        if (!r.url().includes('/definitions/')) return;
        const body = await r.json().catch(() => undefined);
        const got = body?.data?.checks ?? body?.data?.workingCopy?.checks;
        if (Array.isArray(got) && (r.url().includes(E) || r.url().includes('/validate'))) checksNow = got;
      });
      await openEditor(page, consoleUrl, E);
      // Thirty-odd steps do not fit the canvas at a readable size, so each opens by a click event rather than a pointer.
      await page.locator('[data-testid="definition-node"][data-node-id="zz00"]').dispatchEvent('click');
      await page.getByTestId('step-sheet-body').waitFor({ timeout: 30_000 });
      const seen = [];
      const lists = {};
      const badFix = [];
      const problemsOf = {};

      // A control a step lacks must not hold the scan for the default half minute. One the scan has counted is there,
      // so opening it waits for what it opens, however slow the machine.
      page.setDefaultTimeout(4000);
      const there = { timeout: 30_000 };
      for (let i = 0; i < newest.length; i += 1) {
        const t = newest[i];
        const sheet = page.getByTestId('step-sheet');
        // Learn more, then one more row in every list the settings offer, then each list and the field picker.
        await sheet.getByTestId('step-how-it-works-open').click().catch(() => undefined);
        for (let round = 0; round < 2; round += 1) {
          const adds = sheet.getByTestId('step-settings').getByRole('button', { name: /^Add/ });
          // The count is taken once: a new row brings its own Add button, so reading it again never ends.
          const before = await adds.count();
          for (let k = 0; k < before; k += 1) await adds.nth(k).click().catch(() => undefined);
        }
        // The editor checks the draft a moment after each change.
        await page.waitForTimeout(1500);
        const found = [await wordsOf(page)];
        const names = await sheet.getByRole('combobox').count();
        for (let k = 0; k < names; k += 1) {
          const box = sheet.getByRole('combobox').nth(k);
          await box.scrollIntoViewIfNeeded().catch(() => undefined);
          // Read before opening: an open list hides the rest of the page from the accessibility tree.
          const field = (await box.getAttribute('data-field')) ?? '';
          // What the control shows before it opens is read like any option: a saved value reads in words too.
          const selected = ((await box.innerText().catch(() => '')) || '').replace(/\s+/g, ' ').trim();
          const shownWords = codeIn(selected, LIST_WORDS);
          if (shownWords.length) seen.push({ type: t.id, hits: shownWords.map((w) => `selected value of ${field || k}: ${w}`).slice(0, 3) });
          await box.click(there);
          const list = page.getByRole('listbox');
          // Open means a choice is shown: a searched list loads its choices after it opens. The rest of a list that
          // starts with a fixed first row follow it a moment later.
          await list.getByRole('option').first().waitFor(there).catch(() => undefined);
          await page.waitForTimeout(600);
          const opened = await list.isVisible().catch(() => false);
          const options = (await list.getByRole('option').allInnerTexts().catch(() => [])).map((o) => o.replace(/\s+/g, ' ').trim());
          if (!opened || options.length === 0) seen.push({ type: t.id, hits: [`a list did not open or came back empty: ${field || k}`] });
          const words = codeIn(options.join(' | '), LIST_WORDS);
          if (words.length) seen.push({ type: t.id, hits: words.slice(0, 3).map((w) => `option of ${field || k}: ${w}`) });
          // Two entries a person cannot tell apart are no choice.
          const twins = options.filter((o, n) => options.indexOf(o) !== n);
          if (twins.length) seen.push({ type: t.id, hits: [`identical options in ${field || k}: ${[...new Set(twins)].slice(0, 3).join(' | ')}`] });
          lists[`${t.id}:${field.split('-').pop() || k}`] = options;
          found.push(options.join(' | '));
          await page.keyboard.press('Escape');
          await list.waitFor({ state: 'hidden', ...there }).catch(() => undefined);
        }
        const opener = sheet.getByTestId('field-picker-open').first();
        if (await opener.isVisible().catch(() => false)) {
          await opener.click(there);
          await page.getByTestId('field-picker').waitFor(there).catch(() => undefined);
          // The picker lists other steps' names and field names, which are data; only code words are scanned there.
          const pickerText = (await page.getByTestId('field-picker').innerText().catch(() => '')).replace(/\s+/g, ' ');
          const pickerHits = codeIn(pickerText, [CODE_WORDS[0], CODE_WORDS[1], /zz\d\d/i, /\[object Object\]/]);
          if (pickerHits.length) seen.push({ type: t.id, hits: pickerHits });
          await opener.click(there);
        }
        const hits = codeIn(found.join(' || '));
        if (hits.length) seen.push({ type: t.id, hits: hits.slice(0, 4) });
        // Every Fix lands on a field of the step, never on Name.
        const problemTexts = (await sheet.getByTestId('step-sheet-errors').locator('li').allInnerTexts().catch(() => [])).map((x) => x.replace(/\s+/g, ' '));
        const codeInProblems = codeIn(problemTexts.join(' || '));
        if (codeInProblems.length) seen.push({ type: t.id, problems: codeInProblems.slice(0, 3) });
        problemsOf[t.id] = problemTexts;
        for (let k = 0; k < problemTexts.length; k += 1) {
          const text = problemTexts[k].replace(/\s*Fix$/, '');
          const check = checksNow.find((c) => c.node === `zz${String(i).padStart(2, '0')}` && c.message === text);
          const fix = sheet.getByTestId('step-sheet-errors').locator('li').nth(k).getByTestId('step-problem-fix');
          const hasFix = (await fix.count()) > 0;
          if (!check) { badFix.push({ type: t.id, problem: text, why: 'no matching check from the editor' }); continue; }
          // A problem about a setting offers Fix and Fix reaches that setting; one about no setting offers none.
          if (!check.field) { if (hasFix) badFix.push({ type: t.id, problem: text, why: 'Fix offered for a problem with no setting' }); continue; }
          if (!hasFix) { badFix.push({ type: t.id, problem: text, why: `no Fix for the setting ${check.field}` }); continue; }
          await fix.click(there).catch(() => undefined);
          await page.waitForTimeout(400);
          const want = `node-${check.node}-${check.field}`;
          const landed = await page.evaluate((w) => {
            const el = document.activeElement;
            return !!el && (el.id.startsWith(w) || (el.getAttribute('data-field') ?? '').startsWith(w) || !!el.closest(`[data-mapping^="${w}"], [data-testid^="${w}-rows"], [data-testid="step-settings"] [id^="${w}"]`));
          }, want);
          if (!landed) badFix.push({ type: t.id, problem: text, why: `Fix did not reach ${want}` });
        }
        // The next step opens by its own click: forty steps are not all on screen at a readable size.
        if (i < newest.length - 1) await (page.locator(`[data-testid="definition-node"][data-node-id="zz${String(i + 1).padStart(2, '0')}"]`).dispatchEvent('click'));
        await page.waitForTimeout(250);
      }
      page.setDefaultTimeout(30_000);
      await shot(page, 'every-type-last-1440.png');
      fs.writeFileSync(path.join(SHOTS, 'every-type-lists.json'), JSON.stringify({ lists, seen, badFix }, null, 2));
      check(`20 every one of ${newest.length} step types opened with every list open shows no type id, path, port, schema, operator code or snake_case word`, seen.length === 0, seen.slice(0, 12));
      check('20b every problem about a setting offers Fix and Fix reaches that setting, and a problem about no setting offers none', badFix.length === 0, badFix.slice(0, 6));

      // 20c. Mistyped settings read as one plain problem each that names the step and the setting.
      const MIS = { 'ops.ai.classify': ['Sort the mail', 'Categories'], 'ops.data.match': ['Match payers', 'Record field'], 'ops.ai.extract': ['Read the invoice', 'Fields'], 'ops.flow.if': ['Check the amount', 'Is'] };
      const mis = Object.entries(MIS).map(([type, [step, setting]]) => {
        const all = problemsOf[type] ?? [];
        const about = all.filter((x) => x.includes(setting));
        // One problem per wrong value, each naming the step; a wrong choice reads as one problem, not two.
        const choice = type === 'ops.flow.if' ? all.filter((x) => /must be one of|accepts/.test(x)).length === 1 : true;
        return { type, step, setting, about, ok: about.length >= 1 && choice && about.every((x) => x.includes(step) && codeIn(x).length === 0) };
      });
      check('20c a mistyped category, rule field, field key or choice reads as one plain problem naming the step and the setting', mis.every((m) => m.ok), mis.filter((m) => !m.ok));

      // 21. The lists offer plain words and only what fits: Approves lists tool steps by name, Approved by lists
      // reviews, the operator list reads in words.
      const only = (key) => Object.entries(lists).find(([k]) => k === key)?.[1] ?? [];
      const approves = only('ops.flow.humanReview:approves');
      const approvedBy = only('ops.action.tool:approvedBy');
      const operators = Object.entries(lists).filter(([k]) => k.startsWith('ops.flow.if:')).flatMap(([, v]) => v).join(' | ');
      check('21 Approves offers only the tool step by its name, Approved by only the review, and an If condition offers its operators in words',
        approves.length === 2 && approves[1].startsWith('Pay the refund') && approvedBy.length === 2 && approvedBy[1].startsWith('Check the refund') && /Equal to/.test(operators) && !/\bEq\b/.test(operators), { approves, approvedBy, operators });

      // 22. Friction: the review says it waits, Classify categories carry no review wording.
      const openFar = async (type) => {
        await page.locator(`[data-testid="definition-node"][data-node-id="zz${String(newest.findIndex((t) => t.id === type)).padStart(2, '0')}"]`).dispatchEvent('click');
        await page.waitForTimeout(500);
      };
      await openFar('ops.flow.humanReview');
      const reviewText = await sheetText(page);
      await openFar('ops.ai.classify');
      const classifyText = await sheetText(page);
      check('22 the review does not say it gives up after seconds or tries once, and Classify categories offer no Authorises choice',
        !/Gives up after \d+ seconds/.test(reviewText) && !/It tries once/.test(reviewText) && !/Authorises/.test(classifyText), { review: reviewText.slice(reviewText.indexOf('When it fails'), reviewText.indexOf('When it fails') + 300), classify: /Authorises[^|]*/.exec(classifyText)?.[0] });
      if (errors.length) console.log('page errors', errors.slice(0, 3));
    } finally {
      await browser.close();
    }
  },
  // tools-service with the gateway serves the Call a tool operations and the app picker the sheet lists.
  { platform: true, tools: { gateway: true } },
);
finish();
