/**
 * `OpsAI`: the core nouns by name, the Apps area in the screen's words (`apps`, `credentials`, `accounts`, `tools`,
 * `resources`, `usage`), `raw` for every other public operation, typed from the services' OpenAPI.
 *
 *   const ops = new OpsAI({ apiKey: 'ok_...', baseUrl: 'https://ops.example.com', team: 'team_claims' });
 *   for await (const agent of ops.agents.list()) console.log(agent);
 *   const started = await ops.runs.start('wf_card_dispute', { input: { account: '123' } });
 *   const run = await ops.runs.wait(started.runId);   // when it ends or stops at a human task
 *   if (run.taskId) await ops.tasks.decide(run.taskId, 'approve');
 */
import type { operations as AgentsOps } from './generated/agents.js';
import { agentsOperations } from './generated/agents-operations.js';
import { refuseLoginIn, withoutAddress } from './address.js';
import { MissingCredential, RunFailed } from './errors.js';
import type { operations as DocumentsOps } from './generated/documents.js';
import { documentsOperations } from './generated/documents-operations.js';
import type { operations as FilesOps } from './generated/files.js';
import { filesOperations } from './generated/files-operations.js';
import type { components as KbTypes, operations as KbOps } from './generated/kb.js';
import { kbOperations } from './generated/kb-operations.js';
import type { operations as PlatformOps } from './generated/platform.js';
import { platformOperations } from './generated/platform-operations.js';
import type { operations as ToolsOps } from './generated/tools.js';
import { toolsOperations } from './generated/tools-operations.js';
import { type CallArgs, type Config, eachPage, type Operation, pageItems, result, type Service, Transport } from './transport.js';
import { type AgentHandle, agentHandle, Agents, based } from './agents.js';
import { Chat } from './chat.js';
import { savedOptions } from './profile.js';
import { Templates } from './templates.js';
import { Workflows } from './workflows.js';
import { Accounts, Apps, Credentials, Egress, Me, Policies, Resources, Secrets, Tools, Usage, Watches, Written } from './words.js';

type PathOf<O> = O extends { parameters: { path: infer P } } ? P : never;
type QueryOf<O> = O extends { parameters: { query?: infer Q } } ? Q : never;
type BodyOf<O> = O extends { requestBody?: { content: { 'application/json': infer B } } } ? B : never;
type OkOf<O> = O extends { responses: infer R }
  ? R extends { 200: { content: { 'application/json': infer J } } }
    ? J
    : R extends { 201: { content: { 'application/json': infer J } } }
      ? J
      : R extends { 202: { content: { 'application/json': infer J } } }
        ? J
        : unknown
  : unknown;
/** What an operation answers, without the `{success, data}` envelope. */
export type DataOf<O> = OkOf<O> extends { data: infer D } ? D : OkOf<O>;
/** An operation's arguments: its path parameters (required when it has any), query, extra headers and body. */
export type ArgsOf<O> = ([PathOf<O>] extends [never] ? { path?: undefined } : { path: PathOf<O> }) & {
  query?: QueryOf<O>;
  headers?: Record<string, string>;
  body?: BodyOf<O>;
  /** Cancels the request; it is not retried after. */
  signal?: AbortSignal;
  /** This call's own limit in place of the client's `timeoutMs`. */
  timeoutMs?: number;
};
export type RawService<Ops> = { [K in keyof Ops]: (args?: ArgsOf<Ops[K]>) => Promise<DataOf<Ops[K]>> };

function rawService<Ops>(t: Transport, service: Service, table: Record<string, Operation>): RawService<Ops> {
  return Object.fromEntries(
    Object.entries(table).map(([id, op]) => [id, (args: CallArgs = {}) => t.call(service, op, args)]),
  ) as RawService<Ops>;
}

