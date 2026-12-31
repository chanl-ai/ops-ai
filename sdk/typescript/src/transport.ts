/**
 * The one place a call goes out: the base URL per service, the key and team headers, the `{success, data}` envelope,
 * typed errors and retries. The raw operations and the resource modules call through it.
 */
import { refuseLoginIn, withoutAddress } from './address.js';
import { ServerError, errorFor } from './errors.js';

export type Service = 'platform' | 'agents' | 'tools' | 'kb' | 'files' | 'documents';

export interface Operation {
  readonly method: string;
  readonly path: string;
  readonly pathParams: readonly string[];
  readonly query: readonly string[];
  readonly headers: readonly string[];
  readonly body: string | null;
  readonly stream: boolean;
}

/**
 * A signed-in person's tokens, shared by every client made from one sign-in (`withTeam`): a refresh token works once,
 * so the first call that renews it changes it for all of them.
 */
export interface Session {
  accessToken: string;
  refreshToken: string;
  renewing?: Promise<number>;
  /** Called with each renewed pair, so a saved profile can keep it. */
  onRenew?: (accessToken: string, refreshToken: string) => void;
  /** Set for a saved profile: a renewal holds that file's lock and reads it first, and `onRenew` runs under it. */
  saved?: SavedSignIn;
}

export interface SavedSignIn {
  /** Takes the saved file's lock; the answer releases it. */
  lock(): Promise<() => void>;
  /** The pair in the file now; undefined when the profile is signed out there or points somewhere else. Throws
   * `Unauthorized` (`sign_in_changed`) when it is another person's sign-in. */
  read(): [accessToken: string, refreshToken: string] | undefined;
  /** Throws when a renewed pair could not be saved: asked before the refresh token is spent. */
  checkCanKeep(): void;
  /** The pair this program last read or wrote there: a different one in the file is another program's renewal. */
  seen: [accessToken: string, refreshToken: string];
}

export interface Config {
  /** The origin every service is reached through, under /api/<service>. */
  baseUrl: string;
  apiKey?: string;
  /** A person's session token from `OpsAI.signIn`, sent as a Bearer token. */
  accessToken?: string;
  /** A session from `OpsAI.signIn`: its token is sent, and a 401 renews it once and retries the call. */
  session?: Session;
  team?: string;
  /** A service reached at its own address instead, e.g. `{ agents: 'http://localhost:8700' }`. */
  services?: Partial<Record<Service, string>>;
  timeoutMs?: number;
  maxRetries?: number;
  fetch?: typeof fetch;
}

export interface CallArgs {
  path?: Record<string, unknown>;
  query?: Record<string, unknown>;
  headers?: Record<string, unknown>;
  body?: unknown;
  /** Cancels the request (a Stop button); it is never retried after. */
  signal?: AbortSignal;
  /** This call's own limit in place of the client's `timeoutMs`, for a route that runs a model turn. */
  timeoutMs?: number;
  /** Answers the whole envelope, for a reply with fields beside `data`. */
  whole?: boolean;
}

export interface ServerEvent {
  event?: string;
  id?: string;
  data: unknown;
}

const RETRY_STATUS = new Set([429, 500, 502, 503, 504]);
const IDEMPOTENCY = 'Idempotency-Key';
// A saved session's refresh is sent while its file is locked, so the whole of it, the answer's body included, must end
// before the lock counts as stale (LOCK_STALE_MS in profile.ts).
const REFRESH_TIMEOUT_MS = 20_000;
// What a renewal answers. ADOPTED is a pair another caller renewed, which may itself have lapsed since, so a call
// refused with it may renew once more.
const SIGNED_OUT = 0;
const ADOPTED = 1;
const RENEWED = 2;

export class Transport {
  readonly config: Required<Pick<Config, 'baseUrl' | 'timeoutMs' | 'maxRetries'>> & Config;
  private readonly fetch: typeof fetch;

  constructor(config: Config) {
    this.config = { timeoutMs: 30_000, maxRetries: 2, ...config };
    this.fetch = config.fetch ?? globalThis.fetch.bind(globalThis);
  }

  headers(extra: Record<string, unknown> = {}): Record<string, string> {
    const h: Record<string, string> = { Accept: 'application/json', 'User-Agent': 'ops-ai-typescript' };
    // A person's token wins over a key held beside it, so a call acts as the person; the Python client does the same.
    if (this.bearer()) h.Authorization = this.bearer()!;
    else if (this.config.apiKey) h['X-Api-Key'] = this.config.apiKey;
    if (this.config.team) h['X-Team-Id'] = this.config.team;
    for (const [k, v] of Object.entries(extra)) if (v !== undefined && v !== null) h[k] = String(v);
    return h;
  }

  private bearer(): string | undefined {
    const token = this.config.session?.accessToken ?? this.config.accessToken;
    return token ? `Bearer ${token}` : undefined;
  }

