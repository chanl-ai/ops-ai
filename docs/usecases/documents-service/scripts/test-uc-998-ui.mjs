// uc-998 a workflow splits a packet into its notices and reads each one apart, ui layer:
// docs/usecases/documents-service/one-notice-of-a-packet-is.md. The builder of the team the stack seeds (the person the
// api layer signs in as) sets the page range of the notice workflow's Extract from file step in the editor, publishes it
// and the packet workflow (a Split a file step, then a Start workflow step per notice), starts the packet workflow on the
// generated loan packet from the editor's run form, and reads the run page: one run per notice, the routing sheet's held
// for a person (step 8). The team's viewer then reads the packet run and the held notice's run (step 9). The packet, its
// truth, the scripted model's answers and both definitions come from the same Python module the api and sdk layers use
// (packet_workflows.py), so the layers prove the same packet. The workflows are saved as versions first with every
// required setting, because a version with a failing check is refused; only the page range is left for the editor. The
// pictures under evidenceDir('998', 'screens') are the editor's Split a file and Pages sheets, the step picker with its
// Split a file entry, and the run pages of the builder and the member at 1440 and 390.
//
// The packet's team types are made as the api layer makes them: id and name the kind, one text field `<kind>_ref`,
// created (201) or already there (409). The ui stack seeds the demo's document types before the script starts, and
// `bank_statement` is among them with `account_holder` required and no `bank_statement_ref`, the field the scripted model
// reads a type by, so each statement would end "Not read". On the local stack a type already there is given a version
// holding only the `<kind>_ref` field. On a deployed host it is left as the api layer leaves it.
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { DOCUMENTS_PORT, ROOT, check, chromium, consoleSignIn, evidenceDir, finish, uiTarget, withUiStack } from '@ops-ai/usecase-runner/harness';
import { readStepSheet, until } from '../../lib/workflow_ui.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const T = uiTarget('builder', { email: 'j.richardson@harborpine.example', password: 'northfield-demo' });
// documents-service sits beside agents-service on the host the run's stack answers on.
const agentsAt = new URL(T.agents);
const documents = T.deployed ? T.agents.replace(/\/agents$/, '/documents') : `${agentsAt.protocol}//${agentsAt.hostname}:${DOCUMENTS_PORT}`;
const SHOTS = evidenceDir('998', 'screens');
const DONE = ['succeeded', 'failed', 'cancelled'];
// The End steps of the notice workflow a typed notice can finish on, and the one the routing sheet finishes on.
const READ_STATES = ['Read', 'Needs a look'];
const HELD_STATE = 'Held for a person';
// What each notice's run is started with; a notice the split has no type for may carry `type` null or leave it out, so
// its confidence and pages are what flag it.
const GIVEN = ['splitId', 'fileId', 'documentId', 'confidence', 'pages'];
/** A split's type for a notice, null for one it could not type (the model's own word for it is `unknown`). */
const kindOf = (type) => (type === undefined || type === null || type === 'unknown' ? null : type);

// The packet and the definitions, by the module the api layer imports; stdout carries one JSON document.
const packet = JSON.parse(
  execFileSync(
    'uv',
    ['run', '--quiet', 'python', '-c', `import base64, json, sys
sys.path.insert(0, sys.argv[1])
import packet_workflows as pw
built = pw.script('make_loan_packet').build(small=True, cover=True)
rules = pw.script('loan_packet_rules')
print(json.dumps({
    'pdf': base64.b64encode(built.pdf).decode(),
    'wanted': [[pw.kind_of(rules.TEAM_TYPE.get(d['type'], d['type'])), d['pages']] for d in built.truth['documents']],
    'answers': {str(k): v[1] for k, v in rules.read_answers().items()},
    'drift': rules.drift(),
    'child': pw.notice_workflow(),
    'parent': pw.packet_workflow(),
}))`, here],
    { cwd: join(ROOT, 'services/documents-service'), env: { ...process.env, PYTHONPATH: join(here, '../../lib') }, maxBuffer: 1 << 26 },
  ).toString().trim(),
);
const wanted = packet.wanted.map(([kind, [first, last]]) => ({ kind, pages: Array.from({ length: last - first + 1 }, (_, i) => first + i) }));
const heldCount = wanted.filter((w) => w.kind === null).length;