/** Every public operation, by service and operationId: `ops.raw.agents.agents_list({ query: { page: 2 } })`. */
export class Raw {
  readonly platform: RawService<PlatformOps>;
  readonly agents: RawService<AgentsOps>;
  readonly tools: RawService<ToolsOps>;
  readonly kb: RawService<KbOps>;
  readonly files: RawService<FilesOps>;
  readonly documents: RawService<DocumentsOps>;
  constructor(t: Transport) {
    this.platform = rawService(t, 'platform', platformOperations);
    this.agents = rawService(t, 'agents', agentsOperations);
    this.tools = rawService(t, 'tools', toolsOperations);
    this.kb = rawService(t, 'kb', kbOperations);
    this.files = rawService(t, 'files', filesOperations);
    this.documents = rawService(t, 'documents', documentsOperations);
  }
}

const TABLES: Record<Service, Record<string, Operation>> = {
  platform: platformOperations, agents: agentsOperations, tools: toolsOperations,
  kb: kbOperations, files: filesOperations, documents: documentsOperations,
};

interface Noun {
  service: Service;
  list?: string;
  get?: string;
  create?: string;
  /** False: the list is one array, whatever the query. */
  paged?: false;
}

/** Which operation each verb of a resource calls; the Python SDK reads the same table (sdk/python/src/ops_ai/_client.py). */
export const NOUNS = {
  teams: { service: 'platform', list: 'teams_list' },
  agents: { service: 'agents', list: 'agents_list', get: 'agents_get', create: 'agents_create' },
  workflows: { service: 'agents', list: 'workflows_list', get: 'workflows_get' },
  threads: { service: 'agents', list: 'threads_list', get: 'threads_state', create: 'threads_create' },
  cases: { service: 'agents', list: 'cases_list', get: 'cases_get', create: 'cases_open' },
  tools: { service: 'tools', list: 'tool_modules_list', get: 'tool_modules_get' },
  knowledge: {
    service: 'kb', list: 'knowledge_bases_list', get: 'knowledge_bases_get',
    create: 'knowledge_bases_create',
  },
  files: { service: 'files', list: 'files_list', get: 'files_get' },
  runs: { service: 'agents', list: 'runs_list_engine', get: 'runs_get_engine' },
  tasks: { service: 'agents', list: 'tasks_list', get: 'tasks_get_review' },
  skills: { service: 'agents', list: 'skills_list', get: 'skills_get', create: 'skills_create' },
  guardrails: { service: 'agents', list: 'guardrails_list', get: 'guardrails_get' },
  widgets: { service: 'agents', list: 'widgets_list', get: 'widgets_get' },
  caseTypes: { service: 'agents', list: 'cases_list_types', get: 'cases_get_type' },
  taskTypes: { service: 'agents', list: 'tasks_list_types', get: 'tasks_get_type' },
} as const satisfies Record<string, Noun>;

export class Resource {
  constructor(
    protected readonly t: Transport,
    protected readonly noun: Noun,
  ) {}

  protected call(verb: 'list' | 'get' | 'create', args: CallArgs): Promise<unknown> {
    const id = this.noun[verb];
    if (!id) throw new TypeError(`${verb} is not offered here; use ops.raw.${this.noun.service}`);
    return this.t.call(this.noun.service, TABLES[this.noun.service][id]!, args);
  }

  /** Every item, page after page, whichever paging the route uses. */
  list(query: Record<string, unknown> = {}): AsyncGenerator<any> {
    if (this.noun.paged === false) return this.once(query);
    return eachPage((page) => this.call('list', { query: page }), query);
  }

  private async *once(query: Record<string, unknown>): AsyncGenerator<any> {
    yield* pageItems(await this.call('list', { query }))[0];
  }

  get(id: string): Promise<any> {
    const op = TABLES[this.noun.service][this.noun.get ?? '']!;
    return this.call('get', { path: { [op.pathParams[0]!]: id } });
  }

  create(body: unknown): Promise<any> {
    return this.call('create', { body });
  }
}

/** What a skill's draft holds, as `skills.saveDraft` names them. */
export const SKILL_KEYS = [
  'name', 'useWhen', 'loading', 'instructions', 'toolIds', 'knowledgeBases', 'guardrails', 'refusal', 'inputs', 'parts',
  'notWhen', 'steps', 'exit', 'returns', 'success',
] as const;

export type ReferenceQuery = { kind?: string; cursor?: string; limit?: number; ids?: string[] };

