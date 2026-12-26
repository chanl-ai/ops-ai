import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, realpathSync } from 'node:fs';
import { dirname, join, resolve, sep } from 'node:path';

import type { NextConfig } from 'next';

// What's new and Coming next: the unreleased fragments under the repo's changelog/ (one file each, the file name its id)
// and the folded releases under changelog/releases/ (one file each, the version its name), with roadmap.json, read once
// here and inlined into the build, so the console shows the list it was built with.
const repoRoot = resolve(process.cwd(), '../..');
const changelogDir = join(repoRoot, 'changelog');
const jsonFiles = (dir: string) => (existsSync(dir) ? readdirSync(dir).filter((f) => f.endsWith('.json')) : []);
const fragments = jsonFiles(changelogDir).map((f) => ({ id: f.replace(/\.json$/, ''), version: '', ...JSON.parse(readFileSync(join(changelogDir, f), 'utf8')) }));
const releases = jsonFiles(join(changelogDir, 'releases')).flatMap((f) => {
  const release = JSON.parse(readFileSync(join(changelogDir, 'releases', f), 'utf8'));
  return (release.entries ?? []).map((e: object, i: number) => ({ ...e, id: `${release.version}-${i}`, version: release.version, date: release.date }));
});
const changelog = [...fragments, ...releases];
const roadmapFile = join(repoRoot, 'roadmap.json');
const roadmap = existsSync(roadmapFile) ? JSON.parse(readFileSync(roadmapFile, 'utf8')) : [];

// The version What's new shows: OPS_VERSION and OPS_COMMIT when the build is given them (the image has no .git:
// deploy/fly/stg_deploy.sh passes them as build args), else read from git here. Empty when neither answers.
const git = (args: string[]) => {
  try {
    return execFileSync('git', args, { cwd: repoRoot, stdio: ['ignore', 'pipe', 'ignore'] })
      .toString()
      .trim();
  } catch {
    return '';
  }
};
const version = process.env.OPS_VERSION || git(['describe', '--tags', '--exact-match', '--match', 'v*', 'HEAD']);
// A full SHA (deploy/release/images.sh passes one) is cut to the short form people compare.
const commit = (process.env.OPS_COMMIT || git(['rev-parse', '--short', 'HEAD'])).slice(0, 8);
// The branch an untagged build came from; a detached checkout answers HEAD, which names nothing.
const branchRaw = process.env.OPS_BRANCH || git(['rev-parse', '--abbrev-ref', 'HEAD']);
const branch = branchRaw === 'HEAD' ? '' : branchRaw;

// A lane's node_modules links into the main checkout (scripts/lane.sh), so `next` resolves to a real path outside this
// tree, and Turbopack, whose root is this tree, answers "Could not find the Next.js package" and every request 500s.
// Its root is then the nearest folder holding both. In the main checkout `next` is inside the tree and nothing is set.
const treeRoot = resolve(process.cwd(), '../..');
let nextDir = '';
try { nextDir = realpathSync(join(process.cwd(), 'node_modules/next')); } catch { /* no install yet: Next reports it */ }
let turbopackRoot = treeRoot;
while (nextDir && !(nextDir + sep).startsWith(turbopackRoot + sep) && dirname(turbopackRoot) !== turbopackRoot) turbopackRoot = dirname(turbopackRoot);

const nextConfig: NextConfig = {
  ...(turbopackRoot !== treeRoot ? { turbopack: { root: turbopackRoot } } : {}),
  // Next's development badge sits over the bottom-left corner, where the Settings sidebar's last row is (PM test 10-29).
  devIndicators: false,
  // A cloud box serves `next dev` through a proxy on its own host name; Next 16 refuses dev assets from any other origin.
  // Next blocks its dev live-reload channel for any host not listed, and a page opened at 127.0.0.1 then never hydrates
  // in a browser, so both loopback names are always allowed.
  allowedDevOrigins: [
    "127.0.0.1",
    "localhost",
    ...(process.env.OPS_PUBLIC_ORIGIN ? [new URL(process.env.OPS_PUBLIC_ORIGIN).hostname] : []),
  ],
  env: { OPS_CHANGELOG: JSON.stringify(changelog), OPS_ROADMAP: JSON.stringify(roadmap), NEXT_PUBLIC_OPS_VERSION: version, NEXT_PUBLIC_OPS_COMMIT: commit, NEXT_PUBLIC_OPS_BRANCH: branch },
  // The console image ships Next's traced server alone (deploy/fly/Dockerfile, target console). Traced from the
  // workspace root, so packages pnpm links from there are found.
  ...(process.env.OPS_CONSOLE_STANDALONE === '1' ? { output: 'standalone', outputFileTracingRoot: resolve(process.cwd(), '../..') } : {}),
  // A use-case run serves its own build beside `make up`'s dev server; Next locks the build directory it uses, so the
  // run names its own.
  distDir: process.env.OPS_CONSOLE_DIST_DIR || '.next',
  // A use-case run hands Next its own tsconfig (extending this folder's), because Next writes the build directory's
  // type globs into whichever tsconfig it reads; the committed file then never changes during a run.
  typescript: {
    tsconfigPath: process.env.OPS_CONSOLE_TSCONFIG || 'tsconfig.json',
    // The cached production build a use case runs on is made once per source hash; `pnpm verify` is the type check,
    // so the build does not repeat it (and another branch's unfinished types do not stop the run).
    ignoreBuildErrors: process.env.OPS_CONSOLE_SKIP_TYPECHECK === '1',
  },
  // Old addresses answer one 307 to their page, before any page renders (a redirect() inside a page streams a 200).
  // The query carries through, so a link that opened one tool call (?id=) or a filtered list (?q=) opens the same thing.
  async redirects() {
    return [
      { source: '/logs/tool-calls', destination: '/tools/calls', permanent: false },
      { source: '/settings/policies', destination: '/policies', permanent: false },
      { source: '/account', destination: '/settings/account', permanent: false },
      { source: '/account/security', destination: '/settings/account/security', permanent: false },
      { source: '/risk/corpus', destination: '/risk/library', permanent: false },
    ];
  },
  // The consent page is where a person lets an assistant use their team's tools; if another site could frame it, a
  // lookalike could click Allow for them. X-Frame-Options covers browsers that ignore CSP.
  async headers() {
    return [
      {
        source: '/oauth/:path*',
        headers: [
          { key: 'Content-Security-Policy', value: "frame-ancestors 'none'" },
          { key: 'X-Frame-Options', value: 'DENY' },
          { key: 'Cache-Control', value: 'no-store' },
        ],
      },
    ];
  },
  experimental: {
    // Dev and build default to one worker per core and take several GB between them. Two workers compile the console
    // as fast as the dev loop needs, and worker threads stay off so a crash takes one process, not the server.
    cpus: 2,
    workerThreads: false,
    // Turbopack holds its task graph in memory; 'full' drops what a snapshot already wrote to disk after every one.
    turbopackMemoryEviction: 'full',
  },
};

export default nextConfig;
