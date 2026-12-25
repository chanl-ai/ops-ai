// One test per way a page could be reported wrongly: a step that failed shown as passed or at the wrong line, a later
// step run on a broken state, an open gap ignored, or a use case without a page losing its script.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { cliProgram, parsePage, pythonProgram, renamed, runPage, stepVerdicts, typescriptProgram } from './page.ts';
import { parseRegistry } from './registry.ts';
import { parseChecks, verdict } from './report.ts';
import { resolveScript } from './resolve.ts';

const fence = '```';
const PAGE = `# Push knowledge

| Use case | |
|---|---|
| Id | \`uc-900\` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The owner | Builder | the \`builder\` profile |

## The file

${fence}yaml title="source.yaml"
name: handbook
${fence}

## Before you start

${fence}python tab="Python" tab-group="language"
total = 1
${fence}

${fence}ts tab="TypeScript"
import assert from 'node:assert/strict';
let total = 1;
${fence}

${fence}bash tab="CLI"
TOTAL=1
${fence}

## Steps

### 1. Adds one

${fence}python tab="Python" tab-group="language"
total += 1
assert total == 2
${fence}

${fence}ts tab="TypeScript"
total += 1;
assert.equal(total, 2);
${fence}

${fence}bash tab="CLI"
TOTAL=$((TOTAL + 1))
test "$TOTAL" = 2
${fence}

### 2. Expects the wrong total

${fence}python tab="Python" tab-group="language"
total += 1
assert total == 99
${fence}

${fence}ts tab="TypeScript"
total += 1;
assert.equal(total, 99);
${fence}

${fence}bash tab="CLI"
TOTAL=$((TOTAL + 1))
test "$TOTAL" = 99
${fence}

### 3. Never reached

${fence}python tab="Python" tab-group="language"
print("PASS reached step 3")
${fence}

${fence}ts tab="TypeScript"
console.log('PASS reached step 3');
${fence}

${fence}bash tab="CLI"
echo "PASS reached step 3"
${fence}

## Gaps

| Product fix | Step | Tab | What is missing | Where |
|---|---|---|---|---|
| Push verbs | 2 | CLI | \`opsai kb push\` | kb.py:1 |
`;

const P = 'docs/usecases/knowledge/push.md';
const page = parsePage(PAGE, P);
const line = (text: string) => PAGE.split('\n').indexOf(text) + 1;

function run(argv: string[]): { code: number | null; out: string } {
  const r = spawnSync(argv[0]!, argv.slice(1), { encoding: 'utf8' });
  return { code: r.status, out: `${r.stdout}${r.stderr}` };
}

function program(name: string, text: string): string {
  const dir = mkdtempSync(join(tmpdir(), 'ucr-page-'));
  writeFileSync(join(dir, name), text);
  return join(dir, name);
}

test('a page parses into its setup, numbered steps with page lines, profiles and open gaps', () => {
  assert.deepEqual(page.steps.map((s) => [s.n, s.line, s.blocks.map((b) => b.tab)]), [
    [1, line('### 1. Adds one'), ['Python', 'TypeScript', 'CLI']],
    [2, line('### 2. Expects the wrong total'), ['Python', 'TypeScript', 'CLI']],
    [3, line('### 3. Never reached'), ['Python', 'TypeScript', 'CLI']],
  ]);
  assert.deepEqual(page.setup.map((b) => b.tab), ['Python', 'TypeScript', 'CLI']);
  assert.deepEqual(page.profiles, ['builder']);
  assert.equal(page.gaps.length, 1);
  // A titled block with no tab is a file the run writes before the tabs start, never a step's code.
  assert.deepEqual(page.files, [{ name: 'source.yaml', text: 'name: handbook\n' }]);
});

// Each tab's program: step 1 passes, step 2 fails at its assert's page line, step 3 never runs.
for (const [tab, make] of [
  ['Python', () => ['python3', program('program.py', pythonProgram(page, '/nowhere'))]],
  ['TypeScript', () => [process.execPath, program('program.mts', typescriptProgram(page, '/nowhere/index.js'))]],
  ['CLI', () => ['bash', program('program.sh', cliProgram(page))]],
] as const) {
  test(`${tab}: a failing step names its page line and later steps do not run`, () => {
    const { code, out } = run([...make()]);
    const wrong = { Python: 'assert total == 99', TypeScript: 'assert.equal(total, 99);', CLI: 'test "$TOTAL" = 99' }[tab];
    assert.notEqual(code, 0);
    assert.match(out, new RegExp(`^PASS ${tab} step 1: Adds one \\(${P}:${line('### 1. Adds one')}\\)$`, 'm'));
    assert.match(out, new RegExp(`^FAIL ${tab} step 2: Expects the wrong total .* at ${P}:${line(wrong)}$`, 'm'));
    assert.doesNotMatch(out, /reached step 3/);
  });
}