export class Skills extends Resource {
  constructor(t: Transport, private readonly raw: Raw) {
    super(t, NOUNS.skills);
  }

  /** Saves `fields` (any of SKILL_KEYS) as the skill's draft. `base` is the skill as last read, naming the copy the change was made on; left out, the skill is read first. A save from an older copy is refused with `stale_base`. */
  async saveDraft(id: string, fields: Record<string, unknown>, { note = '', base }: { note?: string; base?: { version: number; digest?: string | null } } = {}) {
    const read = base?.digest ? base : await this.get(id);
    const body = Object.fromEntries(SKILL_KEYS.filter((k) => k in fields).map((k) => [k, fields[k]]));
    return this.raw.agents.skills_save_draft({ path: { skill_id: id }, body: based({ ...body, note }, read) as never });
  }

  /** Asks to publish the newest draft. A skill that cannot be published is refused with `cannot_request`, and the error's details name each problem and the step it is on. */
  publish(id: string, note = '') {
    return this.raw.agents.skills_request_publish({ path: { skill_id: id }, body: { note } });
  }

  /** What the skill's steps can mention with @, grouped by kind. `ids` (`kind:id` each) answers the labels of what a saved text names. */
  references(search: string, forSkill: string, query: ReferenceQuery = {}) {
    return this.raw.agents.agents_references_search({ query: { ...query, forSkill, search: search || undefined } as never });
  }
}

export class Threads extends Resource {
  constructor(t: Transport, noun: Noun, private readonly raw: Raw) {
    super(t, noun);
  }

  /** A thread's channel messages. A person who cannot read the thread gets NotFound, as for another team's. */
  inbox(threadId: string): Promise<any> {
    return this.raw.agents.threads_get_inbox({ path: { thread_id: threadId } });
  }
}

/** A run is over in these states; `waiting` means it stopped at a step that waits on a person or another system. */
export const TERMINAL = ['succeeded', 'failed', 'cancelled'] as const;

type RunDetail = DataOf<AgentsOps['runs_get_engine']>;
/** A run, with `taskId` when it waits on a human task, so the next call is `tasks.decide`. */
export type WaitedRun = RunDetail & { taskId?: string };

export class Runs extends Resource {
  constructor(t: Transport, private readonly raw: Raw) {
    super(t, NOUNS.runs);
  }

  /** Starts a run of the workflow's current version; `fields` takes `version`, `runKey` and `mode`. */
  start(workflowId: string, options: { input?: Record<string, unknown>; [field: string]: unknown } = {}) {
    const { input, ...fields } = options;
    return this.raw.agents.runs_start_engine({ body: { workflowId, input: input ?? {}, ...fields } as never });
  }

  /** The run once it has ended or stopped at a human task (then `taskId` names the task). `check: true` throws
   * RunFailed for a failed run instead of returning it. */
  async wait(runId: string, { timeoutMs = 600_000, intervalMs = 1000, check = false } = {}): Promise<WaitedRun> {
    const deadline = Date.now() + timeoutMs;
    for (;;) {
      const run = await this.raw.agents.runs_get_engine({ path: { run_id: runId } });
      if ((TERMINAL as readonly string[]).includes(run.status) || run.status === 'waiting') {
        if (check && run.status === 'failed') throw new RunFailed(run as never);
        const task = (run.waiting?.payload as { review_id?: string } | undefined)?.review_id;
        return task ? { ...run, taskId: task } : run;
      }
      if (Date.now() > deadline) throw new Error(`run ${runId} is still ${run.status} after ${timeoutMs / 1000}s`);
      await new Promise((r) => setTimeout(r, intervalMs));
    }
  }

  /** The run's events as they happen, until it ends or waits. */
  stream(runId: string, after?: string) {
    const op = agentsOperations.runs_engine_events;
    return this.t.stream('agents', op, { path: { run_id: runId }, query: { after, follow: true } });
  }

  cancel(runId: string) {
    return this.raw.agents.runs_cancel_engine({ path: { run_id: runId } });
  }

  /** Queues a Stuck run again from its last recorded step; nothing it sent is sent again. */
  retry(runId: string) {
    return this.raw.agents.runs_retry_engine({ path: { run_id: runId } });
  }