  /**
   * After a 401 under a session: a new token from its refresh token. A call that went out before another renewed it, in
   * this program or another sharing the saved sign-in, retries with the newer token instead of spending the refresh
   * token again.
   */
  private async renew(sent: Record<string, string>): Promise<number> {
    const s = this.config.session;
    if (!s) return SIGNED_OUT;
    if (sent.Authorization !== this.bearer()) {
      sent.Authorization = this.bearer()!;
      return s.saved ? ADOPTED : RENEWED;
    }
    s.renewing ??= this.newPair(s).finally(() => {
      s.renewing = undefined;
    });
    const how = await s.renewing;
    if (how) sent.Authorization = this.bearer()!;
    return how;
  }

  /** Under the saved file's lock when there is one: the pair another program saved, else a refresh, saved before release. */
  private async newPair(s: Session): Promise<number> {
    const url = `${this.base('platform')}/v1/auth/refresh`;
    const unlock = await s.saved?.lock();
    try {
      if (s.saved) {
        const pair = s.saved.read();
        if (!pair) return SIGNED_OUT;
        if (pair[0] !== s.saved.seen[0] || pair[1] !== s.saved.seen[1]) {
          s.saved.seen = pair;
          [s.accessToken, s.refreshToken] = pair;
          return ADOPTED;
        }
        s.saved.checkCanKeep();
      }
      const data = await withoutAddress(url, async () => {
        const r = await this.fetch(url, {
          method: 'POST',
          headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
          body: JSON.stringify({ refreshToken: s.refreshToken }),
          ...(s.saved ? { signal: AbortSignal.timeout(REFRESH_TIMEOUT_MS) } : {}),
        });
        if (r.status !== 200) return undefined;
        return ((await r.json()) as { data: { token: string; refreshToken: string } }).data;
      });
      if (!data) return SIGNED_OUT;
      s.accessToken = data.token;
      s.refreshToken = data.refreshToken;
      s.onRenew?.(data.token, data.refreshToken);
      return RENEWED;
    } finally {
      unlock?.();
    }
  }

  /** A service's own address, else its place under the origin. Checked on each use: the settings can be changed after the
   * client is made. */
  private base(service: Service): string {
    const own = this.config.services?.[service];
    refuseLoginIn(this.config.baseUrl, own);
    return (own ?? `${this.config.baseUrl.replace(/\/$/, '')}/api/${service}`).replace(/\/$/, '');
  }

  url(service: Service, op: Operation, path: Record<string, unknown> = {}, query: Record<string, unknown> = {}): string {
    const base = this.base(service);
    let route = op.path;
    for (const name of op.pathParams) {
      const value = path[name];
      if (value === undefined || value === null) throw new TypeError(`${name} is required`);
      route = route.replace(`{${name}}`, encodeURIComponent(String(value)));
    }
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) {
      if (v === undefined || v === null) continue;
      for (const item of Array.isArray(v) ? v : [v]) qs.append(k, String(item));
    }
    const q = qs.toString();
    return `${base}${route}${q ? `?${q}` : ''}`;
  }

  async call(service: Service, op: Operation, args: CallArgs = {}): Promise<unknown> {
    if (op.stream) return this.stream(service, op, args);
    const headers = this.headers(args.headers);
    const init: RequestInit = { method: op.method, headers };
    if (args.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(args.body);
    }
    // Reads, and writes whose route takes an idempotency key and got one: a retried write without one could run twice.
    const retryable = op.method === 'GET' || (op.headers.includes(IDEMPOTENCY) && Boolean(headers[IDEMPOTENCY]));
    const attempts = retryable ? this.config.maxRetries + 1 : 1;
    const url = this.url(service, op, args.path, args.query);
    let renewed = 0;
    for (let attempt = 0; ; attempt++) {
      let response: Response;
      try {
        const limit = AbortSignal.timeout(args.timeoutMs ?? this.config.timeoutMs);
        const signal = args.signal ? AbortSignal.any([args.signal, limit]) : limit;
        response = await withoutAddress(url, () => this.fetch(url, { ...init, signal }));
      } catch (e) {
        if (attempt + 1 >= attempts || args.signal?.aborted) throw e;
        await sleep(backoff(attempt));
        continue;
      }
      const how = response.status === 401 && renewed < RENEWED ? await this.renew(headers) : SIGNED_OUT;
      if (how) {
        renewed += how;
        attempt -= 1;
        continue;
      }
      if (RETRY_STATUS.has(response.status) && attempt + 1 < attempts) {
        await sleep(backoff(attempt));
        continue;
      }
      return withoutAddress(url, () => result(response, args.whole));
    }
  }

  async *stream(service: Service, op: Operation, args: CallArgs = {}): AsyncGenerator<ServerEvent> {
    const headers: Record<string, string> = { ...this.headers(args.headers), Accept: 'text/event-stream' };
    const init: RequestInit = { method: op.method, headers };
    if (args.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(args.body);
    }
    let url = '';
    const send = () => {
      url = this.url(service, op, args.path, args.query);
      return withoutAddress(url, () => this.fetch(url, init));
    };
    let response = await send();
    for (let renewed = 0; response.status === 401 && renewed < RENEWED; ) {
      const how = await this.renew(headers);
      if (!how) break;
      renewed += how;
      response = await send();
    }
    if (!response.ok || !response.body) {
      await withoutAddress(url, () => result(response));
      return;
    }
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = '';
    let event: Partial<ServerEvent> = {};
    let data: string[] = [];
    for (;;) {
      const { value, done } = await withoutAddress(url, () => reader.read());
      if (done) break;
      buffer += value;
      let nl: number;
      while ((nl = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, nl).replace(/\r$/, '');
        buffer = buffer.slice(nl + 1);
        if (line === '') {
          if (data.length) yield { ...event, data: parse(data.join('\n')) };
          event = {};
          data = [];
        } else if (!line.startsWith(':')) {
          const i = line.indexOf(':');
          const key = i < 0 ? line : line.slice(0, i);
          const val = i < 0 ? '' : line.slice(i + 1).replace(/^ /, '');
          if (key === 'data') data.push(val);
          else if (key === 'event' || key === 'id') event[key] = val;
        }
      }
    }
    if (data.length) yield { ...event, data: parse(data.join('\n')) };
  }
}