// A step that needs what the run lacks (a real model) calls skip(): the runner prints SKIP for it, never PASS, so the
// report does not count a step that did not run.
const SKIPPING = PAGE.replace('total += 1\nassert total == 2', 'skip("needs a real model")').replace('total += 1;\nassert.equal(total, 2);', 'skip("needs a real model");').replace('TOTAL=$((TOTAL + 1))\ntest "$TOTAL" = 2', 'skip "needs a real model"');
const skipping = parsePage(SKIPPING, P);
test('a skipped step prints SKIP and no PASS, in every tab', () => {
  for (const [tab, argv] of [
    ['Python', ['python3', program('program.py', pythonProgram(skipping, '/nowhere'))]],
    ['TypeScript', [process.execPath, program('program.mts', typescriptProgram(skipping, '/nowhere/index.js'))]],
    ['CLI', ['bash', program('program.sh', cliProgram(skipping))]],
  ] as const) {
    const { out } = run([...argv]);
    assert.match(out, new RegExp(`^SKIP ${tab} step 1: Adds one \\(${P}:${line('### 1. Adds one')}\\)`, 'm'), tab);
    assert.doesNotMatch(out, new RegExp(`^PASS ${tab} step 1`, 'm'), tab);
  }
});

// One step passes and the other two skip: a run that checked one step of three is not a pass, and its summary names each
// skipped step with its reason.
const MOSTLY_SKIPPED = PAGE.replace('total += 1\nassert total == 99', 'skip("needs a real model")')
  .replace('total += 1;\nassert.equal(total, 99);', 'skip("needs a real model");')
  .replace('TOTAL=$((TOTAL + 1))\ntest "$TOTAL" = 99', 'skip "needs a real model"')
  .replace('print("PASS reached step 3")', 'skip("needs a deployed host")')
  .replace("console.log('PASS reached step 3');", "skip('needs a deployed host');")
  .replace('echo "PASS reached step 3"', 'skip "needs a deployed host"');
const mostlySkipped = parsePage(MOSTLY_SKIPPED, P);
test('a page with one passing and two skipped steps fails, and each skipped step is named with its reason', () => {
  for (const [tab, argv] of [
    ['Python', ['python3', program('program.py', pythonProgram(mostlySkipped, '/nowhere'))]],
    ['TypeScript', [process.execPath, program('program.mts', typescriptProgram(mostlySkipped, '/nowhere/index.js'))]],
    ['CLI', ['bash', program('program.sh', cliProgram(mostlySkipped))]],
  ] as const) {
    const { code, out } = run([...argv]);
    const said = verdict(code, parseChecks(out));
    assert.equal(said.pass, false, `${tab}: ${out}`);
    assert.match(said.pass ? '' : said.reason, /2 steps? skipped/, tab);
    assert.match(out, new RegExp(`^SKIP ${tab} step 2: Expects the wrong total \\(${P}:\\d+\\): needs a real model$`, 'm'), tab);
    assert.match(out, new RegExp(`^SKIP ${tab} step 3: Never reached \\(${P}:\\d+\\): needs a deployed host$`, 'm'), tab);
  }
});

test('a program that exits without a FAIL line still fails its first unpassed step', () => {
  const extra = stepVerdicts(page, 'CLI', 1, `PASS CLI step 1: Adds one (${P}:${line('### 1. Adds one')})\nboom`);
  assert.deepEqual(extra, [`FAIL CLI step 2: Expects the wrong total (${P}:${line('### 2. Expects the wrong total')}): exited 1: PASS CLI step 1: Adds one (${P}:${line('### 1. Adds one')}) / boom`]);
});

test('a use case with a page runs the page for sdk and cli; one without keeps its script', () => {
  const root = mkdtempSync(join(tmpdir(), 'ucr-'));
  mkdirSync(join(root, 'docs/usecases/knowledge'), { recursive: true });
  mkdirSync(join(root, 'docs/usecases/kb-service/scripts'), { recursive: true });
  mkdirSync(join(root, 'sdk/python'), { recursive: true });
  writeFileSync(join(root, P), PAGE);
  for (const id of ['uc-900', 'uc-901']) writeFileSync(join(root, `docs/usecases/kb-service/scripts/test-${id}-sdk.py`), '');
  const [paged, scripted] = parseRegistry(`| Id | Service | Title | Layers | Status |\n|---|---|---|---|---|\n| uc-900 | kb-service | Push | sdk | passing |\n| uc-901 | kb-service | Other | sdk | passing |\n`);
  assert.deepEqual(resolveScript(root, paged!, 'sdk'), { kind: 'page', path: P });
  assert.equal(resolveScript(root, scripted!, 'sdk').kind, 'script');
});

// On staging a name the page creates must carry the run's prefix, or the cleanup cannot find it and two runs meet.
test('a deployed run prefixes the names a page says it makes, whole names only, and keeps page lines', () => {
  const page = parsePage(
    `${PAGE}\n## Details\n\n| | |\n|---|---|\n| Names it makes | \`card_form\`, \`notice.txt\` |\n`.replace('```python tab="Python"', '```python tab="Python"'),
    'p.md',
  );
  assert.deepEqual(page.names, ['card_form', 'notice.txt']);
  page.setup.push({ tab: 'Python', code: 'publish("card_form"); publish("card_form_two"); open("notice.txt")', line: 7 });
  const out = renamed(page, 'uc1234ab12').setup.at(-1)!;
  assert.equal(out.code, 'publish("uc1234ab12_card_form"); publish("card_form_two"); open("uc1234ab12-notice.txt")');
  assert.equal(out.line, 7);
  page.files.push({ name: 'workflow.yaml', text: 'id: card_form\nname: card_form_two\n' });
  assert.equal(renamed(page, 'uc1234ab12').files.at(-1)!.text, 'id: uc1234ab12_card_form\nname: card_form_two\n');
});

