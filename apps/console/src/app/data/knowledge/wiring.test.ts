import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

// The console's tests draw no component, so a rule held in a tested function is only as good as the line that calls
// it. Each test here reads the caller and fails when that line goes back to what it was: the function's own tests stay
// green then, which is how each of these faults was shipped once.

const src = join(dirname(fileURLToPath(import.meta.url)), '..', '..', '..');
const read = (...path: string[]) => readFileSync(join(src, ...path), 'utf8');

test('the bases list says what became of a new base’s files through the one message, never its own success toast', () => {
  const page = read('app', 'data', 'knowledge', 'page.tsx');
  assert.match(page, /const said = baseCreated\(made\);/);
  assert.match(page, /toastAdded\(said\.added,/);
  assert.match(page, /\?tab=\$\{said\.tab\}/);
  assert.doesNotMatch(page, /toast\.success\(`Created /);
});

test('the knowledge address shown to people is built by the function that adds /v1 to the service’s own root', () => {
  assert.match(read('lib', 'api', 'index.ts'), /export const knowledgeApiUrl = knowledgeAddress\(knowledgeUrl, baseUrl\);/);
});

test('both Add page dialogs look a title up through the one function that also asks by the stored name', () => {
  for (const file of [['components', 'knowledge', 'add-data-source.tsx'], ['app', 'data', 'sources', '[id]', 'page.tsx']]) {
    const text = read(...file);
    assert.match(text, /lookUpTitle\(/, file.join('/'));
    assert.doesNotMatch(text, /titleClash\(/, file.join('/'));
  }
});

test('the source page writes a page under the name the service gives it, or the replaced page’s own', () => {
  assert.match(read('app', 'data', 'sources', '[id]', 'page.tsx'), /name: \(replaces && replacing\.current\?\.path\) \|\| pageName\(input\.title\)/);
});

test('the Add data source menu, its Connect an app dialog and the empty tabs all follow the one switch', () => {
  const hook = read('components', 'knowledge', 'add-data-source.tsx');
  assert.match(hook, /items=\{addChoices\(\)\.map\(/);
  assert.match(hook, /\{offers\('apps'\) && \(\s*<AddSourceWizard/);
  assert.match(hook, /if \(!offers\(c\)\) return;/);
  assert.doesNotMatch(hook, /label: 'Connect an app'/);
  const sources = read('components', 'knowledge', 'kb-sources-tab.tsx');
  assert.match(sources, /const empty = emptySources\(\);/);
  assert.doesNotMatch(sources, /add\.show\('apps'\)/);
  assert.match(read('components', 'knowledge', 'kb-documents-tab.tsx'), /emptyDocumentsHint\(\)/);
});

// The sync route answers once the run ends, so a screen learns of the run only by reading while the call is in flight.
test('the source, its runs and its base are read again while a sync call has not answered', () => {
  const hooks = read('hooks', 'knowledge-queries.ts');
  for (const name of ['useSource', 'useSourceRuns', 'useKnowledgeBase']) {
    const body = hooks.slice(hooks.indexOf(`export const ${name} = `)).split('\nexport ')[0];
    assert.match(body, /const asked = useSyncAsked\(/, name);
    assert.match(body, /pollWhile\(asked \|\|/, name);
  }
  assert.match(hooks, /useSyncSource = \(\) => useWrite\([\s\S]{0,200}SYNC_ASKED\)/);
});