function parse(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

const FILE_TYPES = ['text/csv', 'application/x-ndjson'];
const BYTE_TYPES = ['application/pdf', 'application/vnd.openxmlformats-officedocument.'];

export async function result(response: Response, whole = false): Promise<unknown> {
  // A PDF or an Office file comes back as its bytes; read as text they would be damaged.
  const made = response.headers.get('content-type') ?? '';
  if (response.ok && BYTE_TYPES.some((t) => made.startsWith(t))) return new Uint8Array(await response.arrayBuffer());
  const text = await response.text();
  // A file (an audit export, a batch's CSV) comes back as its text, as sent: one JSON line would otherwise parse.
  const media = response.headers.get('content-type') ?? '';
  if (response.ok && FILE_TYPES.some((t) => media.startsWith(t))) return text;
  const payload = text ? parse(text) : null;
  const obj = payload && typeof payload === 'object' ? (payload as Record<string, unknown>) : undefined;
  if (!response.ok || obj?.success === false) {
    const err = (obj?.error as Record<string, unknown> | undefined) ?? {};
    throw errorFor(response.status, err, response.headers.get('x-request-id') ?? undefined, text.slice(0, 500));
  }
  if (obj && 'success' in obj && 'data' in obj) return whole ? obj : obj.data;
  return payload;
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const backoff = (attempt: number) => Math.min(8000, 500 * 2 ** attempt) * (0.5 + Math.random() / 2);

/** A list response's items and how to ask for the next page, for both paging shapes the API uses. */
export function pageItems(data: unknown): [unknown[], Record<string, unknown> | null] {
  if (Array.isArray(data)) return [data, null];
  if (!data || typeof data !== 'object') return [[], null];
  const d = data as Record<string, unknown>;
  const items = (d.items as unknown[] | undefined) ?? (Array.isArray(d.data) ? (d.data as unknown[]) : []);
  const pagination = d.pagination as Record<string, unknown> | undefined;
  if (pagination?.hasNext) return [items, { page: Number(pagination.page ?? 1) + 1 }];
  if (d.nextCursor) return [items, { cursor: d.nextCursor }];
  return [items, null];
}

/** The install's largest page size; a larger one is answered at this size. */
export const PAGE_MAX = 50;

/** The rows of a list operation page after page, with the query exactly as given plus each page's own cursor. A next page that repeats the request just made, or follows a page with no rows, is refused: a server that does either would keep the caller looping forever. */
export async function* eachRow(
  fetchPage: (query: Record<string, unknown>) => Promise<unknown>,
  asked: Record<string, unknown> = {},
): AsyncGenerator<any> {
  let more: Record<string, unknown> = {};
  while (true) {
    const [items, next] = pageItems(await fetchPage({ ...asked, ...more }));
    if (next && (!items.length || JSON.stringify(next) === JSON.stringify(more))) {
      throw new ServerError(502, 'paging_loop', `the server repeated or emptied a page while claiming more: ${JSON.stringify(next)}`);
    }
    yield* items;
    if (!next) return;
    more = next;
  }
}

/** The rows of a list operation one by one, asking for the next page only when the last one is used up. A page size above the maximum is never asked for. */
export function eachPage(
  fetchPage: (query: Record<string, unknown>) => Promise<unknown>,
  query: Record<string, unknown> = {},
): AsyncGenerator<any> {
  return eachRow(fetchPage, { ...query, pageSize: Math.min(Number(query.pageSize ?? PAGE_MAX), PAGE_MAX) });
}

/** Every row of a list operation, following `pagination.hasNext` page after page (never the first page only). */
export async function everyPage(
  fetchPage: (query: Record<string, unknown>) => Promise<unknown>,
  query: Record<string, unknown> = {},
): Promise<any[]> {
  const rows: any[] = [];
  for await (const row of eachPage(fetchPage, query)) rows.push(row);
  return rows;
}
