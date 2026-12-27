// scripts/check-public-pages.mjs holding every reader page to the user-page rules, one case per rule: prose and Status
// lines as well as code spans, the process phrases, a service name, Title Case headings, filler words, the "X is a Y,
// not a Z" inversion, and a make target or repository path written in plain text. Each case names what it counts and
// holds a clean control, so a rule that fires on everything fails too.
import assert from 'node:assert/strict';
import test from 'node:test';

import * as check from '../../scripts/check-public-pages.mjs';
import { SITE, tabOfPage } from './nav.mjs';

const page = (body, status = 'Status: current.') => `# Add a team\n\n${status}\n\n${body}\n`;
const found = (md, options) => check.offencesOfText(md, options);

test('a Status line with words after it counts, a bare one does not', () => {
  assert.deepEqual(found(page('Open Teams.', 'Status: current. Run end to end through the console.')), { 'status line': 1 });
  assert.deepEqual(found(page('Open Teams.', 'Status: draft for review.')), {});
  assert.deepEqual(found(page('Open Teams.')), {});
});

test('the phrases that describe how the docs were made count in prose, not in a code span or block', () => {
  const said = ['Each step is checked against the code.', 'It was tested end to end.', 'Decided 2026-12-01: teams stay.'];
  for (const sentence of said) assert.deepEqual(found(page(sentence)), { 'process phrase': 1 }, sentence);
  assert.deepEqual(found(page('Each step runs against the code.')), {});
  assert.deepEqual(found(page('The log line `checked against the schema` is quoted.')), {});
  assert.deepEqual(found(page('```text\nchecked against the schema\n```')), {});
});

test('a service name counts in prose outside Deploy and operate, not in code, and a word that ends the same way never does', () => {
  assert.deepEqual(found(page('The agents-service stores each draft.')), { 'service name': 1 });
  assert.deepEqual(found(page('The agents-service stores each draft.'), { allowServices: true }), {});
  assert.deepEqual(found(page('Set the URL of `agents-service` in the file.')), {});
  assert.deepEqual(found(page('```sh\nrun agents-service\n```')), {});
  assert.deepEqual(found(page('A self-service page lists each team.')), {});
  assert.equal(tabOfPage('deploy/install.md'), 'Deploy and operate');
});

test('a Title Case heading counts, a sentence case one with a product name does not', () => {
  assert.deepEqual(found(page('Open Teams.').replace('# Add a team', '# Add A New Team')), { 'title case heading': 1 });
  assert.deepEqual(found(page('Open Teams.').replace('# Add a team', '# Add a team in Ops AI')), {});
});

test('product and proper names in a heading are not Title Case', () => {
  for (const heading of ['Install with Docker Compose', 'SQL Server and Azure SQL', 'Sign in with Microsoft Entra ID']) {
    assert.deepEqual(found(page('Open Teams.').replace('# Add a team', `# ${heading}`)), {}, heading);
  }
  assert.deepEqual(found(page('Open Teams.').replace('# Add a team', '# Add Each Team Member')), { 'title case heading': 1 });
});

test('the filler words count in prose, not inside a longer word or a code span', () => {
  for (const word of ['simply', 'just', 'easy', 'obviously', 'of course']) {
    assert.deepEqual(found(page(`You can ${word} open Teams.`)), { 'filler word': 1 }, word);
  }
  assert.deepEqual(found(page('Use a just-in-time grant. Run `just` to open Teams. Justify the change.')), {});
});

test('"X is a Y, not a Z" counts, a plain comparison does not', () => {
  assert.deepEqual(found(page('A team is a boundary, not a folder.')), { inversion: 1 });
  assert.deepEqual(found(page('A team is a boundary. A folder is not a team.')), {});
});

test('a repository path or a make target written in plain text counts like one in a code span', () => {
  assert.deepEqual(found(page('Open services/agents/src/app.py to see the route.')), { 'repository path': 1 });
  assert.deepEqual(found(page('Run make docs-verify before you push.')), { 'make target': 1 });
  assert.deepEqual(found(page('Make sure the team exists, then open it.')), {});
});

test('a page that follows the rules has no offence', () => {
  assert.deepEqual(found(page('Open **Teams** in the console, then choose **Add a team**.')), {});
});

test('the list of pages that need a docs review follows the reader tabs: a missing or a stale page is a problem', () => {
  const pages = ['docs/deploy/upgrade.md', 'docs/guide/quickstart.md'];
  const list = (...lines) => `# static\npage ^changelog/x\\.json$\n${check.LIST_MARK}\n${lines.join('\n')}\n`;
  const media = ['docs/media/task.gif'];
  const fine = list(...check.reviewListLines(pages, media));
  assert.deepEqual(check.pageListProblems(fine, pages, media), []);
  assert.match(check.pageListProblems(fine, [...pages, 'docs/security/model-calls.md'], media).join(' '), /model-calls/);
  assert.match(check.pageListProblems(fine, pages.slice(1), media).join(' '), /upgrade/);
  assert.match(check.pageListProblems(fine, pages, [...media, 'docs/media/new.mp4']).join(' '), /new\\\.mp4/);
  assert.match(check.reviewListLines(pages).join('\n'), /^newpage \^docs\/deploy\/\[\^\/\]\+\\\.md\$$/m);
});

test('the images, videos and diagram sources a reader page uses are on the review list', () => {
  const md = [
    '![Task](https://opsai.chanl.ai/docs/media/task.gif)',
    '<video src="https://opsai.chanl.ai/docs/media/tour.mp4" controls></video>',
    '![Flow](../diagrams/flow.svg) and a [link](https://example.com/a.png) and [page](other.md)',
  ].join('\n\n');
  assert.deepEqual(check.assetPaths('docs/guide/x.md', md), [
    'docs/diagrams/flow.svg',
    'docs/diagrams/flow.yaml',
    'docs/media/task.gif',
    'docs/media/tour.mp4',
  ]);
  assert.deepEqual(check.assetPaths('docs/guide/x.md', 'No picture here.'), []);
});

test('Deploy and operate is a reader tab, so its pages are held to the same rules', () => {
  const tabs = Object.fromEntries(SITE.map((t) => [t.tab, Boolean(t.public)]));
  assert.deepEqual(tabs, { Docs: true, 'Deploy and operate': true, Security: true, Reference: true, Contributing: false });
});
