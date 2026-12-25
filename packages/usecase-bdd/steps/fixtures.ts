// One fixture picks the layer from the Playwright project (api, sdk or ui); the world holds what the run made, so
// the clean-up removes exactly that and says how much it could not. Tags decide where a story may run:
//   @readonly  makes nothing, so it may run on staging and production
//   @model     needs the scripted stand-in model, so it runs only where the target uses it (no paid calls)
import { test as base, createBdd } from 'playwright-bdd';
import { Api } from '../abilities/api.ts';
import { routeApi } from '../abilities/api_route.ts';
import { Sdk } from '../abilities/sdk.ts';
import { Ui } from '../abilities/ui.ts';
import { Versions, VersionsUi } from '../abilities/versions.ts';
import { type Facts, type Layer, type Run, type Target, target } from '../abilities/target.ts';

export type World = {
  t: Target; typeId?: string; run?: Run; before?: Facts; after?: Facts; runIds: string[]; workflowIds: string[];
  /** Files the story uploaded; the clean-up deletes each and reads it back. */
  fileIds: string[];
  workflowId?: string; seen: Record<string, any>;
  /** What the story made outside runs and workflows, undone first at the end. */
  cleanups: Array<() => Promise<unknown>>;
};
export type LayerName = 'api' | 'sdk' | 'ui';

export class NotAvailable extends Error {}

export const test = base.extend<{ world: World; layer: Layer; layerName: LayerName; api: Api; ui: Ui | undefined; versions: Versions | undefined }>({
  world: async ({}, use, info) => {
    const world: World = { t: target(), runIds: [], workflowIds: [], fileIds: [], seen: {}, cleanups: [] };
    const tags = info.tags;
    if (world.t.kind === 'staging' && !tags.includes('@readonly')) info.skip(true, 'not run: it makes data, and staging takes @readonly stories only');
    if (tags.includes('@model') && world.t.model !== 'stand-in') info.skip(true, "not run: it needs the stand-in model, and this target's model may be a paid one");
    await use(world);
    if (world.t.kind === 'staging') return;
    const left: string[] = [];
    for (const undo of world.cleanups.reverse()) await undo().catch((e) => left.push(String(e).slice(0, 160)));
    if (world.runIds.length || world.workflowIds.length || world.fileIds.length || world.typeId) {
      const done = await new Sdk(world.t).teardown({
        runIds: world.runIds, workflowIds: world.workflowIds, fileIds: world.fileIds, typeId: world.typeId,
      });
      left.push(...done.leftBehind);
    }
    const line = `left behind: ${left.length}${left.length ? ` (${left.join('; ')})` : ''}`;
    console.log(`[${info.project.name}] ${world.t.prefix} ${line}`);
    await info.attach('clean-up', { body: line, contentType: 'text/plain' });
  },
  // Every story reads the layer, so naming the world here makes its target and tag checks run first.
  layerName: async ({ world: _ }, use, info) => use(info.project.name as LayerName),
  api: async ({ world }, use) => use(new Api(world.t)),
  ui: async ({ world, page, layerName }, use, info) => {
    if (layerName === 'ui') await routeApi(page.context(), process.env, new URL(world.t.console).origin);
    await use(layerName === 'ui' ? new Ui(world.t, page, info) : undefined);
  },
  // The Versions tab has an api and a ui adapter; the sdk layer answers "not available" through `by`.
  versions: async ({ world, ui, layerName }, use, info) => {
    await use(layerName === 'ui' ? new VersionsUi(world.t, ui!.browser, info) : layerName === 'api' ? new Versions(world.t) : undefined);
  },
  layer: async ({ world, api, ui, layerName }, use) => {
    await use(layerName === 'ui' ? ui! : layerName === 'sdk' ? new Sdk(world.t) : api);
  },
});

export const { Given, When, Then } = createBdd(test);

// A phrase made at each layer it has an adapter for. A layer without one stops the story as "not available",
// naming the phrase, so the report shows the gap and never a pass.
export async function by<T>(layer: LayerName, phrase: string, ways: Partial<Record<LayerName, () => Promise<T>>>): Promise<T> {
  const way = ways[layer];
  if (!way) {
    test.info().annotations.push({ type: 'not available', description: `${layer}: ${phrase}` });
    test.skip(true, `not available: "${phrase}" has no ${layer} adapter`);
  }
  return way!();
}

export async function record(label: string, value: unknown) {
  await test.info().attach(label, { body: JSON.stringify(value, null, 2), contentType: 'application/json' });
}
