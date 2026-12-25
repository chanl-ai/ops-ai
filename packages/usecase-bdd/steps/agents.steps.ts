// The agents area's phrases about what a version lists. Each Then reads the Versions tab (the api layer reads the list
// the tab draws, the ui layer the tab itself) and the read after the last save is the one judged; every read is attached.
import { expect } from '@playwright/test';
import { Given, When, Then, by, record, type LayerName } from './fixtures.ts';
import type { Thing, Versions } from '../abilities/versions.ts';

type World = { seen: Record<string, any>; cleanups: Array<() => Promise<unknown>> };

// The sdk layer has no adapter: the story stops there as "not available" and the report shows the gap.
const tab = (layer: LayerName, phrase: string, versions: Versions | undefined) => by(layer, phrase, { api: async () => versions!, ui: async () => versions! });
const named = (world: World, name: string): Thing => {
  const thing = world.seen[name];
  if (!thing) throw new Error(`no "${name}" yet: a Given makes it`);
  return thing;
};
const made = (world: World, v: Versions, thing: Thing) => {
  world.seen[thing.name] = thing;
  world.cleanups.push(() => v.remove(thing));
  return thing;
};

Given('James has an agent {string} that is not published yet', async ({ world, versions, layerName }, name: string) => {
  const v = await tab(layerName, 'an agent that is not published yet', versions);
  made(world, v, await v.createAgent(name));
});

Given('James has an agent {string} with v1 live', async ({ world, versions, layerName }, name: string) => {
  const v = await tab(layerName, 'an agent with v1 live', versions);
  const agent = made(world, v, await v.createAgent(name));
  await v.publish(agent);
  expect(await v.changes(agent, 1), 'v1 is the version that went live').toEqual(['Created']);
});

Given('James has a skill {string} with v1 live', async ({ world, versions, layerName }, name: string) => {
  const v = await tab(layerName, 'a skill with v1 live', versions);
  const skill = made(world, v, await v.createSkill(name));
  await v.publish(skill);
  expect(await v.changes(skill, 1), 'v1 is the version that went live').toEqual(['Created']);
});

When('James saves {string} with the role {string}', async ({ world, versions, layerName }, name: string, role: string) => {
  const v = await tab(layerName, 'saves an agent', versions);
  await v.save(named(world, name), { role });
});

When('James saves {string} with the temperature {float}', async ({ world, versions, layerName }, name: string, temperature: number) => {
  const v = await tab(layerName, 'saves an agent', versions);
  await v.save(named(world, name), { modelSettings: { temperature } });
});

When('James takes the temperature off {string} again', async ({ world, versions, layerName }, name: string) => {
  const v = await tab(layerName, 'saves an agent', versions);
  await v.save(named(world, name), { modelSettings: null });
});

When('James saves {string} with the instructions {string}', async ({ world, versions, layerName }, name: string, instructions: string) => {
  const v = await tab(layerName, 'saves with new instructions', versions);
  await v.save(named(world, name), { instructions });
});

When('James saves {string} with the guardrail {string}', async ({ world, versions, layerName }, name: string, line: string) => {
  const v = await tab(layerName, 'saves a skill with a guardrail', versions);
  await v.save(named(world, name), { guardrails: [line] });
});

When('James saves {string} again with nothing changed', async ({ world, versions, layerName }, name: string) => {
  const v = await tab(layerName, 'saves again with nothing changed', versions);
  await v.save(named(world, name), {});
});

When('James asks for {string} to go live and Maya approves', async ({ world, versions, layerName }, name: string) => {
  const v = await tab(layerName, 'asks for a version to go live', versions);
  await v.publish(named(world, name));
});

When('James asks for the newest version of {string} to go live', async ({ world, versions, layerName }, name: string) => {
  const v = await tab(layerName, 'asks for a version to go live', versions);
  const asked = await v.ask(named(world, name));
  world.seen.request = asked.id;
  expect(asked.status, 'the request waits for Maya').toBe('pending');
});

When('Maya rejects it saying {string}', async ({ world, versions, layerName }, reason: string) => {
  const v = await tab(layerName, 'rejects a request', versions);
  await v.decide(world.seen.request, 'rejected', reason);
});

async function listed(world: World, v: Versions, name: string, version: number) {
  const lines = await v.changes(named(world, name), version);
  await record(`${name}: v${version} on the Versions tab`, lines);
  return lines;
}

Then('the Versions tab of {string} lists v{int} as {string}', async ({ world, versions, layerName }, name: string, version: number, one: string) => {
  const v = await tab(layerName, 'reads the Versions tab', versions);
  expect(await listed(world, v, name, version)).toEqual([one]);
});

Then('the Versions tab of {string} lists v{int} as {string} and {string}',
  async ({ world, versions, layerName }, name: string, version: number, one: string, two: string) => {
    const v = await tab(layerName, 'reads the Versions tab', versions);
    expect((await listed(world, v, name, version)).sort()).toEqual([one, two].sort());
  });

async function requestLists(world: World, v: Versions, name: string, expected: string[]) {
  named(world, name);
  const lines = await v.requested(world.seen.request);
  await record(`${name}: what the request lists`, lines);
  expect(lines.sort()).toEqual([...expected].sort());
}

Then('Maya sees {string} on the request for {string}', async ({ world, versions, layerName }, one: string, name: string) => {
  await requestLists(world, await tab(layerName, 'reads a request', versions), name, [one]);
});

Then('Maya sees {string} and {string} on the request for {string}',
  async ({ world, versions, layerName }, one: string, two: string, name: string) => {
    await requestLists(world, await tab(layerName, 'reads a request', versions), name, [one, two]);
  });

Given('Priya has turned review on for every agent publish in the team', async ({ world, versions, layerName }) => {
  const v = await tab(layerName, 'turns review on for agents', versions);
  world.cleanups.push(await v.reviewEveryAgentPublish());
});