  /** Queues a Failed or Stuck run again from its failed step, on the version it started on. */
  redrive(runId: string) {
    return this.raw.agents.runs_redrive_engine({ path: { run_id: runId } });
  }

  /** Redrives or cancels every run the filter matches; returns the runs changed and those skipped. */
  bulk(
    action: 'redrive' | 'cancel',
    filter: { workflowId?: string; kind?: string; code?: string; createdFrom?: string; createdTo?: string } = {},
  ) {
    return this.raw.agents.runs_bulk_engine({ body: { action, filter } });
  }

  /** Starts the run of an email the mailbox listener set aside, under the email's own run key. */
  runSetAsideEmail(eventId: string) {
    return this.raw.agents.runs_set_aside_email({ path: { event_id: eventId } });
  }
}

type JobFilters = NonNullable<NonNullable<Parameters<Raw['platform']['jobs_list']>[0]>['query']>;

/**
 * Background jobs of every service, as the Jobs page lists them. A retry or cancel is sent once and never tried again
 * on its own: after an error, read the job before asking again.
 */
export class Jobs {
  constructor(private readonly raw: Raw) {}

  /**
   * One page, newest first; `team: 'all'` asks for every team's. `unreachable` names the services that did not answer,
   * whose jobs are missing.
   */
  list(filters: JobFilters = {}) {
    return this.raw.platform.jobs_list({ query: filters });
  }

  /** The acting team's running and stuck jobs, and those that failed in the last 24 hours. */
  counts() {
    return this.raw.platform.jobs_counts();
  }

  get(jobId: string) {
    return this.raw.platform.jobs_get({ path: { job_id: jobId } });
  }

  /** Tries a failed or stuck job again; answers the job as it is now. */
  retry(jobId: string) {
    return this.raw.platform.jobs_retry({ path: { job_id: jobId } });
  }

  /** Stops a job that has not ended; answers the job as it is now. */
  cancel(jobId: string) {
    return this.raw.platform.jobs_cancel({ path: { job_id: jobId } });
  }
}

/** Human tasks. The API calls them reviews (`reviews_*`); the console and this SDK say task. */
export class Tasks extends Resource {
  constructor(t: Transport, private readonly raw: Raw) {
    super(t, NOUNS.tasks);
  }

  /** Sends one of the actions the task offers. The approval token is the server's to issue; nothing here makes one. */
  decide(taskId: string, decision: string, fields: { reason?: string; [field: string]: unknown } = {}) {
    return this.raw.agents.tasks_decide({ path: { thread_id: taskId }, body: { decision, ...fields } as never });
  }

  /**
   * Approves a task, such as a write an agent's chat held (`decision` is the action the task offers; a task that
   * declares none is approved with 'approved'). A write asks the approver to confirm it is them first;
   * given the approver's `password`, the step-up is made and the approval retried. `approvalId` (the task's) names
   * the approval meant: 409 `approval_changed` when it is no longer the task's latest, 409 `already_decided` when
   * the latest was decided otherwise; the same decision again answers 200.
   */
  async approve(
    taskId: string,
    { decision = 'approved', password, reason, approvalId }: { decision?: string; password?: string; reason?: string; approvalId?: string } = {},
  ) {
    const named = approvalId ? { approvalId } : {};
    try {
      return await this.decide(taskId, decision, { reason, ...named });
    } catch (error) {
      if ((error as { code?: string }).code !== 'step_up_required' || password === undefined) throw error;
    }
    const minted = (await this.raw.platform.auth_step_up({ body: { password } as never })) as { token?: string };
    return this.decide(taskId, decision, { reason, stepUpToken: String(minted.token ?? ''), ...named });
  }
}

export class Files extends Resource {
  /** The team's watched folders (Files > Watched folders). */
  readonly watches: Watches;
  /** Documents written section by section. */
  readonly written: Written;

  constructor(t: Transport, private readonly raw: Raw) {
    super(t, NOUNS.files);
    this.watches = new Watches(raw);
    this.written = new Written(raw);
  }

