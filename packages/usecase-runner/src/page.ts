// A use case page (docs/usecases/<area>/<topic>.md, format in docs/usecases/use-case-areas.md) is its own test: the
// code tabs under "Before you start" and each numbered step run in order, one program per tab, against a stack the run
// starts. Each step prints `PASS <tab> step <n>: <title> (<page>:<line>)` or a FAIL naming the page line, so the
// runner's PASS/FAIL contract (report.ts) holds for pages as it does for scripts.
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { evidenceRoot } from './evidence.ts';
import { pathToFileURL } from 'node:url';
import type { Layer } from './layers.ts';
import { BASE_URL_VAR, DB_VAR, dropDatabase, runDatabaseName } from './isolation.ts';
import { skippableLayers } from './report.ts';
import { commandFor, runScript } from './run.ts';

export const TABS = ['Python', 'TypeScript', 'CLI', 'MCP'] as const;
export type Tab = (typeof TABS)[number];

/** The tabs a layer runs: the two SDKs for `sdk`, the command line for `cli`, an MCP client (Python, as Claude or Cursor connects) for `mcp`. */
export const LAYER_TABS: Partial<Record<Layer, Tab[]>> = { sdk: ['Python', 'TypeScript'], cli: ['CLI'], mcp: ['MCP'] };

export interface Block {
  tab: Tab;
  code: string;
  /** Page line (1-based) of the block's first code line. */
  line: number;
}

export interface PageStep {
  n: number;
  title: string;
  line: number;
  blocks: Block[];
}

export interface Page {
  path: string;
  setup: Block[];
  steps: PageStep[];
  /** Saved sign-in profiles the page's people use, from "Who is in it". */
  profiles: string[];
  /** Open rows of the Gaps table; a page with one does not pass. */
  gaps: { line: number; text: string }[];
  /** The "Services the run starts" row of Details, as written. */
  services: string;
  /** Blocks with a `title="<name>"` and no tab: files the run writes into the work folder before each tab starts. */
  files: { name: string; text: string }[];
  /** The use case id, from the page's own table. */
  id: string;
  /** The "Names it makes" row of Details: the ids and file names the code creates, which a deployed run prefixes. */
  names: string[];
  /** The "Skippable layers" row of the page's table: layers whose steps may call skip() (a real model) and still pass. */
  skippable: string[];
}

const FENCE = /^```\w*.*\btab="([^"]+)"/;
const FILE = /^```\w*\s.*\btitle="([^"/]+)"/;

