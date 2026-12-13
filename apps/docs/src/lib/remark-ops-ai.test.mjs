// Run from apps/docs: node --test src/lib/
import assert from 'node:assert/strict';
import path from 'node:path';
import { test } from 'node:test';

import { remark } from 'remark';
import remarkGfm from 'remark-gfm';
import { visit } from 'unist-util-visit';

import { remarkOpsAi } from './remark-ops-ai.mjs';
import { repoIndex } from './repo.mjs';

async function render(markdown) {
  const file = { path: path.join(repoIndex().root, 'docs/guide/overview.md'), value: markdown, data: {} };
  const processor = remark().use(remarkGfm).use(remarkOpsAi, { throwOnError: false });
  const tree = await processor.run(processor.parse(markdown), file);
  return { tree, errors: file.data.opsAi?.errors ?? [] };
}

const jsxNamed = (tree, name) => {
  const found = [];
  visit(tree, (n) => n.type?.startsWith('mdxJsx') && n.name === name, (n) => void found.push(n));
  return found;
};
const attr = (node, name) => node.attributes.find((a) => a.name === name)?.value;

test('a lone video on this site plays as a captioned video served from the site', async () => {
  const { tree, errors } = await render(
    '# T\n\n![Create the agent](https://opsai.chanl.ai/docs/media/wealth-agent-1-create.mp4)\n',
  );
  assert.deepEqual(errors, []);
  const [video] = jsxNamed(tree, 'OpsVideo');
  assert.ok(video, 'no OpsVideo element');
  assert.equal(attr(video, 'src'), '/media/wealth-agent-1-create.mp4');
  assert.equal(attr(video, 'caption'), 'Create the agent');
});

test('a video that is not under docs/ is a broken link', async () => {
  const { errors } = await render('# T\n\n![Missing](https://opsai.chanl.ai/docs/media/no-such-video.mp4)\n');
  assert.equal(errors.length, 1);
  assert.match(errors[0], /no such/);
});
