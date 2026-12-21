# usecase-bdd

Use cases as plain Given/When/Then stories, run at the api, sdk or ui layer on a stack that is already up. It never
starts a stack. Only the sanity set is converted; every other use case still runs through `packages/usecase-runner`.

```bash
make uc UC=@sanity TARGET=local LAYER=all        # the sanity set on the :3016 stack, every layer
make uc UC=uc-224 TARGET=<branch> LAYER=api      # one use case on that branch's running preview
make uc UC=@readonly TARGET=staging LAYER=api    # only @readonly stories run on staging
```

Targets, the per-story report, exit codes, tags and where this differs from the use-case design:
[docs/packages/usecase-bdd/overview.md](../../docs/packages/usecase-bdd/overview.md). Agent rules:
[CLAUDE.md](CLAUDE.md).
