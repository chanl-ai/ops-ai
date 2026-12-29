// Entry for scripts/usecase.mjs: list [area] | index | extract <id> | add <area> "<title>" | update <id> | run <id> [layer] | show <id> | test [--uc <id>] [--layer <layer>] | watch --uc <id> | report [--uc <id>] |
// coverage <service> | new <service> "<title>". Exit codes are in report.ts (EXIT).
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import { coverage, formatCoverage } from './coverage.ts';
import { deployedRefusal } from './deployed.ts';
import { evidenceRoot } from './evidence.ts';
import { isLayer, LAYERS, type Layer } from './layers.ts';
import { findUseCase, parseRegistry, RegistryError, type UseCase } from './registry.ts';
import { countSilentFailure, EXIT, exitFor, parseChecks, skippableLayers, summary, verdict, type Outcome } from './report.ts';
import { BASE_URL_VAR, DB_VAR, dropDatabase, isolate, rebuildIfStale, runDatabaseName, sweepFinished } from './isolation.ts';
import { resolveScript, USECASE_DIR } from './resolve.ts';
import { childEnv, commandFor, pluginsRepoRefusal, runScript, unwindsOnStop } from './run.ts';
import { scaffold } from './scaffold.ts';
import { extract, parsePage, runPage } from './page.ts';
import { execFileSync } from 'node:child_process';
import { buildIndex, formatList, inArea, writeIndex } from './usecase-index.ts';
import { updateReport } from './update.ts';
import { KEEP_VAR, watch, WATCH_DEPS } from './watch.ts';
import { findDoc, formatSteps, formatStories, loadRun, logPath, parseSteps, saveGreen, saveLog, saveRun, storiesOf, StoryError, type SavedRun } from './stories.ts';

function flag(args: string[], name: string): string | undefined {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : undefined;
}

function loadRegistry(root: string): UseCase[] {
  return parseRegistry(readFileSync(join(root, USECASE_DIR, 'README.md'), 'utf8'));
}

/** What a test run uses beside the registry: the parent environment and how it drops the database it created. */
export interface TestDeps {
  parent: NodeJS.ProcessEnv;
  drop: (root: string, env: NodeJS.ProcessEnv, name: string) => Promise<boolean>;
  /** Drops finished runs' scratch databases before this run starts; absent in the runner's own tests. */
  sweep?: (root: string, env: NodeJS.ProcessEnv) => Promise<boolean>;
  /** Rebuilds a database the caller named whose chains are behind; absent in the runner's own tests. */
  rebuild?: (root: string, env: NodeJS.ProcessEnv, name: string) => Promise<boolean>;
}

function parentDeployed(env: NodeJS.ProcessEnv): boolean {
  return Boolean(env[BASE_URL_VAR]);
}