// Ids and names carry the run's prefix on a deployed host; the Start workflow step names the notice workflow by id.
const child = structuredClone(packet.child);
child.id = T.name('uc998_notice');
child.name = T.name('Read one notice (uc-998)', 'label');
const parent = structuredClone(packet.parent);
parent.id = T.name('uc998_packet');
parent.name = T.name('Split a packet (uc-998)', 'label');
parent.nodes.find((n) => n.id === 'open').parameters.workflow = child.id;
// The page range is what the person sets in the editor; every other setting arrives as the api layer saves it.
delete child.nodes.find((n) => n.id === 'read').parameters.pages;

const dir = mkdtempSync(join(tmpdir(), 'uc998-'));
// The upload carries the prefix too, so the cleanup finds it by name.
const PDF_NAME = T.deployed ? T.name('loan-packet.pdf', 'id').replace(/^(\w+)_/, '$1-') : 'loan-packet.pdf';
const PDF = join(dir, PDF_NAME);
writeFileSync(PDF, Buffer.from(packet.pdf, 'base64'));

async function step(name, body) {
  try {
    await body();
  } catch (e) {
    check(name, false, String(e).slice(0, 400));
  }
}

// The team's viewer, who reads as a member: the viewer of the team the stack seeds, or the viewer role account of a
// deployed host's roles team, whose names carry the run's prefix.
const member = uiTarget('viewer', { email: 'r.menon@harborpine.example', password: 'northfield-demo' });
// The team types this run created, which a deployed host has deleted again at the end as the api layer's scratch does.
const created = [];

const api = async (path, init = {}) => {
  const res = await fetch(`${T.agents}${path}`, { ...init, headers: await T.headers() });
  return { status: res.status, data: (await res.json().catch(() => ({}))).data };
};

/** Turns AI steps on for the acting team, as a builder may, and returns what the team had; the Split step needs them. */
async function aiSteps(on) {
  const listed = (await (await fetch(`${T.platform}/v1/policies/aiSteps`, { headers: await T.headers() })).json()).data?.value;
  const was = listed && typeof listed === 'object' ? Boolean(listed[T.team]) : Boolean(listed);
  if (was !== on) {
    const put = await fetch(`${T.platform}/v1/policies/aiSteps`, { method: 'PUT', headers: await T.headers(), body: JSON.stringify({ value: on }) });
    if (!put.ok) throw new Error(`setup: turning AI steps ${on ? 'on' : 'off'} answered ${put.status}`);
  }
  return was;
}

const childRowsOn = (on) => on.locator('[data-testid^="run-children-"][data-state]').evaluateAll((els) =>
  els.map((e) => ({ id: e.getAttribute('data-testid') ?? '', state: e.getAttribute('data-state') ?? '', href: e.querySelector('[data-testid$="-run"]')?.getAttribute('href') ?? '' })).filter((r) => /^run-children-\d+$/.test(r.id)),
);
const sidewaysOf = (on) => on.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const stepsOf = (on) => on.getByTestId('run-step').evaluateAll((els) => els.map((e) => e.getAttribute('data-node-id')));
const runIdOf = (row) => decodeURIComponent(row.href.split('/').pop() ?? '');