// A root whose page stack only writes the settings file and waits, as docs/usecases/lib/page_stack.py does.
function pageRoot(steps: Record<string, string>): string {
  const root = mkdtempSync(join(tmpdir(), 'page-'));
  for (const d of ['services/agents-service', 'sdk/python', 'docs/usecases/lib', 'docs/usecases/area']) mkdirSync(join(root, d), { recursive: true });
  writeFileSync(
    join(root, 'docs/usecases/lib/page_stack.py'),
    'import sys\nfrom pathlib import Path\nPath(sys.argv[sys.argv.index("--config") + 1]).write_text("{}")\nprint("READY", flush=True)\nsys.stdin.read()\n',
  );
  for (const [name, code] of Object.entries(steps)) {
    writeFileSync(join(root, `docs/usecases/area/${name}.md`), `# T\n\n## Steps\n\n### 1. Go\n\n${fence}bash tab="CLI"\n${code}\n${fence}\n`);
  }
  return root;
}

const settingsLeft = (root: string) => readdirSync(root, { recursive: true, encoding: 'utf8' }).filter((f) => /ops-config-.*\.json$/.test(f));

test('the settings file of a page is gone after it passes, after it fails and when the run is stopped', async () => {
  const root = pageRoot({ passes: 'test -f "$OPS_CONFIG"', fails: 'false', hangs: 'touch started\nsleep 5' });
  assert.equal((await runPage(root, 'docs/usecases/area/passes.md', 'cli', process.env)).code, 0);
  assert.deepEqual(settingsLeft(root), []);
  assert.notEqual((await runPage(root, 'docs/usecases/area/fails.md', 'cli', process.env)).code, 0);
  assert.deepEqual(settingsLeft(root), []);

  // Stopped as cli.ts stops a run: the signal ends the process before the tab closes.
  const program = [
    "process.once('SIGTERM', () => process.exit(143));",
    `const { runPage } = await import(${JSON.stringify(new URL('./page.ts', import.meta.url).href)});`,
    `await runPage(${JSON.stringify(root)}, 'docs/usecases/area/hangs.md', 'cli', process.env);`,
  ].join('\n');
  const child = spawn(process.execPath, ['--input-type=module', '-e', program], { stdio: 'ignore' });
  const exited = new Promise((r) => child.on('exit', r));
  const until = Date.now() + 60_000;
  while (!readdirSync(root, { recursive: true, encoding: 'utf8' }).some((f) => f.endsWith('started'))) {
    assert.ok(Date.now() < until && child.exitCode === null, 'the page never reached its step');
    await new Promise((r) => setTimeout(r, 100));
  }
  assert.equal(settingsLeft(root).length, 1);
  child.kill('SIGTERM');
  await exited;
  assert.deepEqual(settingsLeft(root), []);
});

// cli.ts is what hears the signals, so this run goes through its `test` and not through runPage.
test('closing the terminal during a run leaves no settings file', async () => {
  const root = pageRoot({});
  mkdirSync(join(root, 'packages/ops_plugins'), { recursive: true }); // what makes the CLI layer available
  writeFileSync(join(root, 'docs/usecases/area/closed.md'), `# T\n\n| Use case | |\n|---|---|\n| Id | \`uc-900\` |\n\n## Steps\n\n### 1. Go\n\n${fence}bash tab="CLI"\ntouch started\nsleep 5\n${fence}\n`);
  const url = (file: string) => JSON.stringify(new URL(file, import.meta.url).href);
  const program = [
    `const { test } = await import(${url('./cli.ts')});`,
    `const { parseRegistry } = await import(${url('./registry.ts')});`,
    "const registry = parseRegistry('| Id | Service | Title | Layers | Status |\\n|---|---|---|---|---|\\n| uc-900 | area | T | cli | passing |\\n');",
    `await test(${JSON.stringify(root)}, registry, 'uc-900', 'cli', { parent: { ...process.env, OPS_USECASE_DB: 'unused' }, drop: async () => true });`,
  ].join('\n');
  const child = spawn(process.execPath, ['--input-type=module', '-e', program], { stdio: 'ignore' });
  const exited = new Promise((r) => child.on('exit', r));
  const until = Date.now() + 60_000;
  while (!readdirSync(root, { recursive: true, encoding: 'utf8' }).some((f) => f.endsWith('started'))) {
    assert.ok(Date.now() < until && child.exitCode === null, 'the page never reached its step');
    await new Promise((r) => setTimeout(r, 100));
  }
  assert.equal(settingsLeft(root).length, 1);
  child.kill('SIGHUP');
  await exited;
  assert.deepEqual(settingsLeft(root), []);
});
