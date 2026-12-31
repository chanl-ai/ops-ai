// The fake SharePoint, Confluence and Zendesk as a dev stack runs them (`python -m fake_apps`, holding the sample
// space), for the console scripts that connect one of them from Add data source.
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { ROOT, TOOLS_PORT } from '@ops-ai/usecase-runner/harness';

const freePort = () => new Promise((resolve, reject) => {
  const s = createServer();
  s.once('error', reject);
  s.listen(0, '127.0.0.1', () => {
    const { port } = s.address();
    s.close(() => resolve(port));
  });
});

/** The fakes, started; resolves with what their control route says of them and ways to change and ask one `app`. */
export async function startFakes(app) {
  const folder = mkdtempSync(join(tmpdir(), 'stack-fakes-'));
  const [port, controlPort] = [await freePort(), await freePort()];
  const child = spawn('uv', ['run', '--quiet', '--directory', join(ROOT, 'services/agents-service'), 'python', '-m', 'fake_apps', folder], {
    stdio: ['ignore', 'inherit', 'inherit'],
    env: { ...process.env, PYTHONPATH: join(ROOT, 'services/tools-service/scripts'), FAKE_APPS_PORT: String(port), FAKE_APPS_CONTROL_PORT: String(controlPort) },
  });
  let exited = null;
  child.once('exit', (code) => (exited = code ?? 1));
  const control = `http://127.0.0.1:${controlPort}`;
  const stop = () => {
    child.kill('SIGTERM');
    rmSync(folder, { recursive: true, force: true });
  };
  for (let i = 0; i < 240; i++) {
    if (exited !== null) break;
    const up = await fetch(`${control}/health`).then((r) => r.status === 200, () => false);
    if (up) {
      return {
        stop,
        info: await (await fetch(`${control}/info`)).json(),
        /** One change at the app, as `make fake-apps APP= DO=` makes it: what the fakes said. */
        change: async (what) => (await fetch(`${control}/control`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ app, do: what }) })).json(),
        /** The calls the app answered and the ones it refused for their credential. */
        asked: async () => (await fetch(`${control}/asked?app=${app}`)).json(),
      };
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  stop();
  throw new Error(`the fake apps did not start${exited === null ? '' : ` (exit ${exited})`}`);
}

/** Security allows the fakes' names and their private range, as `headers`' person; the status of each request. */
export async function allowFakes(info, headers) {
  const send = async (path, value) => (await fetch(`http://127.0.0.1:${TOOLS_PORT}/v1/egress/${path}`, { method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify({ value, note: 'fake SharePoint, Confluence and Zendesk' }) })).status;
  const done = [];
  for (const host of info.hosts) done.push(await send('hosts', host));
  done.push(await send('ranges', info.range));
  return done;
}

/** Browser launch options under which a sign-in window reaches the fakes by the names the plugins call. */
export const reachFakes = (info) => ({
  args: [`--host-resolver-rules=${info.hosts.map((h) => `MAP ${h}:443 ${info.address}:${info.port}`).join(', ')}`, '--ignore-certificate-errors'],
});