async function body(consoleUrl, stack) {
  const was = await aiSteps(true);
  const worker = await stack.startWorker();
  const browser = await chromium.launch();
  const errors = [];
  try {
    check('0 the scripted model has the rules the packet generates', packet.drift === null, packet.drift);
    // A team type for each kind of notice the packet holds, none for the routing sheet the split cannot type, made as
    // the api layer makes them: created (201) or already there (409).
    for (const kind of new Set(wanted.map((w) => w.kind).filter(Boolean))) {
      const fields = [{ key: `${kind}_ref`, type: 'text' }];
      const made = await fetch(`${documents}/v1/document-types`, { method: 'POST', headers: await T.headers(), body: JSON.stringify({ id: kind, name: kind, fields }) });
      if (made.status === 201) {
        created.push(kind);
      } else if (made.status !== 409) {
        throw new Error(`setup: the team type ${kind} answered ${made.status} ${(await made.text()).slice(0, 200)}`);
      } else if (!T.deployed) {
        // The stack's own seed holds the type with its demo fields. A version of only the `<kind>_ref` field, with no
        // templates or checks carried over, is what the scripted model reads a type by.
        const next = await fetch(`${documents}/v1/document-types/${encodeURIComponent(kind)}/versions`, { method: 'POST', headers: await T.headers(), body: JSON.stringify({ fields, templates: [], checks: [] }) });
        if (next.status !== 201) throw new Error(`setup: a version of the team type ${kind} answered ${next.status} ${(await next.text()).slice(0, 200)}`);
      }
    }
    for (const definition of [child, parent]) {
      const saved = await api('/v1/workflows/definitions', { method: 'POST', body: JSON.stringify({ definition }) });
      if (saved.status !== 201) throw new Error(`setup: saving ${definition.id} answered ${saved.status} ${JSON.stringify(saved.data).slice(0, 300)}`);
    }
    mkdirSync(SHOTS, { recursive: true });

    // The policy change refuses tokens issued before it, so the person signs in now.
    const page = await consoleSignIn(browser, consoleUrl, T.email, T.password, errors);
    page.setDefaultTimeout(60_000);
    // The editor sheets are photographed at the wide width; the run pages below walk both.
    await page.setViewportSize({ width: 1440, height: 1000 });
    const node = (id) => page.locator(`[data-testid="definition-node"][data-node-id="${id}"]`);
    const openEditor = async (id) => {
      await page.goto(`${consoleUrl}/workflows/definitions/${encodeURIComponent(id)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.locator('[data-testid="definition-node"]').first().waitFor({ timeout: 120_000 });
      // The canvas fits itself once its steps are measured; a double click before then is lost.
      await page.waitForFunction(() => document.querySelector('[data-testid="definition-node"]')?.getBoundingClientRect().width > 0, null, { timeout: 30_000 });
    };
    const closeSheet = async () => {
      await page.keyboard.press('Escape');
      await page.getByTestId('step-sheet').waitFor({ state: 'hidden', timeout: 10_000 }).catch(() => undefined);
    };
    const publish = async () => {
      await page.getByTestId('definition-publish').click();
      const note = page.getByLabel(/Note to the reviewer/);
      if (await note.count()) await note.fill('Reads one notice of a packet by its pages');
      await page.getByTestId('definition-publish-submit').click();
      await page.waitForFunction(() => document.querySelector('[data-testid="definition-stage"]')?.getAttribute('data-stage') === 'live', null, { timeout: 60_000 });
    };
    const stored = async (id) => (await api(`/v1/workflows/definitions/${encodeURIComponent(id)}`)).data;

    // Every check of the builder's journey is step 8 of the page, so the story that names it works only when each held.
    await step('8 the notice workflow takes its page range from the run, set in the editor, and goes live', async () => {
      await openEditor(child.id);
      await node('read').dblclick();
      // The Page numbers control is a mapping: a typed path is stored as the path and shown as its chip.
      await page.locator('[data-field="node-read-pages"]').fill('$.input.pages');
      await page.locator('[data-mapping="node-read-pages"]').getByTestId('field-chip').waitFor({ timeout: 10_000 });
      // The Pages sheet of Extract from file, with the run's page numbers set.
      await page.screenshot({ path: join(SHOTS, 'editor-pages-sheet-1440.png') });
      await closeSheet();
      // The editor saves itself; publishing before the copy holds the setting would publish without it.
      const copied = await until(async () => (await stored(child.id))?.workingCopy?.definition?.nodes?.find((n) => n.id === 'read')?.parameters?.pages === '$.input.pages', 30);
      await publish();
      const live = await stored(child.id);
      const read = live?.definition?.nodes?.find((n) => n.id === 'read')?.parameters;
      check('8 the notice workflow takes its page range from the run, set in the editor, and goes live', Boolean(copied) && live?.stage === 'live' && read?.pages === '$.input.pages', { copied, stage: live?.stage, pages: read?.pages });
    });

    await step('8 the packet workflow shows its Split step reading the run\'s file, and goes live', async () => {
      await openEditor(parent.id);
      await node('split').dblclick();
      const chip = await page.locator('[data-mapping="node-split-file"]').getByTestId('field-chip').waitFor({ timeout: 10_000 }).then(() => true, () => false);
      // The Split a file sheet, with its File field reading the run's file.
      await page.screenshot({ path: join(SHOTS, 'editor-split-sheet-1440.png') });
      await closeSheet();
      await publish();
      const live = await stored(parent.id);
      const split = live?.definition?.nodes?.find((n) => n.id === 'split');
      check('8 the packet workflow shows its Split step reading the run\'s file, and goes live', chip && live?.stage === 'live' && split?.type === 'ops.ai.split', { chip, stage: live?.stage, type: split?.type });
    });

    let runId = '';
    await step('8 the packet workflow starts from the editor on the uploaded packet', async () => {
      await page.getByTestId('definition-start-run').click();
      // Start a run: <name> for a trigger with a start form, Start a run of <name> before it.
      const form = page.getByRole('dialog', { name: /^Start a run(:| of)/ });
      await form.waitFor();
      await form.locator('input[type="file"]').first().setInputFiles(PDF);
      await form.getByText(PDF_NAME).first().waitFor({ timeout: 60_000 });
      // The name shows from the first moment ("Preparing", then "Uploading", then the malware scan), and Start run is not
      // held back meanwhile, so a click before the file is in the form's value starts the run without it. The row turns
      // ready only once the form holds the file.
      await form.locator('li[data-phase="ready"]', { hasText: PDF_NAME }).first().waitFor({ timeout: 60_000 });
      // The dialog opens on a test run; the notices' runs are the live ones.
      await form.locator('#definition-run-live').click();
      await form.getByTestId('definition-start-run-submit').click();
      await page.waitForURL(/\/build\/runs\/[^/?]+/, { timeout: 60_000 });
      runId = decodeURIComponent(new URL(page.url()).pathname.split('/').pop());
      check('8 the packet workflow starts from the editor on the uploaded packet', Boolean(runId), page.url());
    });

    // Only a wait: what the person sees is read from the run page below, never from these rows.
    // The notice runs' inputs are what each was started with; the run page shows the rows, not their input.
    const heads = await T.headers();
    let started = [];
    const settled = runId
      ? await until(async () => {
          const run = (await (await fetch(`${T.agents}/v1/runs/${encodeURIComponent(runId)}`, { headers: heads })).json()).data;
          if (!DONE.includes(run?.status)) return undefined;
          const listed = (await (await fetch(`${T.agents}/v1/runs?workflowId=${encodeURIComponent(child.id)}&pageSize=50`, { headers: heads })).json()).data?.data ?? [];
          if (listed.length < wanted.length || !listed.every((r) => DONE.includes(r.status))) return undefined;
          started = listed;
          return run;
        }, 300)
      : undefined;

    const runPage = `${consoleUrl}/workflows/runs/${encodeURIComponent(runId)}`;
    let rows = [];
    await step('8 the packet run shows one started run for each notice, the routing sheet held for a person', async () => {
      await page.goto(runPage, { waitUntil: 'domcontentloaded', timeout: 120_000 });
      await page.getByTestId('run-status').waitFor();
      await page.getByTestId('run-children-0').waitFor({ timeout: 60_000 }).catch(() => undefined);
      const status = (await page.getByTestId('run-status').innerText()).trim();
      const outcome = (await page.getByTestId('run-result').count()) ? await page.getByTestId('run-result').getAttribute('data-outcome') : null;
      const heading = await page.getByText(/Runs it started · \d+/).first().innerText().catch(() => '');
      rows = await childRowsOn(page);
      const held = rows.filter((r) => r.state === HELD_STATE);
      const strange = rows.filter((r) => r.state !== HELD_STATE && !READ_STATES.includes(r.state));
      await page.screenshot({ path: join(SHOTS, 'packet-run-1440.png'), fullPage: true });
      check(
        '8 the packet run shows one started run for each notice, the routing sheet held for a person',
        Boolean(settled) && /succeeded/i.test(status) && outcome === 'started' && heading.includes(`· ${wanted.length}`) && rows.length === wanted.length && held.length === heldCount && strange.length === 0,
        { status, outcome, heading, rows: rows.map((r) => r.state), want: wanted.length, held: heldCount },
      );
    });

    await step('8 each notice\'s run was given its own pages and type, a typed one read those pages, and the held one ran no read step', async () => {
      const wrong = [];
      const heldSteps = [];
      for (const row of rows) {
        const id = runIdOf(row);
        const given = started.find((r) => r.id === id)?.input ?? {};
        const own = wanted.find((w) => w.pages[0] === given.pages?.[0]);
        const asked = Boolean(own) && GIVEN.every((k) => k in given) && JSON.stringify(given.pages) === JSON.stringify(own.pages) && kindOf(given.type) === own.kind && (row.state === HELD_STATE) === (own.kind === null);
        if (!asked) {
          wrong.push({ state: row.state, given });
          continue;
        }
        await page.goto(`${consoleUrl}/workflows/runs/${encodeURIComponent(id)}`, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('run-status').waitFor();
        await page.getByTestId('run-step').first().waitFor({ timeout: 30_000 });
        const ran = await stepsOf(page);
        if (own.kind === null) {
          heldSteps.push(ran);
          continue;
        }
        const said = (await readStepSheet(page, 'read')).output;
        const value = ((said?.fields ?? {})[`${own.kind}_ref`] ?? {}).value;
        const want = packet.answers[String(own.pages[0])];
        if (JSON.stringify(said?.pagesRead) !== JSON.stringify(own.pages) || value !== want) wrong.push({ state: row.state, pagesRead: said?.pagesRead, value, want });
      }
      check(
        '8 each notice\'s run was given its own pages and type, a typed one read those pages, and the held one ran no read step',
        rows.length === wanted.length && started.length === wanted.length && wrong.length === 0 && heldSteps.length === heldCount && heldSteps.every((ran) => ran.includes('person') && !ran.includes('read')),
        { wrong: wrong.slice(0, 3), held: heldSteps },
      );
    });

    await step('8 the packet run reads at 1440 and 390 without scrolling sideways', async () => {
      const seen = [];
      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        await page.setViewportSize({ width, height });
        await page.goto(runPage, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await page.getByTestId('run-children-0').waitFor({ timeout: 60_000 });
        const sideways = await sidewaysOf(page);
        await page.screenshot({ path: join(SHOTS, `packet-run-${width}.png`), fullPage: true });
        seen.push({ width, sideways, rows: (await childRowsOn(page)).length });
      }
      check('8 the packet run reads at 1440 and 390 without scrolling sideways', seen.every((s) => s.sideways <= 0 && s.rows === wanted.length), seen);
    });

    // The picker is checked on a scratch draft of its own, after the run has been read, so a picker that fails cannot hold
    // back the packet workflow or its run. The draft is never published; the prefix sweep removes it on a deployed host
    // and a local stack is discarded whole.
    await step('8 the step picker offers Split a file, and the step it adds has a File field', async () => {
      const scratch = structuredClone(child);
      scratch.id = T.name('uc998_picker');
      scratch.name = T.name('Step picker (uc-998)', 'label');
      const saved = await api('/v1/workflows/definitions', { method: 'POST', body: JSON.stringify({ definition: scratch }) });
      if (saved.status !== 201) throw new Error(`setup: saving ${scratch.id} answered ${saved.status} ${JSON.stringify(saved.data).slice(0, 300)}`);
      await page.setViewportSize({ width: 1440, height: 1000 });
      await openEditor(scratch.id);
      const nodeIds = () => page.getByTestId('definition-node').evaluateAll((els) => els.map((e) => e.getAttribute('data-node-id') ?? ''));
      const before = await nodeIds();
      await page.getByTestId('definition-add-step').click();
      const entry = page.getByTestId('definition-palette-group').locator('[data-type="ops.ai.split"]').first();
      const offered = await entry.waitFor({ timeout: 10_000 }).then(() => true, () => false);
      const label = offered ? (await entry.locator('span.font-medium').first().innerText()).trim() : '';
      if (offered) {
        // The picture is taken with the picker open and the entry in view, before the click closes it.
        await entry.scrollIntoViewIfNeeded();
        await page.screenshot({ path: join(SHOTS, 'step-picker-split-1440.png') });
        await entry.click();
      }
      const form = page.getByTestId('node-settings-form').first();
      await form.waitFor({ timeout: 10_000 });
      const file = await form.locator('[data-mapping$="-file"]').count();
      const named = await form.getByText('File', { exact: true }).count();
      // The click drops one new step on the canvas, and it is a Split a file step.
      const added = (await nodeIds()).filter((id) => !before.includes(id));
      const onCanvas = added.length === 1 ? await page.locator(`[data-testid="definition-node"][data-node-id="${added[0]}"]`).getByText('Split a file', { exact: true }).count() : 0;
      check('8 the step picker offers Split a file, and the step it adds has a File field', offered && label === 'Split a file' && added.length === 1 && onCanvas > 0 && file > 0 && named > 0, { offered, label, added, onCanvas, file, named });
      await page.getByTestId('definition-node-delete').click().catch(() => undefined);
    });

    // A viewer is the least a team member can be and still read its work, so a page that opens for one opens for the
    // reviewers and builders above it.
    await step('9 a member of the team reads the packet run and the held notice\'s run at 1440 and 390, the rows the builder saw, without scrolling sideways', async () => {
      const them = await consoleSignIn(browser, consoleUrl, member.email, member.password, errors);
      them.setDefaultTimeout(60_000);
      const heldRow = rows.find((r) => r.state === HELD_STATE);
      const heldPage = heldRow ? `${consoleUrl}/workflows/runs/${encodeURIComponent(runIdOf(heldRow))}` : '';
      const seen = [];
      for (const [width, height] of [[1440, 1000], [390, 844]]) {
        await them.setViewportSize({ width, height });
        await them.goto(runPage, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await them.getByTestId('run-children-0').waitFor({ timeout: 60_000 });
        const states = (await childRowsOn(them)).map((r) => r.state);
        const packetSideways = await sidewaysOf(them);
        await them.screenshot({ path: join(SHOTS, `member-packet-run-${width}.png`), fullPage: true });
        await them.goto(heldPage, { waitUntil: 'domcontentloaded', timeout: 120_000 });
        await them.getByTestId('run-step').first().waitFor({ timeout: 30_000 });
        const ran = await stepsOf(them);
        const heldSideways = await sidewaysOf(them);
        await them.screenshot({ path: join(SHOTS, `member-held-run-${width}.png`), fullPage: true });
        seen.push({ width, states, ran, packetSideways, heldSideways });
      }
      const builderSaw = JSON.stringify(rows.map((r) => r.state));
      check(
        '9 a member of the team reads the packet run and the held notice\'s run at 1440 and 390, the rows the builder saw, without scrolling sideways',
        rows.length === wanted.length && Boolean(heldRow) && seen.every((s) => JSON.stringify(s.states) === builderSaw && s.ran.includes('person') && !s.ran.includes('read') && s.packetSideways <= 0 && s.heldSideways <= 0),
        { builderSaw: rows.map((r) => r.state), seen },
      );
    });
    check('no page errors', errors.length === 0, errors.slice(0, 3));
  } finally {
    await browser.close();
    await worker.stop();
    await aiSteps(was).catch(() => undefined);
  }
}

try {
  await withUiStack(body, { platform: true, demo: true });
} finally {
  // Runs whether the checks passed or not: deletes the prefix's workflows and file, or archives a workflow that has run.
  T.cleanUp();
  // A type's id cannot carry the prefix, so the sweep leaves the ones this run made; a local stack is discarded whole.
  // A delete is refused while a workflow reads the type (an archived one may still), and a type left is found again as
  // already there, so a refusal is not a failure.
  if (T.deployed) {
    for (const kind of created) {
      try {
        await fetch(`${documents}/v1/document-types/${encodeURIComponent(kind)}`, { method: 'DELETE', headers: await T.headers() });
      } catch {
        // Left for the next run to find.
      }
    }
  }
}
finish();
