// Why a tool call did not go through, in a person's words: one table for the chat and every call log, read by the person
// who made the call and by an admin alike. A line says what happened, then what to do. A code is never put on screen.

// For a call that may have reached the app: the screen cannot tell a read from a change.
const CHECK = 'If this was a change, check the app before trying again.';
const MAY_HAVE_CHANGED = 'The app’s answer was lost, so the change may have been made. Check the app before trying again.';
const SIGN_IN_ENDED = 'This account is signed out. Sign in again in Connectors.';
const NO_ACCOUNT = 'The app’s account no longer exists. An admin needs to set it up again.';
const SLOW = 'The app did not answer in time. Try again shortly.';
const TOO_SLOW = `The app did not answer in time. ${CHECK}`;
const APP_ERROR = `The app answered with an error. ${CHECK}`;
const HOST_REFUSED = 'This install may not reach the app’s address. An admin needs to allow it.';
const BAD_INPUT = 'The app did not accept the request. It needs different values.';

const CALL_FAILURE: Record<string, string> = {
  CONNECTION_NOT_LINKED: 'This account is not connected yet. Connect it in Connectors.',
  NOT_SIGNED_IN: SIGN_IN_ENDED,
  AUTH_EXPIRED: SIGN_IN_ENDED,
  SIGN_IN_NOT_FOUND: SIGN_IN_ENDED,
  SIGN_IN_REFUSED: SIGN_IN_ENDED,
  AUTH_FAILED: 'The app refused the account’s sign-in. An admin needs to check it.',
  CONNECTION_REVOKED: 'The account was disconnected. It needs connecting again in Connectors.',
  CONNECTION_NOT_SET: 'The app’s account is not set up. An admin needs to set it up.',
  CONNECTION_MISSING: NO_ACCOUNT,
  ACCOUNT_NOT_FOUND: NO_ACCOUNT,
  ACCOUNT_NOT_YOURS: 'This account belongs to another person. Use your own or one the team shares.',
  CONNECTION_OUT_OF_SCOPE: 'The account belongs to another team. The call needs one of this team’s accounts.',
  SECRET_MISSING: 'A secret the call needs is missing. An admin needs to add it.',
  SECRET_UNAVAILABLE: 'The secrets store is not available. An admin needs to set it up.',
  EGRESS_DENIED: HOST_REFUSED,
  CONNECTION_HOST_MISMATCH: HOST_REFUSED,
  RATE_LIMITED: 'The app is taking too many calls just now. Try again in a minute.',
  UPSTREAM_ERROR: APP_ERROR,
  UPSTREAM_STATUS: APP_ERROR,
  PLUGIN_FAILED: APP_ERROR,
  TOOL_ERROR: APP_ERROR,
  CALL_FAILED: `The call to the app failed. ${CHECK}`,
  CALL_UNANSWERED: `The tool did not answer, so the call may have run. ${CHECK}`,
  TIMEOUT: TOO_SLOW,
  UPSTREAM_TIMEOUT: TOO_SLOW,
  // These two ended before anything was sent.
  CONNECT_TIMEOUT: SLOW,
  POOL_TIMEOUT: SLOW,
  CONNECT_FAILED: 'The app could not be reached. Try again shortly.',
  TLS_FAILED: 'The app could not be reached securely. An admin needs to check its address.',
  UPSTREAM_UNREACHABLE: `No answer came from the app. ${CHECK}`,
  SERVICE_UNAVAILABLE: `A service the call needs did not answer. ${CHECK}`,
  ANSWER_UNREADABLE: `The app’s answer could not be read. ${CHECK}`,
  RESPONSE_TOO_LARGE: `The app sent back too much to read. ${CHECK}`,
  PLUGIN_DISABLED: 'The app is not installed here. An admin needs to install it.',
  PACKAGE_MISSING: 'The app is not installed in the account this uses. An admin needs to install it there.',
  SANDBOX_REQUIRED: 'A test run needs a test account of the app. An admin needs to add one.',
  APP_OFF_FOR_TEAM: 'The app is turned off for this team. A team admin can turn it on.',
  TOOL_NOT_ADDED: 'The tool is not added to this team. A team admin can add it.',
  ACCOUNT_CHOICE_NEEDED: 'Waited for the person to choose an account. The call can run once one is picked.',
  INVALID_ARGUMENTS: BAD_INPUT,
  INVALID_INPUT: BAD_INPUT,
  FORBIDDEN: 'This is not allowed for the account used. Ask an admin for access.',
  NOT_FOUND: 'Nothing was found by that name or id. Check it and try again.',
  WRITE_IN_PROGRESS: 'The same change was already under way. Check the app before trying again.',
  CALL_ABANDONED: MAY_HAVE_CHANGED,
  CALL_LOST: MAY_HAVE_CHANGED,
};

/**
 * Codes whose own message says more than the table can: how the tool is added, what stops the app, which field is wrong.
 * INVALID_ARGUMENTS is not one: its message names only an address (tools-service executor.py).
 */
const SAYS_ITSELF = ['TOOL_NOT_ADDED', 'PLUGIN_DISABLED', 'INVALID_INPUT'];

/**
 * The words for a failed call: its code's, else the gateway's own message when a person can read it. Nothing says what
 * a code with no words did, so its message is followed by the line to check first.
 */
