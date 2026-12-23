// make uc runs an old .mjs use case only on the local stack. Any other TARGET goes to the Gherkin runner, which holds the
// refusals (staging, a branch, an unknown host). Runs in a temp tree with stand-in runners, so nothing here touches the checkout.
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

const UC_MK = resolve(fileURLToPath(new URL('.', import.meta.url)), '../../../make/uc.mk');

function tree(): string {
  const root = mkdtempSync(join(tmpdir(), 'uctarget-'));
  mkdirSync(join(root, 'docs/usecases/agents-service/scripts'), { recursive: true });
  mkdirSync(join(root, 'scripts'), { recursive: true });
  mkdirSync(join(root, 'packages/usecase-bdd'), { recursive: true });
  writeFileSync(join(root, 'Makefile'), `files_only_refuse =\ninclude ${UC_MK}\n`);
  writeFileSync(join(root, 'docs/usecases/agents-service/scripts/test-uc-9001-ui.mjs'), '');
  writeFileSync(join(root, 'scripts/usecase.mjs'), "console.log('old runner');\n");
  writeFileSync(join(root, 'packages/usecase-bdd/run.mjs'), "console.log('gherkin runner');\n");
  return root;
}

function uc(root: string, target: string): Promise<string> {
  return new Promise((done) =>
    execFile('make', ['-C', root, 'uc', 'UC=uc-9001', `TARGET=${target}`, 'LAYER=ui'], (_e, stdout, stderr) => done(`${stdout}\n${stderr}`)),
  );
}

test('a target other than local never reaches the old runner, so its refusals still apply', async () => {
  const root = tree();
  try {
    assert.match(await uc(root, 'local'), /old runner/);
    for (const target of ['staging', 'some-branch', 'https://example.com']) {
      const out = await uc(root, target);
      assert.match(out, /gherkin runner/, target);
      assert.doesNotMatch(out, /old runner/, target);
    }
    assert.ok(existsSync(root));
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
