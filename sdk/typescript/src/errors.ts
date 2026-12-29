import { CODES, STATUSES } from './generated/codes.js';

/** A code's row in the one error model's table; an unknown code reads as `internal_error`, as the services read it. */
export function codeOf(code?: string | null): { kind: ErrorKind; retryable: boolean } {
  const row = CODES[code ?? ''] ?? CODES.internal_error ?? { kind: 'internal', retryable: false };
  return { kind: row.kind as ErrorKind, retryable: row.retryable };
}

/** The row the services give a refusal by its status alone (generated from `row_for_status`): read only when a
 * refusal carries no code the table knows and its body names no kind. */
function statusRow(status: number): { kind: string; retryable: boolean } {
  return STATUSES[String(status)] ?? STATUSES[status >= 400 && status < 500 ? '400' : '500']!;
}

export function kindOfStatus(status: number): ErrorKind {
  return statusRow(status).kind as ErrorKind;
}

/** One error class per kind of refusal, each carrying the API's code, message and request id, and the error model's
 * kind and whether a retry helps: from the code's row in the one table, then the body, the status only when neither. */
export class OpsError extends Error {
  readonly kind: ErrorKind;
  readonly retryable: boolean;
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly requestId?: string,
    readonly details?: unknown,
    said: { kind?: ErrorKind; retryable?: boolean } = {},
  ) {
    super(`${status} ${code}: ${message}${requestId ? ` (request ${requestId})` : ''}`);
    this.name = new.target.name;
    const row = CODES[code];
    this.kind = (row?.kind as ErrorKind | undefined) ?? said.kind ?? kindOfStatus(status);
    this.retryable = row?.retryable ?? said.retryable ?? statusRow(status).retryable;
  }
}
/** 400 or 422: the input was refused, including `step_up_required` and `approval_token_required`. */
export class BadRequest extends OpsError {}
/** 401: no key, or a key the platform does not know. */
export class Unauthorized extends OpsError {}
/** 403: the key's person or team may not do this. */
export class Forbidden extends OpsError {}
/** 404, which is also what a team that cannot see a record gets. */
export class NotFound extends OpsError {}
/** 409: the record's state does not allow it, such as a task already decided. */
export class Conflict extends OpsError {}
/** 409 `stale_base`: the copy a save was made on is no longer the newest; `version`, `savedBy` and `savedAt` name the
 * newer copy, so a caller can read it and apply again. */
export class StaleBase extends Conflict {
  get version(): number | undefined {
    return (this.details as { version?: number } | undefined)?.version;
  }
  get savedBy(): string | undefined {
    return (this.details as { savedBy?: string } | undefined)?.savedBy;
  }
  get savedAt(): string | undefined {
    return (this.details as { savedAt?: string } | undefined)?.savedAt;
  }
}
/** One thing that stops a version from being published, as `cannot_publish` lists it. */
export interface PublishProblem {
  kind: string;
  message: string;
  details?: Record<string, unknown>;
}
/** 422 `cannot_publish`: something stops the version from being published; `problems` lists each blocker. */
export class PublishBlocked extends BadRequest {
  get problems(): PublishProblem[] {
    const listed = (this.details as { problems?: unknown } | undefined)?.problems;
    return Array.isArray(listed) ? (listed as PublishProblem[]) : [];
  }
}
/** 422 `cannot_publish` stopped by the eval gate: the cases have not run since the version changed (`eval_not_run`),
 * it has none and the team requires them (`eval_no_cases`), or its run is below the pass rate (`eval_failed`). */
export class EvalGateFailed extends PublishBlocked {}
/** The publish blockers that come from the eval gate (agents-service api/eval_gate.py). */
export const EVAL_GATE_KINDS: ReadonlySet<string> = new Set(['eval_not_run', 'eval_no_cases', 'eval_failed']);

function publishError(error: Record<string, unknown>): typeof OpsError {
  const listed = (error.details as { problems?: unknown } | undefined)?.problems;
  const problems = Array.isArray(listed) ? (listed as Array<Record<string, unknown>>) : [];
  return problems.some((p) => EVAL_GATE_KINDS.has(String(p.kind ?? p.code))) ? EvalGateFailed : PublishBlocked;
}
/** 429: over a budget or rate limit. */
export class RateLimited extends OpsError {}
/** 5xx. */
export class ServerError extends OpsError {}

