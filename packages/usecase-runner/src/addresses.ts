// The local addresses a use case script asks for instead of building one from a literal port: the mail side services,
// the run's database and the shared stack `make up` started. The rules and the ports are make/env.mk's (`mail_port`,
// `port`, OPS_INFRA) and scripts/api_as.py's (`addresses`); docs/usecases/lib/usecase_harness.py holds the same for
// Python scripts (`side_port`, `pg_url`, `service_url`). The environment is read at each call.

import { pgUrl as runPgUrl } from './isolation.ts';

const SIDE_PORTS: Record<string, [variable: string, base: number]> = {
  'greenmail-smtp': ['OPS_GREENMAIL_SMTP_PORT', 3025],
  'greenmail-imap': ['OPS_GREENMAIL_IMAP_PORT', 3143],
  'mailpit-smtp': ['OPS_MAILPIT_SMTP_PORT', 1025],
  'mailpit-http': ['OPS_MAILPIT_HTTP_PORT', 8025],
};

const STACK_PORTS: Record<string, [variable: string, base: number]> = {
  platform: ['OPS_PLATFORM_PORT', 8710],
  agents: ['OPS_AGENTS_PORT', 8700],
  tools: ['OPS_TOOLS_PORT', 8720],
  kb: ['OPS_KB_PORT', 8740],
  files: ['OPS_FILES_PORT', 8750],
  documents: ['OPS_DOCUMENTS_PORT', 8760],
  models: ['OPS_MODELS_PORT', 8730],
  console: ['OPS_CONSOLE_PORT', 3016],
  // The converter worker `make converter-up` runs beside the stack.
  converter: ['OPS_CONVERTER_PORT', 8780],
};

const offset = (): number => Number(process.env.OPS_PORT_OFFSET || 0);

function known(table: Record<string, [string, number]>, name: string, what: string): [string, number] {
  const row = table[name];
  if (!row) throw new Error(`${what} '${name}' is not one of ${Object.keys(table).join(', ')}`);
  return row;
}

/**
 * The port of a mail side service (`greenmail-smtp`, `greenmail-imap`, `mailpit-smtp`, `mailpit-http`): its variable
 * when set; the base port on OPS_INFRA=shared, where an offset stack reuses the default stack's containers; else the
 * base plus a tenth of OPS_PORT_OFFSET.
 */
export function sidePort(name: string): number {
  const [variable, base] = known(SIDE_PORTS, name, 'side service');
  if (process.env[variable]) return Number(process.env[variable]);
  return process.env.OPS_INFRA === 'shared' ? base : base + Math.floor(offset() / 10);
}

/**
 * The URL of database `db` (the run's own by default) for a client such as psql, by the runner's one rule
 * (`pgUrl` in isolation.ts): the side container on OPS_INFRA=external, else this machine's PostgreSQL on OPS_PG_PORT.
 */
export function pgUrl(db: string = process.env.OPS_USECASE_DB ?? 'ops_usecase'): string {
  return runPgUrl(db, 'postgresql');
}

/**
 * Where `service` of the shared local stack answers (the stack `make up` started, never one the run starts): its port
 * variable when set, else the default port plus OPS_PORT_OFFSET. The console is named as a browser reaches it.
 */
export function stackUrl(service: string): string {
  const [variable, base] = known(STACK_PORTS, service, 'service');
  return `http://${service === 'console' ? 'localhost' : '127.0.0.1'}:${process.env[variable] || base + offset()}`;
}