  /**
   * Uploads bytes the way the console does: a ticket, the bytes, then complete. The ticket is asked under a key made
   * from the bytes, purpose, type and name, the same key the Python SDK gives, so the same upload again answers with
   * the file already stored. The same bytes under another name or type answer with that file too, under its first
   * name: a team keeps one copy, and a second only when one of the two is a knowledge file. A caller that deletes its
   * files after each run names its own `idempotencyKey` per run.
   */
  async upload(
    name: string,
    content: Uint8Array<ArrayBuffer>,
    { mime, purpose, idempotencyKey }: { mime: string; purpose: string; idempotencyKey?: string },
  ) {
    const digest = await sha256(content);
    const key = await sha256(new TextEncoder().encode(`${digest}\n${purpose}\n${mime}\n${name}`));
    const ticket = (await this.raw.files.files_create_upload({
      body: { name, size: content.byteLength, mime, purpose, digest } as never,
      headers: { 'Idempotency-Key': idempotencyKey ?? `sdk-${key.slice(0, 32)}` },
    })) as { fileId: string; uploadUrl?: string; headers?: Record<string, string> };
    const { uploadUrl } = ticket;
    if (uploadUrl) {
      await withoutAddress(uploadUrl, async () => {
        const put = await fetch(uploadUrl, {
          method: 'PUT',
          headers: { ...this.t.headers(), ...(ticket.headers ?? {}) },
          body: content,
        });
        if (put.status !== 409) await result(put); // 409: an earlier call stored these bytes under the same key
      });
    }
    const done = (await this.raw.files.files_complete_upload({ path: { file_id: ticket.fileId } })) as Record<string, unknown>;
    return (done.file as Record<string, unknown> | undefined) ?? done;
  }
}

async function sha256(bytes: Uint8Array<ArrayBuffer>): Promise<string> {
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  return Array.from(hash, (b) => b.toString(16).padStart(2, '0')).join('');
}

type SyncRun = KbTypes['schemas']['SyncRun'];
type SkippedSource = KbTypes['schemas']['SkippedSource'];

export class Knowledge extends Resource {
  constructor(t: Transport, private readonly raw: Raw) {
    super(t, NOUNS.knowledge);
  }

  search(body: ArgsOf<KbOps['knowledge_bases_search']>['body']) {
    return this.raw.kb.knowledge_bases_search({ body });
  }

  /** A knowledge base, as Knowledge > New knowledge base makes one. */
  addBase(name: string, fields: Omit<ArgsOf<KbOps['knowledge_bases_create']>['body'], 'name'> = {}) {
    return this.raw.kb.knowledge_bases_create({ body: { ...fields, name } as never });
  }

  /** A source feeding the given knowledge bases. A `push` source (the default) takes items through `push`. */
  addSource(name: string, kbIds: string[], fields: { type?: string } & Record<string, unknown> = {}) {
    return this.raw.kb.sources_create({ body: { type: 'push', ...fields, name, kbIds } as never });
  }

  /** A written page; the same title saves a new version. */
  addPage(kbId: string, title: string, text: string) {
    return this.raw.kb.knowledge_bases_add_page({ path: { kb_id: kbId }, body: { title, text } as never });
  }

  /** Puts one item into a push source. The same name and text again answers `unchanged`. */
  push(sourceId: string, name: string, item: { title: string; text: string } & Record<string, unknown>) {
    return this.raw.kb.sources_put_item({ path: { source_id: sourceId }, body: { ...item, name } as never });
  }

  /**
   * Syncs every source of the base (`failedOnly`: reads only its failed documents again). `runs` holds the run of each
   * source it synced; `skipped`, each it could not sync now, with the `reason`.
   */
  async refresh(kbId: string, { failedOnly = false }: { failedOnly?: boolean } = {}): Promise<{ runs: SyncRun[]; skipped: SkippedSource[] }> {
    const op = kbOperations[failedOnly ? 'knowledge_bases_retry_failed' : 'knowledge_bases_refresh'];
    const answer = (await this.t.call('kb', op as Operation, { path: { kb_id: kbId }, whole: true })) as { data: SyncRun[]; skipped?: SkippedSource[] };
    return { runs: answer.data, skipped: answer.skipped ?? [] };
  }

