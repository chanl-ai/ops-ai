# experiments

Prototypes with made-up data. No product code, test suite or package imports anything here, and nothing here imports
product code. Staging serves them at `/risk-lab` behind their own password (`docs/background/risk-team-lab.md`).

| Folder | What it holds |
|---|---|
| `risk-team/` | The risk team's screens, prototype, deck, four document generators, and the lab server that serves them |
| `documents-split-view/` | Static pages: the document split-view mocks and the reading bake-off results |

## Rules

- Every bank, person and account is fictional. The bank is Harborline; never name a real bank or customer.
- The lab's Generate form is reachable from the internet. Any change to `risk-team/lab/jobs.py` keeps its checks: input of
  at most 64 KB, one job at a time, 60 seconds, file references confined to the job folder, no secrets in the child.
  Run `uv run pytest -q experiments/risk-team/lab/tests` after a change there.
- The generators are kept as their own checks proved them, so ruff skips `risk-team/generators/`.

## Known traps

- A `${VAR}` in `deploy/fly/processes.toml` that is unset stops every process => default it in `deploy/fly/env.sh`.
