// Every value a run knows to be secret: the demo and invited people's passwords, the fake model key, the sign-in secret, any
// key, token or password the environment passed to the run carries, and each session or token the run was issued. Evidence
// (HAR, trace, logs) is scrubbed by exact match on these, so a secret typed into a field with any name is still removed.

export const SIGNIN_SECRET = 'uc-oidc';
export const FAKE_OPENAI_KEY = 'sk-usecase-fake-openai';
export const DEMO_PASSWORD = 'northfield-demo';
/** The password every person a use case invites sets when accepting. */
export const INVITED_PASSWORD = "an invited person's password";

const SECRET_ENV_NAME = /key|token|secret|passw|credential/i;
const learned = new Set<string>();

/** Remembers a value issued or typed during the run (a session token, a password a script chose). */
export function learnSecret(value: unknown): void {
  if (typeof value === 'string' && value.length >= 4) learned.add(value);
}

/** Learns every string in a sign-in response whose key says it is a token or session. */
export function learnTokens(issued: unknown): void {
  if (!issued || typeof issued !== 'object') return;
  for (const [key, value] of Object.entries(issued)) {
    if (/token|session|secret|password/i.test(key)) learnSecret(value);
    else if (value && typeof value === 'object') learnTokens(value);
  }
}

export function knownSecrets(env: NodeJS.ProcessEnv = process.env): string[] {
  const fromEnv = Object.entries(env)
    .filter(([name, value]) => SECRET_ENV_NAME.test(name) && (value ?? '').length >= 6)
    .map(([, value]) => value as string);
  return [...new Set([SIGNIN_SECRET, FAKE_OPENAI_KEY, DEMO_PASSWORD, INVITED_PASSWORD, ...fromEnv, ...learned])].sort((a, b) => b.length - a.length);
}

/** `text` with every known secret replaced, as written raw and as escaped inside a JSON string. */
export function scrubKnown(text: string, secrets: string[] = knownSecrets()): string {
  let out = text;
  for (const secret of secrets) {
    out = out.split(secret).join('[redacted]');
    const escaped = JSON.stringify(secret).slice(1, -1);
    if (escaped !== secret) out = out.split(escaped).join('[redacted]');
  }
  return out;
}