const BY_STATUS: Record<number, typeof OpsError> = {
  400: BadRequest, 401: Unauthorized, 403: Forbidden, 404: NotFound, 409: Conflict, 422: BadRequest, 429: RateLimited,
};

export function errorFor(status: number, error: Record<string, unknown>, requestId: string | undefined, text: string): OpsError {
  const Cls =
    status === 409 && error.code === 'stale_base'
      ? StaleBase
      : status === 422 && error.code === 'cannot_publish'
        ? publishError(error)
        : (BY_STATUS[status] ?? (status >= 500 ? ServerError : OpsError));
  return new Cls(
    status,
    String(error.code ?? 'error'),
    String(error.message ?? (text || 'request refused')),
    (error.requestId as string | undefined) ?? requestId,
    error.details,
    { kind: error.kind as ErrorKind | undefined, retryable: error.retryable as boolean | undefined },
  );
}

/** The one error model's kinds (the agents service's RunFailure): what failed, so a caller knows whose move it is. */
export type ErrorKind = 'input' | 'refused' | 'upstream' | 'timeout' | 'internal';

/** A run's failure as the agents service returns it on the run. */
export interface RunFailure {
  kind: ErrorKind;
  code: string;
  message: string;
  userMessage: string;
  retryable: boolean;
  retryAfterSeconds?: number | null;
  nodeId?: string | null;
  nodeName?: string | null;
  attempt?: number | null;
  of?: number | null;
  traceId?: string | null;
  /** Plain values beside the code: which clock ran out, which End the run reached. */
  details?: Record<string, string | number | boolean | null>;
}

/** A run that failed, thrown by `runs.wait(id, { check: true })`. `message` is for the builder, `userMessage` is safe
 * to show an end user, `retryable` says whether trying again can help. */
export class RunFailed extends Error {
  readonly kind: ErrorKind;
  readonly code: string;
  readonly userMessage: string;
  readonly retryable: boolean;
  readonly retryAfter?: number;
  readonly traceId?: string;
  readonly step?: string;
  constructor(readonly run: { id: string; error?: string | null; failure?: RunFailure | null }) {
    const f = run.failure;
    super(f?.message ?? run.error ?? 'The run failed.');
    this.name = 'RunFailed';
    this.kind = f?.kind ?? 'internal';
    this.code = f?.code ?? 'internal_error';
    this.userMessage = f?.userMessage ?? '';
    this.retryable = Boolean(f?.retryable);
    this.retryAfter = f?.retryAfterSeconds ?? undefined;
    this.traceId = f?.traceId ?? undefined;
    this.step = f?.nodeName ?? f?.nodeId ?? undefined;
  }
}

/** A client was made with no credential. Nothing is read from OPS_* variables or the saved login unless the caller
 * asks: pass `apiKey` or `accessToken`, bring a `fetch` that carries the credential, or use `OpsAI.fromLogin()`. */
export class MissingCredential extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'MissingCredential';
  }
}

/** An address holds a user name or a password, or cannot be read. Its text repeats no part of the address. The Python
 * SDK says the same with its own names (`LoginInAddress` in _config.py): change them together. */
export class LoginInAddress extends Error {
  constructor() {
    super(
      'The address of Ops AI holds a user name or a password, or cannot be read. Correct it where it is set ' +
        '(baseUrl or services; for opsai --base-url, OPS_BASE_URL or the saved profile) and pass the key as ' +
        'apiKey (OPS_API_KEY for opsai), or sign in.',
    );
    this.name = 'LoginInAddress';
  }
}

/** More than one agent has the name, so none is picked. `matches` holds each one (its id and name); pass the id. */
export class AmbiguousName extends Error {
  constructor(
    readonly agentName: string,
    readonly matches: { id?: unknown; name?: unknown }[],
  ) {
    super(`${matches.length} agents are named "${agentName}": ${matches.map((m) => String(m.id)).join(', ')}. Pass the id of the one you mean.`);
    this.name = 'AmbiguousName';
  }
}