export async function test(
  root: string,
  registry: UseCase[],
  ucId: string | undefined,
  layerArg: string | undefined,
  deps: TestDeps = { parent: process.env, drop: dropDatabase, sweep: sweepFinished, rebuild: rebuildIfStale },
): Promise<number> {
  if (layerArg && !isLayer(layerArg)) {
    console.error(`unknown layer ${layerArg}; one of ${LAYERS.join(', ')}`);
    return EXIT.usage;
  }
  const named = ucId ? [findUseCase(registry, ucId)] : registry;
  // A whole-registry run on a deployed host takes only the use cases marked safe; a named one is refused unless marked.
  const targets = !ucId && parentDeployed(deps.parent) ? registry.filter((uc) => uc.deployed) : named;
  const { env: base, realCalls } = childEnv(deps.parent, root);
  console.log(realCalls ? `real model calls approved: ${realCalls}` : 'scripted model only (model keys removed; APPROVED_REAL_CALLS=<n> to allow real calls)');
  // A deployed host (OPS_USECASE_BASE_URL) has its own database, which no run here makes, sweeps or drops.
  const deployed = Boolean(base[BASE_URL_VAR]);
  // Refused before anything runs: a host other than the staging host, any layer but api, and a use case nobody marked safe.
  const refusal = deployed ? deployedRefusal(String(base[BASE_URL_VAR]).replace(/\/+$/, ''), base, targets, layerArg) : undefined;
  if (refusal) {
    console.error(`refused by the deployed-host guard: ${refusal}`);
    return EXIT.usage;
  }
  if (deployed) console.log(`api scripts run against ${base[BASE_URL_VAR]}; no stack or database is started`);
  // A sweep, migration check or drop that fails leaves databases or chains the next run trips over, so each fails the run
  // here rather than printing a warning that the next red has to be traced back to.
  if (!deployed && deps.sweep && !(await deps.sweep(root, base))) {
    console.error('could not sweep finished runs\' databases; make db-sweep retries');
    return EXIT.failed;
  }
  const { env, ownedDb } = await isolate(base);
  if (!deployed && !ownedDb && deps.rebuild && !(await deps.rebuild(root, env, String(env[DB_VAR])))) {
    console.error(`could not check ${env[DB_VAR]}'s migrations; a chain behind may stop the scripts at start`);
    return EXIT.failed;
  }
  let dropFailed = false;
  // Each script gets its own database when the run owns the name: a stack's files folder is new per script, so rows an
  // earlier script left behind name files that are gone, and kb-service's startup seed failed on them.
  let current: string | undefined;
  const databaseFor = ownedDb
    ? async (run: (env: NodeJS.ProcessEnv) => Promise<Outcome>) => {
        current = runDatabaseName();
        try {
          return await run({ ...env, [DB_VAR]: current });
        } finally {
          if (!(await deps.drop(root, env, current))) {
            console.error(`could not drop ${current}; make usecase-reset drops leftovers`);
            dropFailed = true;
          }
          current = undefined;
        }
      }
    : (run: (env: NodeJS.ProcessEnv) => Promise<Outcome>) => run(env);
  // A run stopped with Ctrl-C, a kill or a closed terminal still drops the database it made; the sweep catches a run killed harder.
  let stopping: Promise<number> | undefined;
  const stop = (signal: NodeJS.Signals) => {
    const code = { SIGHUP: 129, SIGINT: 130 }[signal as string] ?? 143;
    // The drop is forced and starts at the stop, whatever still holds the database.
    const dropped = current ? deps.drop(root, env, current) : Promise.resolve(true);
    // A kept run's script, and a ui script on a deployed app, got the signal too (run.ts) and cleans up; the runner ends
    // when it has.
    if (env[KEEP_VAR] === '1' || unwindsOnStop()) stopping ??= dropped.then(() => code, () => code);
    else void dropped.finally(() => process.exit(code));
  };
  for (const signal of ['SIGHUP', 'SIGINT', 'SIGTERM'] as const) process.on(signal, stop);
  if (!deployed) console.log(`database ${ownedDb ? 'one per use case, each dropped after it' : env.OPS_USECASE_DB}; ports agents ${env.OPS_USECASE_AGENTS_PORT}, tools ${env.OPS_USECASE_TOOLS_PORT}, models ${env.OPS_USECASE_MODELS_PORT}, kb ${env.OPS_USECASE_KB_PORT}, files ${env.OPS_USECASE_FILES_PORT}, fake openai ${env.OPS_USECASE_FAKE_OPENAI_PORT}, platform ${env.OPS_USECASE_PLATFORM_PORT}, console ${env.OPS_USECASE_CONSOLE_PORT}`);
  const code = await runAll(root, targets, layerArg, databaseFor, base, () => stopping !== undefined);
  if (stopping) return await stopping;
  return code === EXIT.ok && dropFailed ? EXIT.failed : code;
}

