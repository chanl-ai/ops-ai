# Agent scripts

The repeatable part of a review, a test audit, a browser walk and the finder scorecard, run before an agent in
`.claude/agents/` reads anything, so the agent spends its context on judgement. Every path, command and person they
use comes from `.claude/project-profile.md`; a flag overrides a row. How the agents use them: `CONTRIBUTING.md`,
"Agents and their scripts".

| Script | Make target | Writes |
|---|---|---|
| `review_context.py` | `make agent-review-context [BASE=origin/develop]` | Diff stat, changed files by layer with the docs to read, tests added, new public surface, the leak, docs and lint checks |
| `test_audit.py` | `make agent-test-audit [BASE=] [DESIGN=] [PATHS=]` | Mutation score on the changed lines with each survivor, tests that cannot fail, duplicates, fixed waits, failure modes in the design with no test |
| `ui_walk.mjs` | `make agent-ui-walk ROUTES="/a /b" [AS=] [STATES=1] [ORIGIN=<url>] [ROLES_ENV=<file>] [VERBOSE=1]` | A screenshot per route, role and width, with page errors, failed requests, overflow and the mock states |
| `seed_canaries.py` | `make agent-canary`, `make agent-canary-score REPORT= KEY=` | A throwaway branch with planted bugs (committed past the hooks on purpose, since a planted bug is meant to fail them), the answer key kept apart, and a finder's recall and precision |
| `affected_usecases.py` | `make agent-affected-usecases [BASE=origin/develop] [HEAD=HEAD]` | The use cases, with layers, behind the files changed in a range, and the changed files no use case covers; the map is `usecase_map.json`, built from the use case coverage plan |
| `../lane_review.py review` | `make lane-review` (`LANE_REVIEW_MODEL=sonnet`, `LANE_REVIEW_CMD` for tests) | The one review before the push: a fresh `ops-code-reviewer` gets the diff against `origin/develop`, may read any file and run the touched tests, and sees no card, plan or builder notes; PASS writes `<git common dir>/lane-review/<head sha>`, CHANGES exits 1, a third run on a branch without a PASS exits 2 |
| `../lane_review.py status` | `make lane-review-status [DRY=1]` | After the push, the `review` commit status (success, `lane review PASS <model>`) on the head sha when its PASS record exists; exit 1 and nothing written when it does not |
| `project_profile.py`, `project_profile.mjs` | - | The profile reader the scripts share |

Each script takes `--help` and `--self-test`; `make agent-scripts-test` runs every self-test. Output lands under
`.logs/agents/`, which git ignores. The make fragment is listed in `docs/architecture/make.md`.
