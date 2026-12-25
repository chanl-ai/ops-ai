# Use cases as Gherkin stories

Status: current, sanity set only. `packages/usecase-bdd` runs use cases written as plain Given/When/Then stories
(`features/**/*.feature`) with [playwright-bdd](https://github.com/vitalets/playwright-bdd) at the api, sdk or ui
layer through one step library per area (`steps/`), on a stack that is already up. It never starts a stack. The older runner,
`packages/usecase-runner`, still runs every other use case and stays until the last step of the delivery plan deletes it.

## Run it

```bash
make uc UC=@sanity TARGET=local LAYER=all        # the sanity set on the :3016 stack, every layer
make uc UC=uc-224 TARGET=<branch> LAYER=api      # one use case on that branch's running preview
make uc UC=@readonly TARGET=staging LAYER=api    # only @readonly stories run on staging
make uc-then-check                               # what CI runs on a pull request that changes a Then line
```

| Variable | Values |
|---|---|
| `UC` | a use case id (`uc-224`, matched as the tag `@uc-224`) or a tag (`@sanity`, `@readonly`, `@knowledge`) |
| `TARGET` | `local` (:3016), a branch with a running preview (`make wt-list`), `staging`, or a URL |
| `LAYER` | `api`, `sdk`, `ui` or `all`; `cli` has no adapter yet |

A URL must be this machine (`localhost`, `127.0.0.1`), the staging app, or a host with a users file at
`packages/usecase-bdd/targets/<host>.json` (copy `targets/_example.json`; git ignores real ones). A users-file host must be an https
origin whose name does not say production. Anything else is refused before any sign-in, naming the file to add.

## What a run reports

Each story prints `WORKS`, `BROKEN` (at the step that failed, with the failure), `NOT AVAILABLE` (the layer has no
adapter for a phrase) or `NOT RUN` (its tags keep it off this target), and the result is written to `result.json`.
A story works only when its last result passed. The exit code covers the whole run, not each layer: 1 when a story
broke, 2 when no story worked or broke (nothing was checked) or the run could not start, otherwise 0. So
`LAYER=all` with api working and sdk and ui "not available" exits 0; read the per-story lines for each layer.

Every record a story makes carries the run prefix (`uc` + four digits + four hex). At the end the story's runs,
workflows, files and document type are removed and each is read back; `left behind: N` counts what is still there.

Passwords never go on a command line or into an error line: the Python bridge (`bridge.mjs`) gets each person's
password in `UC_PW_<PERSONA>` and its arguments on standard input, and redacts the passwords from any error.

## Tags

| Tag | Means |
|---|---|
| `@sanity` | one or two stories per area a person relies on; the whole set under 5 minutes |
| `@readonly` | makes nothing, so it may run on staging |
| `@model` | needs the scripted stand-in model, so it runs only where the target uses one (no paid calls) |
| `@uc-<n>` | the use case id |

## In CI

The use-case jobs run a story as `story-<tag>` (`scripts/ci_usecases.py`): its `@uc-<n>` tag, or `sanity` for a story
with no id. A changed feature file picks its own stories; a changed step, ability or runner file picks every story.
The nightly runs them all. Stories run one at a time, at every layer, on the job's stack. A pull request runs them
only with `ci:full`, like every use case. A flaky one goes on the skip list (`config/quarantine.json`) under the same
name, `story-uc-224`, and gates again when its feature file changes. A feature file with neither tag fails the `usecase-stories` check.

## Where this differs from the use-case design

The design is `docs/plans/ops-ai/workflows/usecase-redesign.md` in the platform hub.

| Design | Here | Why |
|---|---|---|
| Markings `staging`, `prod`, `exclusive` per use case and layer | Tags `@readonly` and `@model` | Only the sanity set is converted, and none of it changes a team-wide setting or runs on production; the markings come with the first story that needs them |
| The runner refuses a story whose marking lacks the target | The story is reported `NOT RUN` with the reason | A tag run (`@sanity`) mixes stories; refusing the whole run for one story would hide the rest. A single `UC=<id>` that is not run still exits 2 |
| Feature files beside each area's how-to pages | `packages/usecase-bdd/features/<area>/` | playwright-bdd reads one features folder; moving them waits for the area's conversion, one area at a time |
| A lint: a When needs an earlier step that reads | Not built | Listed as not covered; the sanity stories are hand-checked for it |
| The old runner is deleted as its own last step | Same: step 12 of the delivery plan deletes `packages/usecase-runner` | No difference; conversion moves areas here, the deletion is separate |

## Working here

Rules for agents: [packages/usecase-bdd/CLAUDE.md](../../../packages/usecase-bdd/CLAUDE.md).
