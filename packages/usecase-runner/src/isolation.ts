// What one `test` run owns so that runs from different sessions never meet: its own database and its own ports. A
// value the caller set explicitly is used as given; anything unset is chosen here, per run.
import { spawn } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { createServer } from 'node:net';
import { join } from 'node:path';

export const PORT_VARS = ['OPS_USECASE_AGENTS_PORT', 'OPS_USECASE_TOOLS_PORT', 'OPS_USECASE_MODELS_PORT', 'OPS_USECASE_CONSOLE_PORT', 'OPS_USECASE_PLATFORM_PORT', 'OPS_USECASE_PLATFORM_INTERNAL_PORT', 'OPS_USECASE_KB_PORT', 'OPS_USECASE_FAKE_OPENAI_PORT', 'OPS_USECASE_FILES_PORT', 'OPS_USECASE_DOCUMENTS_PORT', 'OPS_USECASE_EMBED_PORT', 'OPS_USECASE_IDP_PORT', 'OPS_USECASE_RUNNER_PORT'] as const;
export const DB_VAR = 'OPS_USECASE_DB';
/** A deployed host's origin: the api scripts call it instead of starting a stack of their own. */
export const BASE_URL_VAR = 'OPS_USECASE_BASE_URL';

function externalHostPort(env: NodeJS.ProcessEnv): string {
  try {
    return new URL((env.OPS_DATABASE_URL ?? '').replace(/^[^:]+/, 'http')).host || 'postgres:5432';
  } catch {
    return 'postgres:5432';
  }
}

/** The URL of database `db` by make/env.mk's rule: the devcontainer's side container (OPS_INFRA=external,
 * `postgres:5432`), or this machine's compose PostgreSQL on OPS_PG_PORT. */
export function pgUrl(db: string, driver = 'postgresql+asyncpg', env: NodeJS.ProcessEnv = process.env): string {
  // The side container's address is whatever OPS_DATABASE_URL names: `postgres:5432` in the devcontainer, `localhost:5477`
  // on a hosted runner, where no `postgres` name resolves.
  if (env.OPS_INFRA === 'external') return `${driver}://ops:ops@${externalHostPort(env)}/${db}`;
  // `infra_port`: 5477 plus OPS_PORT_OFFSET, and the base on OPS_INFRA=shared, where an offset stack reuses the default
  // stack's PostgreSQL.
  const port = env.OPS_PG_PORT ?? 5477 + (env.OPS_INFRA === 'shared' ? 0 : Number(env.OPS_PORT_OFFSET || 0));
  return `${driver}://ops:ops@localhost:${port}/${db}`;
}
// The local stack's default ports (make/env.mk). A run never takes one, even when the OS offers it.
const STACK_VARS = ['OPS_CONSOLE_PORT', 'OPS_CONSOLE_RUNTIME_PORT', 'OPS_AGENTS_PORT', 'OPS_TOOLS_PORT', 'OPS_KB_PORT', 'OPS_OPA_PORT', 'OPS_PG_PORT', 'OPS_PLATFORM_PORT', 'OPS_PLATFORM_INTERNAL_PORT', 'OPS_FILES_PORT', 'OPS_DOCUMENTS_PORT'];
const STACK_DEFAULTS = [3016, 3017, 8700, 8720, 8740, 8181, 5477, 8710, 8711, 8750, 8760];

/** Each slot of scripts/at-most.py owns 1000 ports from 20000 (below the OS's ephemeral range), so runs side by side
 * never pick the same one between choosing and binding it. */
const SLOT_PORTS = 1000;
const SLOT_BASE = 20000;

function slotPort(slot: number): Promise<number> {
  const tryPort = (left: number): Promise<number> =>
    new Promise((done, fail) => {
      if (left === 0) return fail(new Error(`no free port in slot ${slot}'s range`));
      const port = SLOT_BASE + slot * SLOT_PORTS + Math.floor(Math.random() * SLOT_PORTS);
      const s = createServer();
      s.once('error', () => done(tryPort(left - 1)));
      s.listen(port, '127.0.0.1', () => s.close(() => done(port)));
    });
  return tryPort(100);
}

