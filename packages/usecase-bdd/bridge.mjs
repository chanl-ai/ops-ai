// Calls one command of the Python SDK bridge (abilities/sdk_py.py) and returns its one JSON line.
// Passwords never go on the command line, where any local process can read them, or into an error line, which
// run.mjs prints and writes to result.json. Each person's password goes in the bridge's environment as
// UC_PW_<PERSONA>; the rest of the arguments go on standard input.
import { execFileSync } from 'node:child_process';

export const passwordVar = (persona) => `UC_PW_${persona.toUpperCase()}`;

/** `text` with every secret in `secrets` replaced. */
export const redact = (text, secrets) => secrets.reduce((t, s) => (s ? t.split(s).join('[redacted]') : t), String(text));

export function callPython(command, args, { py, script, cwd, flags = ['-I'] }) {
  const env = { ...process.env };
  const secrets = [];
  let input = args;
  if (args && typeof args === 'object' && args.people) {
    const people = Object.fromEntries(Object.entries(args.people).map(([persona, who]) => {
      const { password, ...rest } = who;
      if (password) { env[passwordVar(persona)] = password; secrets.push(password); }
      return [persona, rest];
    }));
    input = { ...args, people };
  }
  let out;
  try {
    out = execFileSync(py, [...flags, script, command], {
      cwd, env, input: JSON.stringify(input), encoding: 'utf8', stdio: ['pipe', 'pipe', 'pipe'],
    });
  } catch (e) {
    const why = String(e.stderr ?? '').trim().split('\n').pop() || (e.signal ?? `exit ${e.status}`);
    throw new Error(redact(`sdk_py.py ${command} failed: ${why}`, secrets));
  }
  const answer = JSON.parse(out.trim().split('\n').pop() ?? '{}');
  if (answer && typeof answer === 'object' && 'error' in answer && Object.keys(answer).length === 1) {
    throw new Error(redact(answer.error, secrets));
  }
  return answer;
}
