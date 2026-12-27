// The documents area's phrases. Each Then is asked twice: before the When (it must not hold yet) and after (it
// must), both for this run's own read and cases only.
import { expect } from '@playwright/test';
import { Given, When, Then } from './fixtures.ts';
import { Ui } from '../abilities/ui.ts';
import type { Facts, Persona } from '../abilities/target.ts';

async function record($testInfo: any, label: string, value: unknown) {
  await $testInfo.attach(label, { body: JSON.stringify(value, null, 2), contentType: 'application/json' });
}

Given('James has published a copy of the mailed document workflow that sends every read to a person to check',
  async ({ layer, world, $testInfo }) => {
    const made = await layer.publishCopy();
    Object.assign(world, { workflowId: made.workflowId, typeId: made.typeId });
    world.workflowIds.push(made.workflowId);
    await record($testInfo, 'published', made);
    expect(made.stage).toBe('live');
  });

Given('James has sent in the faxed levy notice', async ({ layer, world, $testInfo }) => {
  world.run = await layer.sendNotice(world.workflowId!);
  world.runIds.push(world.run.runId);
  world.fileIds.push(world.run.fileId);
  world.before = await layer.facts(world.run);
  await record($testInfo, 'before: the read and its cases', world.before);
  expect(world.run.status, 'the notice stops at the check').toBe('waiting');
});

Given('the read shows the name {string} and the amount {string}', async ({ world }, name: string, amount: string) => {
  expect(world.before!.values.name).toBe(name);
  expect(money(world.before!.values.amount)).toBe(amount);
});

When('Maya types {string} over the name and approves', async ({ layer, world, $testInfo }, typed: string) => {
  const sent = await layer.correctAndApprove(world.run!, 'name', typed);
  await record($testInfo, 'sent', sent);
  expect(sent.edited.name).toBe(typed);
  world.after = await layer.facts(world.run!, true);
  for (const c of world.after.cases) world.runIds.push(c.runId);
  await record($testInfo, 'after: the read and its cases', world.after);
  if (layer instanceof Ui) await layer.showRun(world.run!);
});

Then('the read shows a correction of the name to {string} by {word}', async ({ world }, name: string, who: string) => {
  const by = world.t.people[who as Persona].email;
  const corrected = (f: Facts) => f.corrections.some((c) => JSON.stringify(c).includes(name) && JSON.stringify(c).includes(by));
  expect(corrected(world.before!), 'no correction before Maya acts').toBe(false);
  expect(corrected(world.after!), `a correction by ${who}; run errors: ${JSON.stringify(world.after!.errors)}`).toBe(true);
});

Then('a levy case opens for {string}', async ({ world }, name: string) => {
  const named = (f: Facts) => f.cases.filter((c) => c.name === name).length;
  expect(named(world.before!), 'no case before Maya acts').toBe(0);
  expect(named(world.after!), `one case for ${name}; run ${world.after!.run} ${world.after!.outcome ?? ''}`).toBe(1);
});

Then('the amount stays {string}', async ({ world }, amount: string) => {
  expect(money(world.before!.values.amount)).toBe(amount);
  expect(world.after!.cases.map((c) => money(c.amount))).toEqual([amount]);
});

const money = (v: unknown) => Number(String(v).replace(/,/g, '')).toFixed(2);