export function failureWords(code?: string | null, message?: string | null): string {
  const said = readable(message);
  const sentence = said && !said.endsWith('.') ? `${said}.` : said;
  if (sentence && code && SAYS_ITSELF.includes(code)) return sentence;
  const known = code ? CALL_FAILURE[code] : undefined;
  return known ?? (said ? (code ? `${sentence} ${CHECK}` : said) : `The call failed. ${CHECK}`);
}

const DENY_WORDS: Record<string, string> = {
  no_approval: 'no approval for this workflow',
  approval_expired: 'approval expired',
  operation_not_approved: 'operation not in the approval',
  operation_hidden: 'operation hidden',
  subject_unbound: 'no record bound to the case',
  subject_mismatch: 'different record from the case',
  constraint: 'over the amount limit',
  approval_token_missing: 'needs an approval token',
  module_not_published: 'module not published',
};

// A refusal as the gateway writes one: a lower case word, or several joined by underscores.
const DENY_CODE = /^[a-z0-9_]+$/;

/** Why a call was refused. The log stores codes and sentences joined by "; "; a code with no words is not shown. */
export function denyWords(reason?: string | null): string {
  const words = (reason ?? '').split('; ').map((part) => DENY_WORDS[part] ?? (!DENY_CODE.test(part) && readable(part)) ?? '');
  return [...new Set(words.map((w) => w || 'refused by the gateway'))].join('; ');
}

// A code as the services write one: capitals joined by underscores. A field name (account_id) is not one.
const CODE = /\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b/;
const record = (value: unknown) => (value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : undefined);
const readable = (text: unknown) => (typeof text === 'string' && !CODE.test(text) ? text : null);

/** The words for a failed call from what it gave back: the gateway's error, which may nest it once more, or a sentence. */
export function failedCallWords(output: unknown): string {
  const outer = record(output)?.error;
  const error = record(record(outer)?.error) ?? record(outer);
  const code = typeof error?.code === 'string' ? error.code.toUpperCase() : undefined;
  return failureWords(code, readable(error ? error.message : (outer ?? output)));
}

/** A stored error as a person may read it: everything but its codes. */
export function withoutCodes(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(withoutCodes);
  const of = record(value);
  return of ? Object.fromEntries(Object.entries(of).flatMap(([k, v]) => (k === 'code' ? [] : [[k, withoutCodes(v)]]))) : value;
}

/** What a call log shows under a call that did not go through: "Failed" or "Denied", the word its badge has, and why; null for any other call, and for a denied one that gives no reason. */
export function callFailure(call: { status: string; errorCode?: string; errorMessage?: string; denyReason?: string }): { label: string; words: string } | null {
  if (call.status === 'error') return { label: 'Failed', words: failureWords(call.errorCode, call.errorMessage) };
  const said = call.errorMessage || call.denyReason;
  if (call.status !== 'denied' || !(call.errorCode || said)) return null;
  // Nothing was sent, so a code with no words of its own never asks the reader to check the app.
  return { label: 'Denied', words: call.errorCode && CALL_FAILURE[call.errorCode] ? failureWords(call.errorCode, said) : denyWords(said) };
}

/** The person-facing words for a sign-in a call waits on: the app and what the call does with their account. */
export type SignInNeed = { app: string; access?: 'read' | 'write' };

/** What the call does with the person's account, by its access: a read reads as them, a write changes in their name. */
export const actsAs = (need: SignInNeed) => (need.access === 'write' ? `This tool makes the change in ${need.app} in your name` : `This tool reads ${need.app} as you`);

/** A failed run's error in the one error model (the agents service's RunFailure). */
export type RunFailure = {
  kind: 'input' | 'refused' | 'upstream' | 'timeout' | 'internal';
  code: string;
  message: string;
  userMessage: string;
  retryable: boolean;
  nodeName?: string | null;
  nodeId?: string | null;
  attempt?: number | null;
  of?: number | null;
};

/** What failed, by its kind, so a reader sees at once whose move it is: the one set of words for a run and a reply. */
const KIND_WORDS: Record<RunFailure['kind'], (what: string) => string> = {
  input: (what) => `The ${what} could not use what it was given`,
  refused: (what) => `A rule stopped the ${what}`,
  upstream: (what) => `An app or model the ${what} uses failed`,
  timeout: (what) => `The ${what} ran out of time`,
  internal: (what) => `The ${what} stopped on an error on our side`,
};

export const failureKindWords = (kind: RunFailure['kind'], what: 'run' | 'reply') => KIND_WORDS[kind](what);

/** The run page's heading for a failure, by its kind. */
export const failureTitle = (f?: RunFailure | null) => (f ? failureKindWords(f.kind, 'run') : 'The run failed');

/** Where it failed and whether trying again helps, as one line under the message: `Find customer · attempt 3 of 3 · retrying may help`. */
export function failureWhere(f?: RunFailure | null): string {
  if (!f) return '';
  const step = f.nodeName || f.nodeId;
  const attempt = f.attempt ? (f.of ? `attempt ${f.attempt} of ${f.of}` : `attempt ${f.attempt}`) : '';
  return [step, attempt, f.retryable ? 'retrying may help' : 'retrying will not help until it is fixed'].filter(Boolean).join(' · ');
}