async function runAll(
  root: string,
  targets: UseCase[],
  layerArg: string | undefined,
  databaseFor: (run: (env: NodeJS.ProcessEnv) => Promise<Outcome>) => Promise<Outcome>,
  targetEnv: NodeJS.ProcessEnv,
  stopped: () => boolean,
): Promise<number> {
  // A malformed Stories table stops the run before any script, so no layer prints a pass that the exit then contradicts.
  for (const uc of targets) storiesOf(root, uc);
  const outcomes: Outcome[] = [];
  for (const uc of targets) {
    // On a deployed host a run with no layer named takes only the layers the Deployed cell allows.
    const layers: Layer[] = layerArg ? [layerArg as Layer] : targetEnv[BASE_URL_VAR] ? uc.deployedLayers : uc.layers;
    for (const layer of layers) {
      if (stopped()) break;
      const r = resolveScript(root, uc, layer);
      if (r.kind === 'unavailable') {
        outcomes.push({ id: uc.id, layer, status: 'UNAVAILABLE', detail: r.reason });
        continue;
      }
      if (r.kind === 'missing') {
        outcomes.push({ id: uc.id, layer, status: 'FAIL', detail: r.reason });
        continue;
      }
      console.log(`\n== ${uc.id} ${layer}: ${uc.title} (${r.path})`);
      // A script that makes its data under scratch() starts nothing: it reaches the stack `make up` started (or staging)
      // through client(), so it gets no database or ports of its own.
      const onTarget = r.kind === 'script' && /\bscratch\(/.test(readFileSync(join(root, r.path), 'utf8'));
      const own = onTarget ? (run: (env: NodeJS.ProcessEnv) => Promise<Outcome>) => run(targetEnv) : databaseFor;
      outcomes.push(
        await own(async (env) => {
          const noPlugins = r.kind === 'page' ? undefined : pluginsRepoRefusal(env, join(root, r.path));
          if (noPlugins) {
            console.log(noPlugins);
            return { id: uc.id, layer, status: 'FAIL', detail: noPlugins };
          }
          const { code, output } = r.kind === 'page' ? await runPage(root, r.path, layer, env) : await runScript(commandFor(root, r.path, r.runtime), env, root);
          const printed = parseChecks(output);
          // Skipped steps, a page's or a script's own SKIP line, fail the run unless the use case's doc names the layer in
          // its `Skippable layers` row. A script's doc is found by its Id line, and a script with no doc marks nothing.
          const doc = r.kind === 'page' ? r.path : findDoc(root, uc);
          const skippable = doc !== undefined && skippableLayers(readFileSync(join(root, doc), 'utf8')).includes(layer);
          const v = verdict(code, printed, { skippable });
          const checks = countSilentFailure(code, printed, { skippable });
          const where = runPlace(env);
          const saved: SavedRun = { id: uc.id, layer, at: new Date().toISOString(), exit: code, checks, branch: gitOut(root, ['branch', '--show-current']), where, ...(where === 'local' ? { commit: headCommit(root) } : {}) };
          saveRun(root, saved);
          if (v.pass) saveGreen(root, saved);
          saveLog(root, uc.id, layer, output, where);
          const steps = r.kind !== 'page' && doc ? parseSteps(readFileSync(join(root, doc), 'utf8')) : [];
          const skipped = checks.skipped ?? [];
          const skips = skipped.length ? `\n  ${skipped.length} step${skipped.length === 1 ? '' : 's'} not run:\n${skipped.map((s) => `    ${s}`).join('\n')}` : '';
          console.log(`\n${uc.id} ${layer}, step by step${r.kind === 'page' ? ': the PASS and FAIL lines above, one per step' : steps.length ? `\n${formatSteps(steps, checks)}` : ': this doc has no steps table'}${skips}\n  ${v.pass ? 'all checks passed' : `failed; full output in ${relative(root, logPath(root, uc.id, layer, where))}`}`);
          const not = skipped.length ? `, ${skipped.length} skipped` : '';
          return {
            id: uc.id,
            layer,
            status: v.pass ? 'PASS' : 'FAIL',
            detail: v.pass ? `${checks.passed.length} checks passed${not}` : `${v.reason}; ${checks.passed.length} passed, ${checks.failed.length} failed${not}`,
          };
        }),
      );
    }
  }
  const stories = report(root, targets.filter((uc) => outcomes.some((o) => o.id === uc.id && o.status !== 'UNAVAILABLE')), layerArg as Layer | undefined);
  console.log(`\n${stories ? `Stories\n${stories}\n\n` : ''}${summary(outcomes)}`);
  return exitFor(outcomes);
}

/**
 * The stories block for each use case, from the latest saved run of each layer (only `layer` when given). A use case
 * whose doc has no Stories table says so rather than being left out.
 */
export function report(root: string, targets: UseCase[], layer?: Layer): string {
  return targets
    .map((uc) => {
      const { stories } = storiesOf(root, uc);
      const shown = layer ? stories.filter((s) => s.layer === layer) : stories;
      const runs: Partial<Record<Layer, SavedRun>> = {};
      for (const l of new Set(shown.map((s) => s.layer))) runs[l] = loadRun(root, uc.id, l);
      return formatStories(uc, shown, runs);
    })
    .join('\n\n');
}

function gitOut(root: string, args: string[]): string | undefined {
  try {
    return execFileSync('git', ['-C', root, ...args], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim() || undefined;
  } catch {
    return undefined;
  }
}

const headCommit = (root: string) => gitOut(root, ['rev-parse', 'HEAD']);

/** `local` for this machine's stack, else the deployed host's name (OPS_USECASE_BASE_URL). */
export function runPlace(env: NodeJS.ProcessEnv): string {
  const base = env[BASE_URL_VAR];
  if (!base) return 'local';
  try {
    return new URL(base).hostname || 'deployed';
  } catch {
    return 'deployed';
  }
}

/** This repo's worktrees with their evidence folders, so `list --branch` sees runs made on any branch on this machine. */
function evidenceSources(root: string): { branch?: string; evidence: string }[] {
  const out = gitOut(root, ['worktree', 'list', '--porcelain']) ?? '';
  const trees = out.split('\n\n').flatMap((block) => {
    const path = /^worktree (.+)$/m.exec(block)?.[1];
    const branch = /^branch refs\/heads\/(.+)$/m.exec(block)?.[1];
    return path ? [{ branch, evidence: process.env.OPS_EVIDENCE_DIR ?? join(path, '.logs', 'usecases') }] : [];
  });
  const seen = new Set<string>();
  return (trees.length ? trees : [{ evidence: evidenceRoot(root) }]).filter((t) => !seen.has(t.evidence) && seen.add(t.evidence));
}

/** An area is a service folder; "agents" means agents-service. */
function resolveArea(root: string, area: string): string {
  for (const name of [area, `${area}-service`]) if (existsSync(join(root, 'services', name))) return name;
  throw new Error(`no area ${area}; areas are ${readdirSync(join(root, 'services'), { withFileTypes: true }).filter((d) => d.isDirectory()).map((d) => d.name).join(', ')}`);
}

export async function main(argv: string[], root: string): Promise<number> {
  const [cmd = 'list', ...rest] = argv;
  try {
    if (cmd === 'add') {
      const [area, title] = rest;
      if (!area || !title) {
        console.error('usage: add <area> "<short title>" [--layers api,sdk,cli]');
        return EXIT.usage;
      }
      const registry = loadRegistry(root);
      const made = scaffold(root, registry, resolveArea(root, area), title, (flag(rest, 'layers') ?? 'api').split(','));
      const path = writeIndex(root, buildIndex(root, loadRegistry(root)));
      console.log(`created ${made.id}, registered it and rebuilt ${path}:\n  ${made.files.join('\n  ')}\nnext: write the steps in the doc, then make usecase-run UC=${made.id}`);
      return EXIT.ok;
    }
    if (cmd === 'new') {
      const [service, title] = rest;
      if (!service || !title) {
        console.error('usage: new <service> "<title>"');
        return EXIT.usage;
      }
      const made = scaffold(root, loadRegistry(root), service, title);
      console.log(`created ${made.id}:\n  ${made.files.join('\n  ')}`);
      return EXIT.ok;
    }
    const registry = loadRegistry(root);
    if (cmd === 'list') {
      const area = rest[0]?.startsWith('--') ? undefined : rest[0];
      const layer = flag(rest, 'layer');
      if (layer && !isLayer(layer)) {
        console.error(`unknown layer ${layer}; one of ${LAYERS.join(', ')}`);
        return EXIT.usage;
      }
      // --branch all reads every worktree's runs; --branch <name> only that branch's; --where local or a host's name.
      const branch = flag(rest, 'branch');
      const where = flag(rest, 'where');
      const scope = {
        sources: branch ? evidenceSources(root) : [{ evidence: evidenceRoot(root) }],
        branch: branch && branch !== 'all' ? branch : undefined,
        where: where && where !== 'all' ? where : undefined,
      };
      console.log(formatList(root, buildIndex(root, registry).filter((r) => inArea(r, area)), layer as Layer | undefined, Date.now(), scope));
      return EXIT.ok;
    }
    if (cmd === 'index') {
      console.log(`wrote ${writeIndex(root, buildIndex(root, registry))}`);
      return EXIT.ok;
    }
    if (cmd === 'update') {
      console.log(updateReport(root, findUseCase(registry, rest[0] ?? '')));
      return EXIT.ok;
    }
    if (cmd === 'run') {
      if (!rest[0]) {
        console.error('usage: run <id> [layer]');
        return EXIT.usage;
      }
      return await test(root, registry, rest[0], rest[1]);
    }
    if (cmd === 'show') {
      const uc = findUseCase(registry, rest[0] ?? '');
      const lines = LAYERS.map((l) => {
        const r = resolveScript(root, uc, l);
        return `  ${l.padEnd(4)} ${r.kind === 'script' || r.kind === 'page' ? r.path : r.reason}${uc.layers.includes(l) ? '' : ' (not required)'}`;
      });
      console.log(`${uc.id} ${uc.title}\n  service ${uc.service} · status ${uc.status}\n${lines.join('\n')}`);
      return EXIT.ok;
    }
    if (cmd === 'coverage') {
      const service = rest[0];
      const services = service ? [service] : [...new Set(registry.map((u) => u.service))];
      console.log(services.map((s) => formatCoverage(s, coverage(root, registry, s))).join('\n\n'));
      return EXIT.ok;
    }
    if (cmd === 'extract') {
      if (!rest[0]) {
        console.error('usage: extract <id>');
        return EXIT.usage;
      }
      console.log(`wrote the page's code, one file per tab:\n  ${extract(root, rest[0]).join('\n  ')}`);
      return EXIT.ok;
    }
    if (cmd === 'test') return await test(root, registry, flag(rest, 'uc'), flag(rest, 'layer'));
    if (cmd === 'watch') {
      // One ui use case on the ports and in the Chrome make usecase-watch names; refused before anything starts.
      const uc = flag(rest, 'uc');
      if (!uc || (flag(rest, 'layer') ?? 'ui') !== 'ui') {
        console.error('usage: make usecase-watch UC=<id> LAYER=ui [KEEP=1]');
        return EXIT.usage;
      }
      return await watch(process.env, WATCH_DEPS, () => test(root, registry, uc, 'ui'));
    }
    if (cmd === 'report') {
      const ucId = flag(rest, 'uc');
      const targets = ucId ? [findUseCase(registry, ucId)] : registry.filter((uc) => storiesOf(root, uc).stories.length);
      console.log(targets.length ? report(root, targets) : 'no use case has a Stories table yet');
      return EXIT.ok;
    }
    console.error(`unknown command ${cmd}; one of list, index, extract, add, update, run, show, test, report, coverage, new`);
    return EXIT.usage;
  } catch (e) {
    if (e instanceof RegistryError || e instanceof StoryError) {
      console.error(e.message);
      return EXIT.usage;
    }
    throw e;
  }
}
