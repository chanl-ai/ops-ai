// Where a use case runs and as whom. One URL picks the stack; the people are the stack's known sign-ins: the dev
// seed's people on a local stack or preview, the role accounts on staging. Nothing here starts a stack.
import { readFileSync } from 'node:fs';
import { callPython } from '../bridge.mjs';
import { randomBytes } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';

const HERE = fileURLToPath(new URL('.', import.meta.url));
export const ROOT = join(HERE, '../../..');
export const notice = join(ROOT, 'services/agents-service/tests/fixtures/mailbox/levy_notice_smudged.pdf');

const PORTS = { platform: 8710, agents: 8700, tools: 8720, kb: 8740, files: 8750, documents: 8760 } as const;
export type Service = keyof typeof PORTS;
// The people a story names, by the role each holds: the dev seed's on a local stack, the role accounts on staging.
export const ROLE_OF = { James: 'builder', Maya: 'approver', Priya: 'admin', Rohan: 'viewer' } as const;
export type Persona = keyof typeof ROLE_OF;
type Person = { email: string; password: string; team: string };

export type Target = {
  kind: 'local' | 'staging'; console: string; services: Record<Service, string>; prefix: string;
  people: Record<Persona, Person>; model: 'stand-in' | 'unknown';
};
export type Run = { runId: string; status: string; fileId: string; extractionId: string };
export type Facts = {
  run: string; outcome?: string; values: Record<string, unknown>; corrections: any[]; cases: any[]; errors: any[];
};
export interface Layer {
  publishCopy(): Promise<{ workflowId: string; typeId: string; stage: string }>;
  sendNotice(workflowId: string): Promise<Run>;
  correctAndApprove(run: Run, field: string, value: string): Promise<{ decided: string; edited: Record<string, unknown> }>;
  facts(run: Run, settle?: boolean): Promise<Facts>;
  teardown(ids: { runIds: string[]; workflowIds?: string[]; fileIds?: string[]; typeId?: string }): Promise<{ leftBehind: string[] }>;
}

// The dev seed names one person per role; that file is the only place the emails are written.
const DEV_ROLES = JSON.parse(readFileSync(join(ROOT, 'services/platform-service/seed/dev-roles.json'), 'utf8'));
const LOCAL_PEOPLE = Object.fromEntries(Object.entries(ROLE_OF).map(([p, role]) => [p, DEV_ROLES[role]])) as Record<Persona, string>;

// UC_URL is the console of the stack to run on. A staging URL signs in as the role accounts; any other is a local
// stack or a preview, whose services answer at their base port plus the console's offset from 3016.
export function target(): Target {
  const console = (process.env.UC_URL ?? 'http://localhost:3016').replace(/\/$/, '');
  // The run prefix every record a story makes carries: uc, four digits, four hex.
  const prefix = `uc${String(Math.floor(Math.random() * 1e4)).padStart(4, '0')}${randomBytes(2).toString('hex')}`;
  // run.mjs names the kind after checking the URL (targets.mjs). A URL with no kind is refused here too, so a direct
  // Playwright run can never send the dev seed's password to a host that is not this machine.
  const kind = process.env.UC_TARGET || (process.env.UC_URL ? '' : 'local');
  const deployed = Object.fromEntries(Object.keys(PORTS).map((s) => [s, `${console}/api/${s}`])) as Target['services'];
  if (kind === 'staging') {
    return { kind: 'staging', console, services: deployed, prefix, people: python('staging_people', { roles: ROLE_OF }), model: 'unknown' };
  }
  if (kind === 'users') {
    const file = JSON.parse(readFileSync(process.env.UC_USERS ?? '', 'utf8'));
    const people = Object.fromEntries(Object.keys(ROLE_OF).map((p) => {
      const who = file.people?.[p];
      // Only a UC_PASSWORD_ variable, so a users file cannot send another secret (a cloud key) to its host.
      if (who && !/^UC_PASSWORD_[A-Z0-9_]+$/.test(who.passwordEnv ?? '')) {
        throw new Error(`${process.env.UC_USERS}: ${p}'s passwordEnv must be a UC_PASSWORD_ variable`);
      }
      const password = who && process.env[who.passwordEnv];
      if (!who || !password) throw new Error(`${process.env.UC_USERS}: ${p} needs an email, a team and a set ${who?.passwordEnv ?? 'passwordEnv'}`);
      return [p, { email: who.email, password, team: who.team }];
    })) as Target['people'];
    return { kind: 'staging', console, services: deployed, prefix, people, model: 'unknown' };
  }
  if (kind !== 'local' || !['localhost', '127.0.0.1'].includes(new URL(console).hostname)) {
    throw new Error(`${console} is not a known target; run it through make uc, which names the users file to add`);
  }
  const offset = Number(new URL(console).port) - 3016;
  const services = Object.fromEntries(Object.entries(PORTS).map(([s, p]) => [s, `http://127.0.0.1:${p + offset}`])) as Target['services'];
  const password = process.env.UC_PASSWORD ?? 'northfield-demo';
  const people = Object.fromEntries(Object.entries(LOCAL_PEOPLE).map(([k, email]) => [k, { email, password, team: 'team_ops' }])) as Target['people'];
  // A preview reaches its own stand-in model (scripts/stack.sh unsets the laptop's model settings on an offset); the
  // :3016 stack may be bound to a real one, so model steps run there only when UC_MODEL=stand-in says otherwise.
  const model = offset !== 0 || process.env.UC_MODEL === 'stand-in' ? 'stand-in' : 'unknown';
  return { kind: 'local', console, services, prefix, people, model };
}

// The passwords go to the bridge in its environment only (bridge.mjs).
export function python(command: string, args: object): any {
  return callPython(command, args, { py: join(ROOT, '.venv/bin/python'), script: join(HERE, 'sdk_py.py'), cwd: ROOT });
}
