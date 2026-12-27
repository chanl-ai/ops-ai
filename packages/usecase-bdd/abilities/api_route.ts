// Sends the browser's calls to UC_API_FROM to UC_API_TO instead. A box's console is built to call the box's public
// address, which from inside the box is behind its gate and on another origin, so a ui sign-in never left /login; inside
// the box the calls go to the local front door, and the answer carries the headers a cross-origin call needs. Same job as
// routeApi in scripts/agents/ui_walk.mjs (OPS_WALK_API_FROM and OPS_WALK_API_TO), which a use case cannot import.
import type { BrowserContext } from '@playwright/test';

export async function routeApi(ctx: BrowserContext, env: NodeJS.ProcessEnv, pageOrigin: string): Promise<void> {
  const from = (env.UC_API_FROM ?? '').replace(/\/$/, '');
  const to = (env.UC_API_TO ?? '').replace(/\/$/, '');
  if (!from || !to) return;
  await ctx.route(`${from}/**`, async (route) => {
    const req = route.request();
    const cors = {
      'access-control-allow-origin': pageOrigin,
      'access-control-allow-credentials': 'true',
      'access-control-allow-headers': req.headers()['access-control-request-headers'] ?? '*',
      'access-control-allow-methods': 'GET, POST, PUT, PATCH, DELETE, OPTIONS',
    };
    if (req.method() === 'OPTIONS') return route.fulfill({ status: 204, headers: cors });
    const res = await route.fetch({ url: to + req.url().slice(from.length), maxRedirects: 0 });
    return route.fulfill({ response: res, headers: { ...res.headers(), ...cors } });
  });
}
