// A wedged Docker Desktop never returns from a container start. The start must give up naming Docker, remove its own
// half-started container, and a reaper listing containers must not hang either.
import assert from "node:assert/strict";
import { chmodSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { reapHarnessContainers, startHarnessContainer } from "./harness.ts";

function fakeDocker(script: string) {
  const dir = mkdtempSync(join(tmpdir(), "fake-docker-"));
  const log = join(dir, "calls.log");
  writeFileSync(
    join(dir, "docker"),
    `#!/bin/sh\necho "$@" >> "${log}"\n${script}\n`,
  );
  chmodSync(join(dir, "docker"), 0o755);
  process.env.PATH = `${dir}:${process.env.PATH}`;
  return () => readFileSync(log, "utf8");
}

test("a container start that never returns fails naming Docker and removes its own container", () => {
  const calls = fakeDocker(
    'case "$1" in run) exec sleep 30;; ps) echo cid-created;; esac',
  );
  assert.throws(
    () => startHarnessContainer(["img"], 500),
    /Docker did not start the container within 0\.5 s/,
  );
  assert.match(
    calls(),
    new RegExp(`ps -aq --filter label=ops\\.harness\\.owner=${process.pid}`),
  );
  assert.match(calls(), /rm -f cid-created/);
});

test("listing containers to reap gives up when Docker does not answer", () => {
  fakeDocker("exec sleep 30");
  const started = Date.now();
  reapHarnessContainers(500);
  assert.ok(Date.now() - started < 5000);
});