function freePort(): Promise<number> {
  const slot = Number(process.env.OPS_SLOT_INDEX);
  if (process.env.OPS_SLOT_INDEX && Number.isInteger(slot) && slot >= 0 && slot < 10) return slotPort(slot);
  return new Promise((done, fail) => {
    const s = createServer();
    s.once('error', fail);
    s.listen(0, '127.0.0.1', () => {
      const port = (s.address() as { port: number }).port;
      s.close(() => done(port));
    });
  });
}

export interface RunResources {
  env: NodeJS.ProcessEnv;
  /** The database this run created a name for and drops at the end; undefined when the caller named one. */
  ownedDb?: string;
}

/** The child environment with every unset OPS_USECASE_* filled with this run's own value. */
export async function isolate(env: NodeJS.ProcessEnv): Promise<RunResources> {
  const out: NodeJS.ProcessEnv = { ...env };
  // Nothing starts on this machine, so there is no port to choose and no database to make or drop.
  if (env[BASE_URL_VAR]) return { env: out };
  const taken = new Set<number>([...STACK_DEFAULTS, ...STACK_VARS.map((k) => Number(env[k])).filter(Number.isInteger)]);
  for (const k of PORT_VARS) if (env[k]) taken.add(Number(env[k]));
  for (const k of PORT_VARS) {
    if (env[k]) continue;
    let port = await freePort();
    while (taken.has(port)) port = await freePort();
    taken.add(port);
    out[k] = String(port);
  }
  if (env[DB_VAR]) return { env: out };
  const name = runDatabaseName();
  out[DB_VAR] = name;
  return { env: out, ownedDb: name };
}

/** A database name this run owns; the scripts' scripted server creates it on first use (CREATE DATABASE when missing).
 * The shape is what scripts/scratch_db_sweep.py and `make usecase-reset` drop. */
export function runDatabaseName(): string {
  return `ops_usecase_r${process.pid}_${randomBytes(3).toString('hex')}`;
}

const DROP = `
import asyncio, sys, asyncpg
async def main():
    c = await asyncpg.connect(sys.argv[2])
    try:
        await c.execute(f'DROP DATABASE IF EXISTS "{sys.argv[1]}" WITH (FORCE)')
    finally:
        await c.close()
asyncio.run(main())
`;

/** Drops a database this run created, through the agents-service project (it holds asyncpg). */
export function dropDatabase(root: string, env: NodeJS.ProcessEnv, name: string): Promise<boolean> {
  return new Promise((done) => {
    const argv = ['run', '--quiet', '--directory', join(root, 'services/agents-service'), 'python', '-c', DROP, name, pgUrl('postgres', 'postgresql', env)];
    const child = spawn('uv', argv, { env, stdio: ['ignore', 'ignore', 'inherit'] });
    child.on('error', () => done(false));
    child.on('close', (code) => done(code === 0));
  });
}

/** Drops the scratch databases of runs that are over (scripts/scratch_db_sweep.py), before this run makes its own, so a
 * run that was killed leaves its database for one run at most. A sweep that fails only warns. */
export function sweepFinished(root: string, env: NodeJS.ProcessEnv): Promise<boolean> {
  return new Promise((done) => {
    const argv = ['run', '--quiet', '--project', root, 'python', join(root, 'scripts/scratch_db_sweep.py')];
    const child = spawn('uv', argv, { env, stdio: ['ignore', 'inherit', 'inherit'] });
    child.on('error', () => done(false));
    child.on('close', (code) => done(code === 0));
  });
}

/** Rebuilds a database the caller named when any migration chain it records is not this checkout's head
 * (docs/usecases/lib/usecase_db.py): migrating a use-case database in place stops every script at start on a row the
 * newer chain refuses. A database the run names itself is new and is never passed here. A failure only warns. */
export function rebuildIfStale(root: string, env: NodeJS.ProcessEnv, name: string): Promise<boolean> {
  return new Promise((done) => {
    const argv = ['run', '--quiet', '--project', root, 'python', join(root, 'docs/usecases/lib/usecase_db.py'), pgUrl(name, 'postgresql+asyncpg', env)];
    const child = spawn('uv', argv, { env, stdio: ['ignore', 'inherit', 'inherit'] });
    child.on('error', () => done(false));
    child.on('close', (code) => done(code === 0));
  });
}