export function parsePage(text: string, path: string): Page {
  const lines = text.split('\n');
  const page: Page = { path, setup: [], steps: [], profiles: [], gaps: [], services: '', files: [], id: '', names: [], skippable: [] };
  let section = '';
  let step: PageStep | undefined;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!;
    const h2 = /^## (.+)/.exec(line);
    if (h2) {
      section = h2[1]!.trim().toLowerCase();
      step = undefined;
      continue;
    }
    const h3 = /^### (\d+)\. (.+)/.exec(line);
    if (h3 && section === 'steps') {
      step = { n: Number(h3[1]), title: h3[2]!.trim(), line: i + 1, blocks: [] };
      page.steps.push(step);
      continue;
    }
    const fence = FENCE.exec(line);
    if (fence) {
      const end = lines.findIndex((l, j) => j > i && l.startsWith('```'));
      const tab = fence[1] as Tab;
      if (end < 0) throw new Error(`${path}:${i + 1}: code block never closes`);
      if ((TABS as readonly string[]).includes(tab)) {
        const block = { tab, code: lines.slice(i + 1, end).join('\n'), line: i + 2 };
        if (section === 'before you start') page.setup.push(block);
        else if (step) step.blocks.push(block);
      }
      i = end;
      continue;
    }
    const file = FILE.exec(line);
    if (file) {
      const end = lines.findIndex((l, j) => j > i && l.startsWith('```'));
      if (end < 0) throw new Error(`${path}:${i + 1}: code block never closes`);
      page.files.push({ name: file[1]!, text: `${lines.slice(i + 1, end).join('\n')}\n` });
      i = end;
      continue;
    }
    const cells = line.startsWith('|') ? line.split('|').slice(1, -1).map((c) => c.trim()) : [];
    if (!cells.length || cells.every((c) => /^-*$/.test(c))) continue;
    if (cells[0] === 'Id' && !page.id) page.id = (cells[1] ?? '').replace(/`/g, '');
    if (section === 'who is in it') {
      const profile = /`([^`]+)` profile/.exec(cells[2] ?? '');
      if (profile) page.profiles.push(profile[1]!);
    } else if (section === 'gaps' && cells[0] !== 'Product fix') {
      page.gaps.push({ line: i + 1, text: cells.join(' | ') });
    } else if (section === 'details' && cells[0] === 'Services the run starts') {
      page.services = cells[1] ?? '';
    } else if (section === 'details' && cells[0] === 'Names it makes') {
      page.names = [...(cells[1] ?? '').matchAll(/`([^`]+)`/g)].map((m) => m[1]!);
    }
  }
  page.skippable = skippableLayers(text);
  return page;
}

/** `text` matched literally inside a regular expression: an id comes from the command line. */
function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/**
 * The page with the names its code creates carrying `prefix`, for a run on a deployed host: every id and file name in the
 * page's "Names it makes" row, wherever the code writes it. Ids made of letters, digits and underscores keep to that
 * alphabet. Labels and line numbers stay, so a failure still names the page line.
 */
export function renamed(page: Page, prefix: string): Page {
  if (!page.names.length) return page;
  const names = [...page.names].sort((a, b) => b.length - a.length);
  const rule = new RegExp(`(?<![A-Za-z0-9_-])(${names.map(escapeRegExp).join('|')})(?![A-Za-z0-9_])`, 'g');
  const code = (text: string) => text.replace(rule, (name) => `${prefix}${/^[a-z0-9_]+$/.test(name) ? '_' : '-'}${name}`);
  const blocks = (list: Block[]) => list.map((b) => ({ ...b, code: code(b.code) }));
  // A file the page writes (a workflow file) names the same ids as the code that runs it, so it carries the prefix too.
  const files = page.files.map((f) => ({ ...f, text: code(f.text) }));
  return { ...page, files, setup: blocks(page.setup), steps: page.steps.map((st) => ({ ...st, blocks: blocks(st.blocks) })) };
}

/** The page whose use case table names `id` (`| Id | \`uc-676\` |`), searched one folder deep under docs/usecases. */
export function findPage(root: string, id: string): string | undefined {
  const base = join(root, 'docs/usecases');
  if (!existsSync(base)) return undefined;
  const mark = new RegExp(`^\\| Id \\| \`${escapeRegExp(id)}\` \\|`, 'm');
  for (const area of readdirSync(base, { withFileTypes: true }).filter((d) => d.isDirectory()).map((d) => d.name).sort()) {
    for (const name of readdirSync(join(base, area)).filter((n) => n.endsWith('.md')).sort()) {
      const path = join('docs/usecases', area, name);
      if (mark.test(readFileSync(join(root, path), 'utf8'))) return path;
    }
  }
  return undefined;
}

function label(tab: Tab, page: Page, s: PageStep | undefined): string {
  return s ? `${tab} step ${s.n}: ${s.title} (${page.path}:${s.line})` : `${tab} before you start (${page.path}:${page.setup.find((b) => b.tab === tab)?.line ?? 0})`;
}

/** Steps that have no block in `tab`; each is a page that does not cover that tab yet. */
export function missingTabs(page: Page, tab: Tab): PageStep[] {
  return page.steps.filter((s) => !s.blocks.some((b) => b.tab === tab));
}

type Unit = { label: string; block: Block; step: boolean };

function units(page: Page, tab: Tab): Unit[] {
  const out: Unit[] = page.setup.filter((b) => b.tab === tab).map((block) => ({ label: label(tab, page, undefined), block, step: false }));
  for (const s of page.steps) for (const block of s.blocks.filter((b) => b.tab === tab)) out.push({ label: label(tab, page, s), block, step: true });
  return out;
}

/**
 * Python: each block compiled under the page's name with its page line numbers, run in one namespace, so a
 * traceback points at the page and later steps see earlier steps' names.
 */
export function pythonProgram(page: Page, sdkSrc: string, tab: Tab = 'Python'): string {
  const blocks = units(page, tab).map((u) => [u.label, u.block.line, u.block.code, u.step]);
  return [
    'import json, sys, traceback',
    `sys.path.insert(0, ${JSON.stringify(sdkSrc)})`,
    `BLOCKS = json.loads(${JSON.stringify(JSON.stringify(blocks))})`,
    'ns = {"__name__": "__main__"}',
    // A step that needs what the run lacks (a real model) calls skip(): it prints SKIP with its reason, never PASS, so
    // the report does not count a step that did not run, and the run fails unless the page marks the layer skippable.
    'skipped = []',
    'def skip(reason):',
    '    skipped.append(reason)',
    '    print(f"step not run: {reason}", flush=True)',
    'ns["skip"] = skip',
    'for label, line, code, is_step in BLOCKS:',
    `    try:`,
    `        exec(compile("\\n" * (line - 1) + code, ${JSON.stringify(page.path)}, "exec"), ns)`,
    '    except BaseException as exc:',
    '        traceback.print_exc()',
    '        at = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == ' + JSON.stringify(page.path) + ']',
    `        print(f"FAIL {label}: {type(exc).__name__}: {exc}" + (f" at ${page.path}:{at[-1]}" if at else ""), flush=True)`,
    '        sys.exit(1)',
    '    if is_step:',
    '        print(f"SKIP {label}: {\'; \'.join(skipped)}" if skipped else f"PASS {label}", flush=True)',
    '    skipped.clear()',
    '',
  ].join('\n');
}

/**
 * TypeScript: imports hoisted (ESM allows them only at the top), every block in one try so a step sees the consts of
 * the steps before it, and the SDK import pointed at the built SDK. A failure names the page line from the stack.
 */
/**
 * A bare import other than the SDK (a page's own YAML parser) resolves from this package, so a page can use what the
 * runner depends on without an install of its own; node: imports and relative paths are left as written.
 */
function resolveImport(code: string, sdkEntry: string): string {
  return code.replace(/(['"])([^'"]+)\1\s*;?\s*$/, (whole, _q: string, spec: string) => {
    if (spec === '@chanl-ai/ops-ai') return `${JSON.stringify(pathToFileURL(sdkEntry).href)};`;
    if (spec.startsWith('node:') || spec.startsWith('.') || spec.startsWith('/') || !/^\s*import\s.*\sfrom\s/.test(code)) return whole;
    return `${JSON.stringify(import.meta.resolve(spec))};`;
  });
}

export function typescriptProgram(page: Page, sdkEntry: string): string {
  const head: string[] = [];
  const body: string[] = [];
  const map: Record<number, number> = {};
  const fixed = 5; // the lines written before the body
  for (const u of units(page, 'TypeScript')) {
    body.push(`step = ${JSON.stringify(u.label)};`);
    u.block.code.split('\n').forEach((code, k) => {
      if (/^import\s/.test(code)) {
        head.push(resolveImport(code, sdkEntry));
        return;
      }
      body.push(code);
      map[body.length] = u.block.line + k;
    });
    if (u.step) body.push('console.log(skipped.length ? `SKIP ${step}: ${skipped.join(\'; \')}` : `PASS ${step}`);');
    body.push('skipped = [];');
  }
  const offset = head.length + fixed;
  const lines: Record<number, number> = Object.fromEntries(Object.entries(map).map(([g, p]) => [Number(g) + offset, p]));
  return [
    ...head,
    "let skipped: string[] = [];",
    "const skip = (reason: string) => { skipped.push(reason); console.log(`step not run: ${reason}`); };",
    `const PAGE_LINES = ${JSON.stringify(lines)};`,
    "let step = '';",
    'try {',
    ...body,
    '} catch (e) {',
    '  console.error(e);',
    "  const at = /program\\.mts:(\\d+)/.exec(String((e as Error)?.stack ?? ''));",
    `  const line = at ? PAGE_LINES[Number(at[1])] : undefined;`,
    `  console.log(\`FAIL \${step}: \${String((e as Error)?.message ?? e).replace(/\\s*\\n\\s*/g, ' ')}\${line ? \` at ${page.path}:\${line}\` : ''}\`);`,
    '  process.exitCode = 1;',
    '}',
    '',
  ].join('\n');
}

/** CLI: bash with `set -eE` and an ERR trap that names the step and the page line of the command that failed. */
export function cliProgram(page: Page): string {
  const out = ['#!/usr/bin/env bash', 'set -eE', "STEP=''; OFF=0; SKIPPED=''", 'skip() { SKIPPED="${SKIPPED:+$SKIPPED; }$1"; echo "step not run: $1"; }', `trap 'echo "FAIL $STEP: exit $? at ${page.path}:$((LINENO + OFF))"' ERR`];
  for (const u of units(page, 'CLI')) {
    out.push(`STEP=${JSON.stringify(u.label)}; OFF=${u.block.line - (out.length + 2)}`);
    out.push(...u.block.code.split('\n'));
    if (u.step) out.push('if [ -n "$SKIPPED" ]; then echo "SKIP $STEP: $SKIPPED"; else echo "PASS $STEP"; fi; SKIPPED=\'\'');
  }
  return `${out.join('\n')}\n`;
}

/** The code of one page as files to open in an editor: one per tab, steps marked with their page line. */
export function extract(root: string, id: string): string[] {
  const path = findPage(root, id);
  if (!path) throw new Error(`no page names ${id} in its use case table under docs/usecases/`);
  const page = parsePage(readFileSync(join(root, path), 'utf8'), path);
  const dir = join(evidenceRoot(root), 'pages', id);
  mkdirSync(dir, { recursive: true });
  const files: [string, Tab, string][] = [['python.py', 'Python', '#'], ['typescript.mts', 'TypeScript', '//'], ['cli.sh', 'CLI', '#'], ['mcp.py', 'MCP', '#']];
  return files.map(([name, tab, mark]) => {
    const text = units(page, tab).map((u) => `${mark} ${u.label}\n${u.block.code}`).join('\n\n');
    writeFileSync(join(dir, name), `${text}\n`);
    return relative(root, join(dir, name));
  });
}

/**
 * Fills in what a program could not say for itself: when it exits non-zero without a FAIL line (a bash `exit 1`, a
 * crash before the first step), the first step with no PASS fails with the output's tail.
 */
export function stepVerdicts(page: Page, tab: Tab, code: number | null, output: string): string[] {
  const extra: string[] = [];
  for (const s of missingTabs(page, tab)) extra.push(`FAIL ${label(tab, page, s)}: the page has no ${tab} tab for this step`);
  if (code !== 0 && !output.split('\n').some((l) => l.startsWith('FAIL '))) {
    const passed = new Set(output.split('\n').filter((l) => l.startsWith('PASS ')).map((l) => l.slice(5)));
    const first = units(page, tab).find((u) => u.step && !passed.has(u.label));
    const tail = output.trim().split('\n').slice(-3).join(' / ');
    extra.push(`FAIL ${first?.label ?? label(tab, page, undefined)}: exited ${code ?? 'by signal'}${tail ? `: ${tail}` : ''}`);
  }
  return extra;
}

/**
 * Starts the page's stack (docs/usecases/lib/page_stack.py) and resolves once it has written the profiles. On a deployed
 * host nothing is started: docs/usecases/lib/page_staging.py signs the page's people in as the role accounts, reports the
 * run's scratch prefix with READY and, when stdin closes, deletes what the tab made; its lines come back from `stop`.
 */
function startStack(root: string, page: Page, layer: Layer, config: string, env: NodeJS.ProcessEnv): Promise<{ stop: () => Promise<string>; prefix?: string }> {
  const deployed = Boolean(env[BASE_URL_VAR]);
  const argv = commandFor(root, deployed ? 'docs/usecases/lib/page_staging.py' : 'docs/usecases/lib/page_stack.py', 'python');
  const profiles = page.profiles.join(',') || 'default';
  const args = deployed ? ['--config', config, '--profiles', profiles, '--uc', page.id, '--layer', layer] : ['--config', config, '--profiles', profiles, '--services', page.services];
  return new Promise((resolve, reject) => {
    const child = spawn(argv[0]!, [...argv.slice(1), ...args], { cwd: root, env, stdio: ['pipe', 'pipe', 'pipe'] });
    let seen = '';
    const done = new Promise<void>((r) => child.on('close', () => r()));
    const read = (chunk: Buffer) => {
      seen += chunk.toString();
      const ready = /^READY(?: (\S+))?$/m.exec(seen);
      if (ready) resolve({ prefix: ready[1], stop: async () => (child.stdin.end(), await done, seen.slice(seen.indexOf('READY') + 5).replace(/^[^\n]*\n/, '')) });
    };
    child.stdout.on('data', read);
    child.stderr.on('data', (c: Buffer) => (seen += c.toString()));
    // The whole trace goes along for the saved log, indented so that none of its lines reads as a check's verdict.
    child.on('close', (c) => reject(new Error(`the page's stack stopped before it was ready (exit ${c}): ${seen.trim().split('\n').slice(-5).join(' / ')}`, { cause: seen.trim().replace(/^/gm, '  ') })));
  });
}

/** Runs one layer of a page: its stack, then one program per tab in order. Output follows report.ts's contract. */
export async function runPage(root: string, path: string, layer: Layer, env: NodeJS.ProcessEnv): Promise<{ code: number | null; output: string }> {
  const page = parsePage(readFileSync(join(root, path), 'utf8'), path);
  const tabs = LAYER_TABS[layer] ?? [];
  const dir = join(evidenceRoot(root), 'pages', `${page.path.replace(/[^a-z0-9]+/gi, '-')}-${layer}-${process.pid}`);
  const work = join(dir, 'work');
  mkdirSync(work, { recursive: true });
  let output = '';
  const say = (line: string) => {
    output += `${line}\n`;
    console.log(line);
  };
  for (const g of page.gaps) say(`FAIL gap open (${page.path}:${g.line}): ${g.text}`);
  let code: number | null = 0;
  for (const [k, tab] of tabs.entries()) {
    // Written again per tab: an earlier tab's steps may have changed or removed them.
    for (const f of page.files) writeFileSync(join(work, f.name), f.text);
    // Each tab is its own run of the story: a fresh stack and, after the first, a fresh database, so the second tab
    // does not meet the first tab's knowledge base under the same name.
    const deployed = Boolean(env[BASE_URL_VAR]);
    const db = k && !deployed ? runDatabaseName() : undefined;
    const tabEnv = db ? { ...env, [DB_VAR]: db } : env;
    const config = join(dir, `ops-config-${tab}.json`);
    // The stack's settings file lasts only as long as its tab. `exit` covers a stopped run: cli.ts ends the process on
    // SIGHUP, SIGINT and SIGTERM, so the code after the tab never runs. A stop before the stack is up comes before the
    // file does, so the stack's writer removes it too.
    const dropConfig = () => rmSync(config, { force: true });
    process.once('exit', dropConfig);
    const closeConfig = () => (process.off('exit', dropConfig), dropConfig());
    let stack: { stop: () => Promise<string>; prefix?: string };
    try {
      stack = await startStack(root, page, layer, config, tabEnv);
    } catch (e) {
      if (typeof (e as Error).cause === 'string') say((e as Error).cause as string);
      say(`FAIL ${tab} stack for ${page.path}: ${(e as Error).message}`);
      code = 1;
      closeConfig();
      if (db) await dropDatabase(root, env, db);
      continue;
    }
    try {
      const named = stack.prefix ? renamed(page, stack.prefix) : page;
      // The prefix is known only once the stack is up, so a deployed run writes the files again with their ids prefixed.
      for (const f of named.files) writeFileSync(join(work, f.name), f.text);
      const ran = await runTab(root, named, tab, dir, work, { ...tabEnv, OPS_CONFIG: config }, say);
      output += ran.output;
      for (const line of stepVerdicts(page, tab, ran.code, ran.output)) say(line);
      if (ran.code !== 0) code = ran.code;
    } finally {
      // On a deployed host the stack's last lines are the cleanup's counts and its own checks.
      for (const line of (await stack.stop()).split('\n').filter(Boolean)) say(line);
      closeConfig();
      if (db && !(await dropDatabase(root, env, db))) console.error(`could not drop ${db}; make usecase-reset drops leftovers`);
    }
  }
  return { code, output };
}

async function runTab(root: string, page: Page, tab: Tab, dir: string, work: string, env: NodeJS.ProcessEnv, say: (line: string) => void): Promise<{ code: number | null; output: string }> {
  if (tab === 'Python' || tab === 'MCP') {
    writeFileSync(join(dir, 'program.py'), pythonProgram(page, join(root, 'sdk/python/src'), tab));
    // --project, not commandFor's --directory: the program runs in the work folder, where the page's files are.
    return runScript(['uv', 'run', '--quiet', '--project', join(root, 'services/agents-service'), 'python', join(dir, 'program.py')], env, work);
  }
  if (tab === 'TypeScript') {
    const built = await runScript(['npx', 'tsc', '-p', 'tsconfig.json'], env, join(root, 'sdk/typescript'));
    if (built.code !== 0) {
      say(`FAIL ${tab} build of sdk/typescript: ${built.output.trim().split('\n').slice(-3).join(' / ')}`);
      return { code: 1, output: '' };
    }
    writeFileSync(join(dir, 'program.mts'), typescriptProgram(page, join(root, 'sdk/typescript/dist/index.js')));
    return runScript([process.execPath, join(dir, 'program.mts')], env, work);
  }
  writeFileSync(join(dir, 'program.sh'), cliProgram(page));
  // uv puts sdk/python's environment, and so `opsai`, on PATH.
  return runScript(['uv', 'run', '--quiet', '--project', join(root, 'sdk/python'), 'bash', join(dir, 'program.sh')], env, work);
}

export function hasPageTabs(root: string, path: string, layer: Layer): boolean {
  if (!existsSync(join(root, path))) return false;
  const page = parsePage(readFileSync(join(root, path), 'utf8'), path);
  return (LAYER_TABS[layer] ?? []).some((tab) => page.steps.some((s) => s.blocks.some((b) => b.tab === tab)));
}