  /** A document's card: type, author, date, a summary and the claims it makes, each with the page that states it. `status` is `none` with a `reason` when no card was written for the current version. */
  card(itemId: string) {
    return this.raw.kb.items_get_card({ path: { item_id: itemId } });
  }

  /** What was read from one page of a document's file (the first unless `page` is given), by section, each paragraph with its places on the page, and every page's summary. */
  text(itemId: string, page?: number) {
    return this.raw.kb.items_get_text({ path: { item_id: itemId }, query: page ? { page } : {} });
  }
}

const LOCAL_HOSTS = new Set(['127.0.0.1', 'localhost', '[::1]']);

/** A profile marked `anonymous` carries no credential, which only a dev-auth stack accepts: any other server would take
 * the team header at its word. Every address the profile reaches must therefore be this machine's. */
function requireLocal(profile: string, addresses: string[]): void {
  for (const address of addresses) {
    if (!address) continue;
    let host = '';
    try {
      host = new URL(address).hostname;
    } catch {
      // An address that does not parse is not local.
    }
    if (!LOCAL_HOSTS.has(host)) {
      throw new MissingCredential(
        `Profile ${profile} is anonymous, which only a local dev stack accepts, and one of its addresses is not local: run \`opsai login\` for a deployed install.`,
      );
    }
  }
}

export class OpsAI {
  readonly config: Config;
  readonly raw: Raw;
  readonly teams: Resource;
  readonly agents: Agents;
  readonly chat: Chat;
  readonly workflows: Workflows;
  readonly threads: Threads;
  readonly cases: Resource;
  readonly skills: Skills;
  readonly guardrails: Resource;
  readonly widgets: Resource;
  readonly caseTypes: Resource;
  readonly taskTypes: Resource;
  readonly tools: Tools;
  readonly secrets: Secrets;
  readonly egress: Egress;
  readonly policies: Policies;
  readonly knowledge: Knowledge;
  readonly files: Files;
  readonly runs: Runs;
  readonly jobs: Jobs;
  readonly tasks: Tasks;
  // The Apps area in the screen's words.
  readonly apps: Apps;
  readonly credentials: Credentials;
  readonly accounts: Accounts;
  readonly resources: Resources;
  readonly templates: Templates;
  readonly usage: Usage;
  readonly me: Me;

  /**
   * The client's settings come from `options` alone: a credential (`apiKey`, `accessToken`, `session`, or a `fetch` that
   * carries one, as the console's does) and the `baseUrl`. Nothing is read from OPS_* variables or the saved login;
   * `OpsAI.fromLogin()` reads the login `opsai login` saved.
   */
  constructor(options: Partial<Config> = {}) {
    if (!(options.apiKey || options.accessToken || options.session || options.fetch)) {
      throw new MissingCredential(
        'No credential: pass apiKey (or accessToken), or use OpsAI.fromLogin() for the login that `opsai login` saved. OPS_* variables are not read.',
      );
    }
    if (!options.baseUrl) throw new TypeError("No Ops AI address: pass baseUrl, as in baseUrl: 'https://ops.example.com'");
    refuseLoginIn(options.baseUrl, ...Object.values(options.services ?? {}));
    this.config = { ...options, baseUrl: options.baseUrl, services: { ...options.services } };
    const t = new Transport(this.config);
    this.raw = new Raw(t);
    this.teams = new Resource(t, NOUNS.teams);
    this.threads = new Threads(t, NOUNS.threads, this.raw);
    this.cases = new Resource(t, NOUNS.cases);
    this.skills = new Skills(t, this.raw);
    this.guardrails = new Resource(t, NOUNS.guardrails);
    this.widgets = new Resource(t, NOUNS.widgets);
    this.caseTypes = new Resource(t, NOUNS.caseTypes);
    this.taskTypes = new Resource(t, NOUNS.taskTypes);
    this.apps = new Apps(this.raw);
    this.tools = new Tools(this.raw, this.apps, new Resource(t, NOUNS.tools));
    this.secrets = new Secrets(this.raw);
    this.egress = new Egress(this.raw);
    this.policies = new Policies(this.raw);
    this.credentials = new Credentials(this.raw, this.apps);
    this.accounts = new Accounts(this.raw, this.apps);
    this.resources = new Resources(this.raw);
    this.templates = new Templates(this.raw);
    this.usage = new Usage(this.raw);
    this.me = new Me(this.raw);
    this.knowledge = new Knowledge(t, this.raw);
    this.files = new Files(t, this.raw);
    this.runs = new Runs(t, this.raw);
    this.jobs = new Jobs(this.raw);
    this.tasks = new Tasks(t, this.raw);
    this.agents = new Agents(this.raw);
    this.chat = new Chat(t);
    this.workflows = new Workflows(this.raw, this.runs);
  }

