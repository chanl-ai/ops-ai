---
name: ops-handback
description: A builder's last step. Stop your own preview, push the branch, confirm the tree is clean, delete apps/*/.next, and pass make agent-handback-check. The lane's tree stays when the branch merges and takes the lane's next branch. Use at the end of every build or fix in a lane tree.
allowed-tools: Bash(make *) Bash(uv run *) Bash(python3 *) Read Grep Glob
---

# ops-handback

<!-- Generated from `docs/guide/skills/ops-handback.md` by `scripts/agent_skills.py`; change the page, not this file. -->

Make targets: make agent-handback-check, make wt-stop.

## When to use it

You work in your lane's one tree. Build output and a running stack are what fill the disk, so you stop the preview and
delete `apps/*/.next` before you hand back; the tree itself stays, when the branch merges too, and
`make lane` puts the lane's next branch in it. `make lane-close BRANCH=<branch>` removes the tree, at the end of the lane.

## Where a worktree starts

- Only `scripts/lane.sh <lane> <branch>` (`make lane LANE=<lane> BRANCH=<branch>`) makes a tree, at
  `ops-ai-worktrees/<lane>` from `origin/develop`. A raw `git worktree add` is refused.
- A later slice or a fix round reuses the tree: run `lane.sh` again with the new branch after the previous slice is
  pushed and the tree is clean. Only the lane's builder switches its tree.
- The main checkout is the shared local develop. Only the release keeper updates it; never commit, pull or switch
  branches there.

## Steps

1. `make wt-stop BRANCH=<branch>` if you started a preview. It stops only that preview's own pids.
2. `git push` the branch (never force, never to develop or main).
3. `git status --porcelain` prints nothing. If it prints files, commit or drop them first. Never stash.
4. Delete `apps/*/.next` in the tree. Do not remove the tree.
5. From the main checkout: `make agent-handback-check BRANCH=<branch>` prints `ok:`. Paste that line in the report.
   It fails while the tree is dirty or unpushed, while the branch is not on origin or the local branch is ahead, and
   while the branch's preview still runs.

A reviewer's revert test runs in `ops-ai-review`, never in a lane tree, and is restored before the report.

## Proof

```bash proof
cd scripts/agents && uv run --no-project --with pytest python -m pytest -q test_handback_check.py
```