  /** The client for the login `opsai login` saved under `profile` (else the file's current one): its address, team and
   * credential, renewed and written back when the person's session lapses. `options` adds or overrides the address, team
   * and the rest; no credential comes from them. A profile marked `anonymous: true` holds no credential and sends only its
   * team, for a local dev-auth stack; every address it reaches must be this machine's. Node only; a browser has no login file. */
  static fromLogin(profile?: string, options: Omit<Partial<Config>, 'apiKey' | 'accessToken' | 'session'> = {}): OpsAI {
    const { anonymous, found: exists, ...saved } = savedOptions(profile);
    if (!(saved.apiKey || saved.accessToken || anonymous)) {
      // A profile that exists but holds no key or token (an address and team only) is a different fix from a missing one.
      const named = profile ? `profile ${profile}` : 'the current profile';
      const found = exists
        ? `${named} holds no API key or token. Run \`opsai login\`, or on a local dev stack add "anonymous": true to it`
        : `No saved login for ${named}: run \`opsai login\``;
      throw new MissingCredential(`${found}, or pass apiKey to new OpsAI().`);
    }
    const given = Object.fromEntries(Object.entries(options).filter(([, value]) => value !== undefined)) as typeof options;
    const services = { ...saved.services, ...given.services };
    if (anonymous) {
      const addresses = [given.baseUrl ?? saved.baseUrl ?? '', ...Object.values(services)];
      // First, so an address that holds a login is told how to be corrected.
      refuseLoginIn(...addresses);
      requireLocal(profile ?? 'the current profile', addresses);
      // A fetch is what says the caller carries identity itself; here there is none, only the team header.
      return new OpsAI({ ...saved, ...given, services, fetch: given.fetch ?? ((input, init) => globalThis.fetch(input, init)) });
    }
    return new OpsAI({ ...saved, ...given, services });
  }

  /** A client that sends no credential and no team, for the routes that need none (sign-in). A caller that brings its own
   * `fetch` carries the credential there. */
  static anonymous(baseUrl: string, options: Omit<Partial<Config>, 'baseUrl' | 'apiKey' | 'accessToken' | 'session' | 'team'> = {}): OpsAI {
    // A fetch is what says the caller carries identity itself, so the constructor lets the client be made without a key.
    return new OpsAI({ ...options, baseUrl, fetch: options.fetch ?? ((input, init) => globalThis.fetch(input, init)) });
  }

  /** The agent as a handle: `await ops.agent(id)('question')` asks it and every later question goes to the same thread. */
  agent(id: string): AgentHandle {
    return agentHandle(this.agents, id);
  }

  /** A client acting as a person. A session carries the teams the person was in when it was made. */
  static async signIn(email: string, password: string, options: Partial<Config> = {}): Promise<OpsAI> {
    const { apiKey: _key, accessToken: _token, session: _session, team, ...open } = options;
    const answer = await OpsAI.anonymous(open.baseUrl ?? '', open).raw.platform.auth_sign_in({ body: { email, password } });
    return new OpsAI({ ...open, team, accessToken: answer.token, session: { accessToken: answer.token, refreshToken: answer.refreshToken } });
  }

  /** The same credential and address, acting in another team; a signed-in session is shared, so a renewal reaches both. */
  withTeam(team: string): OpsAI {
    return new OpsAI({ ...this.config, team });
  }
}
