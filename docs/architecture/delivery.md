# Delivery

Status: current, updated 2026-11-18. What is proven, what is still open, and the questions only the bank can answer.

Each claim below names the use case or experiment that proves it, so a reviewer can run the check instead of trusting
the sentence. Use cases run on the scripted model; experiments marked "real model" used a small number of real calls.

## What is proven

Experiments are under `docs/services/agents-service/experiments/`; use cases under `docs/usecases/`, run with
`make usecase-test UC=<id>`.

| Claim | Evidence | Status |
|---|---|---|
| A chat agent, a simple workflow and a complex workflow run through the same four thread calls | uc-003, uc-004; `services/agents-service/scripts/prove-graphs.py` (real model) | Holds |
| A chat turn streams an answer with a citation | uc-001 | Holds |
| A write tool pauses the turn, and an approval with step-up resumes it | uc-002 | Holds |
| A paused workflow decided from the console's Reviews resumes once, and a repeated decision does not resume again | uc-008 | Holds |
| A paused thread survives a SIGKILL and a restart | uc-005; [own-checkpointer](../services/agents-service/experiments/own-checkpointer.md) | Holds |
| Our asyncpg checkpointer passes LangGraph's conformance suite (81 cases) and removes every LGPL package | [own-checkpointer](../services/agents-service/experiments/own-checkpointer.md) | Holds |
| Row-level security on the checkpointer tables stops one tenant reading another's checkpoints | [own-checkpointer](../services/agents-service/experiments/own-checkpointer.md) | Holds in tests; the service runs as one tenant today |
| A thread paused on version 1 finishes on version 1 after versions 2 and 3 are published | [pause-survives-graph-change](../services/agents-service/experiments/pause-survives-graph-change.md) | Holds |
| Two processes cannot run one thread; a run killed mid-node is recovered by the sweeper in about 5.5 s | [leases-and-sweeper](../services/agents-service/experiments/leases-and-sweeper.md) | Holds |
| A stale owner cannot write after a takeover: checkpoints, journal, status, timers, tool writes | [fencing](../services/agents-service/experiments/fencing.md), [fence-on-takeover](../services/agents-service/experiments/fence-on-takeover.md) | Holds, with the residuals listed in durability-failure-and-audit.md |
| A write tool that asks runs only with an approval token bound to its input hash (writes run without asking by default, row E49); money needs two approvers | [gateway-approval-token](../services/agents-service/experiments/gateway-approval-token.md); uc-007 | Holds, with the [prototype shortcuts](identity-and-tenancy.md#prototype-shortcuts-still-in-the-code) |
| Step-up is verified for signature, subject and age; a workflow review's requester cannot decide it; one person cannot be both money approvers | [approval-trust](../services/agents-service/experiments/approval-trust.md); uc-009 | Holds; `POST /v1/threads/{id}/approvals` runs the same decider check as decide (row E51) |
| An approved write re-sent after a crash runs once at the gateway | [gateway-approval-token](../services/agents-service/experiments/gateway-approval-token.md) | Holds |
| SLA timers warn, breach, escalate and time out into the outcome pinned in the definition | uc-006; [timers-and-sla](../services/agents-service/experiments/timers-and-sla.md) | Holds |
| Checkpoint storage stays bounded with references in state and pruning after the journal | [checkpoint-growth](../services/agents-service/experiments/checkpoint-growth.md) | Holds |
| The runtime adds under 150 ms to a chat turn | [chat-turn-latency](../services/agents-service/experiments/chat-turn-latency.md) (real model) | Holds: 52 to 89 ms at p50 |
| Redelivered mail opens no second case; replies to a busy case queue in order | [mailbox-adapter](../services/agents-service/experiments/mailbox-adapter.md) | Holds on a fake mail source; a real tenant is not run |
| The lock has no copyleft beyond file-level MPL-2.0, and makes no outbound call under a socket guard except tiktoken's first download | [dependencies.md](dependencies.md) | Holds with one condition: vendor the tiktoken encoding |
| Delegation tokens with an `act` claim from the IdP | Not run | Open |
| The engine conformance suite passes on the LangGraph adapter (13 tests) | [conformance-suite](../services/agents-service/experiments/conformance-suite.md) | Holds; no `Engine` interface and no second engine yet |
| A re-run agent node replays its recorded model call; route to people stops a workflow at a step end and skips the rest | [conformance-suite](../services/agents-service/experiments/conformance-suite.md) | Holds on the LangGraph adapter |
| Every graph model call writes a usage row; a thread pauses for a person when its budget is spent; metering adds about 3 ms per call | [cost-and-budgets](../services/agents-service/experiments/cost-and-budgets.md) | Holds on the scripted model; chat routes are not metered and key budgets admit every key |
| A person signs in, refreshes and signs out; members and roles; every write is audited; anonymous and foreign tokens are refused; another service verifies tokens from JWKS | uc-021, uc-023, uc-025, uc-026 | Holds |
| A builder manages a tool module; every call runs through the registry and is logged with its verified caller | uc-010, uc-011 | Holds |
| Tools import from OpenAPI and MCP; a credential is a secret that never comes back; egress only to allowed hosts | uc-012, uc-013 | Holds |
| An agent and a workflow go from draft to published with a second person's approval, from the API and the console | uc-018, uc-019 | Holds |
| Chat starts a workflow and a reviewer approves its step | uc-020 | Holds |
| An agent runs on the model alias its publisher chose, through models-service | uc-028 | Holds on the scripted model |
| An approval outlives its token | uc-027 | Holds |
| In-run grading agrees with a person | Not run | Open |

## How a claim becomes proven

| Rule | Detail |
|---|---|
| One use case per user-facing operation | `docs/usecases/<service>/<topic>.md` plus one script per layer, run by `make usecase-test` |
| Name the non-vacuous check | Each use case and experiment names the check that fails when the behaviour breaks; it is watched to fail once with its guard removed |
| Scripted model for volume | Real model calls only for an approved baseline, ten per experiment at most |
| Experiments write facts | One file per experiment under `docs/services/agents-service/experiments/`: what was built, measurements, failure modes, gotchas, verdict |
| Code from an experiment stays only if `make verify` is green and a test was watched to fail | Otherwise it is removed |

## What is still open

| Work | Why it matters | Where it is described |
|---|---|---|
| Reviews, Cases and decisions in their own package, `ops_hitl` | The code lives in agents-service, so a deployment cannot run workflows without it | [Service map](service-map.md#steps-left) |
| Schedule, webhook, email and poll triggers in one package, `ops_triggers` | Each channel starts runs its own way today | [Service map](service-map.md#steps-left) |
| Several services in one process | `deploy/host` starts each service as its own process from one image; embedding several in one process is not built | [Service map](service-map.md#deployment-targets) |
| SQL Server and Azure SQL at run time | The store, service-kit and identity tests pass on SQL Server 2025 in CI and the schema scripts are ready for a DBA; no install has run every service on it end to end yet | [Azure SQL](../guide/azure-sql.md) |
| Delegation tokens with an `act` claim from the bank's identity provider | platform-service mints the tokens today; one issued by an outside provider is untested (open question 6) | [Identity and tenancy](identity-and-tenancy.md) |
| Grading quality | The grade node is a judge prompt with unknown calibration; the cheapest proof is 30 drafts scored by the judge and by a person | [Human in the loop](human-in-the-loop.md) |
| A reviewer's day | The Reviews queue for days-long pauses has not been walked by an operator with five paused cases | [Human in the loop](human-in-the-loop.md) |

## Gaps known from the experiments

| Gap | Where it is described |
|---|---|
| A gateway that dies mid-write leaves an unknown outcome; needs a reconciler | [durability-failure-and-audit.md](durability-failure-and-audit.md) |
| A recovery after the approval token's TTL has no re-review path | [human-in-the-loop.md](human-in-the-loop.md) |
| Events are stored only when a run ends; no re-attach or per-thread `seq` | [api.md](api.md) |
| Inbox race between the state check and the insert | [channels-and-deployments.md](channels-and-deployments.md) |
| Migrate checks node names only | [definitions-and-versions.md](definitions-and-versions.md) |
| Prototype trust shortcuts | [identity-and-tenancy.md](identity-and-tenancy.md#prototype-shortcuts-still-in-the-code) |
| No retention job; checkpoint pruning is not scheduled | [data.md](data.md) |

## Open decisions

| Decision | Options | Default until decided |
|---|---|---|
| May a chat user approve their own drafted write? (open question 18) | Never; for non-money write classes a published policy names; per risk tier | The person who asked is refused (403 `own_request`) unless they hold Approvals · decide in the team, which only Admin holds by default (register row E62); workflow reviews refuse the requester, and a money call through the gateway needs two distinct approvers |
| Graph runtime: the open-source LangGraph library or LangGraph's hosted Agent Server | Library with our leases, sweeper, timers and event log; Agent Server as a paid product | The open-source library with our own durability code; Agent Server stays an option for later |

The engine was settled on 2026-10-16: `ops_engine` with LangGraph as the runner on PostgreSQL, with no Temporal
adapter. The decision records list further questions with defaults: the timer poll interval, the fence store in the
gateway and external schedulers ([ADR-0016](decisions/fencing-and-timers.md)).

## Open questions

Questions only the bank can answer. Specs and decision records cite them by number; a settled question is removed and
its number is not reused.

| # | Question | Blocks |
|---|---|---|
| 1 | Which Kubernetes platform and regions; is any public cloud allowed? | Engine choice, deployment |
| 2 | Is PostgreSQL an approved operational database? | Phase 1 |
| 3 | Who operates the runtime, the gateways and the registry, on what on-call model? | Phase 1 |
| 4 | Who owns retention and legal hold for mail, journals, gateway logs and evidence, and for how long? | First workflow |
| 5 | Which WORM storage product is used on-prem? | First workflow |
| 6 | Does the IdP support token exchange with an `act` claim; can systems of record log an actor? | First write action |
| 7 | Maximum case duration; is continue-as-new at a decision point acceptable to Audit? | Phase 2 |
| 8 | Which risk tier sits below the change board's pre-approval line? | Promotion design |
| 9 | Must an existing case system remain the record for operations cases? | Cases |
| 11 | Does the bank run n8n, Camel or an API gateway it wants reused as connector sources? | Tool modules |
| 12 | Which AWP specification is intended; is portability in a policy or contract? | Definition format |
| 13 | Which model providers and private endpoints are approved; does any forbid prompt retention? | Model aliases |
| 14 | Is the n8n Sustainable Use License acceptable for internal use? | Tool modules |
| 15 | May the AI gateway send configuration and usage metadata (no prompts) to a vendor? | Phase 1 |
| 16 | Can Exchange administration grant an application access to specific shared mailboxes on request, and how fast? | Workflow 2 onward |
| 17 | Who are the chat users; is another assistant the staff standard? | Phase 2 |
| 18 | Which risk tiers allow a user to approve their own drafted action in chat? | Chat writes |
| 19 | Does Security accept policy approval tokens for the write classes a gate policy names? | First workflow's approval rules |
| 20 | Does the network review allow Graph change notifications for mailboxes and SharePoint? | Phase 2 |
| 21 | Who names the Model Risk second-line approver group, and when? | First `high` workflow |

## From draft to main

| Column | What puts it there | What runs |
|---|---|---|
| Draft | A pull request opened as a draft | Nothing from `ci.yml`; CodeQL and the leak scan as usual |
| Ready | Marked ready for review | The jobs of what it changed (below) |
| Reviewed | The reviewer adds the label `reviewed`; `hold` keeps it out, a push that changes the pull request removes the label; the queue's `ready` is what enforces it, reading the label's timeline: given by someone with write access after the head was pushed, never taken off, no `hold`. A push after the label still passes when it only merged `develop` in and the head's files are exactly what `git merge-tree --write-tree` makes of the reviewed commit and the `develop` commit it merged (`pr_flow.py carried_over`, git 2.38 or newer: it runs the newest git found in the absolute folders of PATH and in `/usr/bin`, `/opt/homebrew/bin` and `/usr/local/bin`, never in a relative folder, which in the gate is the pull request's own checkout, so a Mac whose PATH leads to an old one judges as the queue does, and with none that new the label never carries); anything else needs a new review: a commit, a conflict fix, a changed line moved to another place in its file, or an edit in the merge itself. The label and the verdict are bound to the diff, not the sha, so they also stand when the pull request's own diff in its reviewed paths is unchanged (a rebase, an amend, or the bot's regenerate commit, which touches only the generated OpenAPI documents and SDK layer; `pr_flow.py same_reviewed_diff`, which compares git's own trees, never patch text, and still sees a changed line, a line moved to another function or a conflict fix: a file develop left alone must be the same in both commits, and a file develop also changed is compared with the carry-over's merge, so only that case needs git 2.38). The queue also reads the review verdict, the first line of a comment or a formal GitHub review (an approval from someone with write access is a standard pass at its commit, a request for changes is `changes`; a dismissed review says nothing), and a line `Code review at <sha>, level <level>, since <older sha>: pass` clears only the commits added after a reviewed one (refused when they touch a strong path; it stands at the level of the full review it builds on), `Code review at <sha>, level <standard|strong>: pass` (or `: changes`), in any case and with anything after the result (a full stop, `, looks fine`); a line written before the levels, `Code review at <sha>: pass`, counts as standard; later lines of a comment are not read; it comes from someone with write access: it refuses when the newest verdict on the head says changes, when the newest pass is weaker than the changed paths need (`config/review-levels.txt` lists the paths that need strong: access, sign-in, secrets, migrations, money, deleting data (only the retention, purge and erasure modules) and the checks and the way to production; tests, documents and sample data stay standard; a test fails when a tracked file named for one of these topics comes out standard, and another when a file `.github/CODEOWNERS` gives to the gate owners does; a strong pass also clears a standard path), and when there is no verdict or its first line is malformed, such as an unknown level (`pr_flow.py verdict_problems`; `make queue` runs the same check). The list is read from `develop`'s tip, so a pull request cannot loosen the list it is judged by | Nothing arms it by itself. The release manager puts a pull request into the merge queue with `make queue PR=<n> SHA=<head>` (the enqueue refuses if the head moved from `SHA`; the target puts the label `reviewed` on after it, and `hold` still stops it). It does so only once `ci-ok` is green on that head, a separate reviewer has commented `Code review at <first 9 of the head>, level <standard|strong>: pass` (a qa mark is not read). A push that moves the head, a red `ci-ok` or a `Code review at <sha>, level <level>: changes` comment stops it, and the label is removed and put back fresh before each enqueue. A stacked pull request waits until its base merged and it was retargeted to `develop` |
| Queue | A pull request put in with `make queue` | The merge queue: every job of the plan except the use-case shards and the SQL Server copies, which only a push to develop runs (decided 2026-12-21: they were the queue's heaviest jobs). A head's first red run puts it back in the queue once, on a fresh batch, only when every failed job shows a fault of the runner or the network (`INFRA_SIGNS` in `pr_flow.py`: a shutdown signal, a lost connection, a full disk, HTTP 429 or 5xx, a host that cannot be resolved; never a line of a test's own output, which sees the same words when the service under test fails, and never a job's timeout, which is a hang the code carries); a red the code carries is handed to a person at once, since a retry lands on the same red. A job that failed in this queue run and in the queue run before it opens one issue labelled `queue-paused`, and while one is open nothing is put back (`python3 scripts/pr_flow.py queue-paused` says so; closing the issue lifts it, and only queue runs that started after it was closed are compared from then on). When `gh` cannot open that issue or read the queue run before, the pull request still gets the hand-off comment and the label `queue-failed`, and nothing is put back. A failed job is named from its log, or from its failure annotation when `gh` cannot read the log. A head goes back only while its review still holds: the put-back asks the gate `make queue` applies (`pr_flow.py review_reasons_of`, with develop fetched by the workflow), and a head whose label or verdict no longer holds gets the hand-off comment with the reason, so auto-merge never enqueues a head `ready` would refuse. The put-back uses a token the workflow makes for that run from a GitHub App: an enqueue made with the workflow's own token starts no run, so the pull request would wait out the queue's timeout. With no token, the pull request gets a comment naming each failed job and `make requeue PR=<n>`, and the label `queue-failed`. The run stays green when the secrets are not set, and fails when they are set but the mint step made no token (a wrong key or id, or the App no longer installed) or when GitHub refuses the token at the merge call. A second red run of the same head drops it the same way. Settings: the repository secrets `QUEUE_APP_ID` and `QUEUE_APP_KEY` (the App's id and private key), default unset (the hand-off comment), set by a repository admin, shown by the comment's wording; the App is installed on this repository with pull requests and contents at write. Only the mint step reads the secrets, only the step that runs `pr_flow.py queue-failure` receives the token, and only the merge call carries it. `.github/workflows/queue-retry.yml` runs from `main`, so none of this applies before the release that carries it reaches `main` |
| `develop` | The queue's merge | Staging deploys it (skipped with a notice while an `rc/*` or hotfix branch exists) |
| Candidate | `make release-rc` tags a develop commit `vX.Y.Z-rc.N` and moves `rc/X.Y.Z` to it | The tag's staging deploy; every job and `release-security.yml` on the push of `rc/X.Y.Z` |
| `main` | The owner merges the pull request from `rc/X.Y.Z` | `release-finish.yml` tags `vX.Y.Z`, publishes and deletes `rc/X.Y.Z`; no merge-back ([Releasing](../deploy/release.md)) |

## What a pull request runs

A draft pull request runs no job: the plan is skipped, so every job that needs it is skipped, and so is `ci-ok` (`if: always() && github.event.pull_request.draft != true`). A skipped required check counts as passed, so none stays pending, and its conclusion is `skipped`, not `success`, so the box gate and `make queue`, which read `success`, still wait for a real run. Failing the draft instead made 21 of the 60 newest failed pull request runs red for nothing. Marking it ready (the `ready_for_review` trigger) starts the run, and later pushes run as usual. CodeQL and the leak scan are separate workflows and run on drafts.

A pull request has no limit on CI runs. A newer push cancels the run of the older one (the workflow's concurrency group), so only the newest head spends runner time.

A pull request runs fast feedback for the areas it changed: the plan, `checks` (the script tests too, when `scripts/`, a workflow, `deploy/fly` or `deploy/images` changed: they copy files out of those two folders, and a change of `deploy/fly/staging/apps.py` alone once merged with them skipped and broke develop), the tests of the services and packages whose own files changed (the merge queue's run adds every service and package that depends on a changed package, where the combination is gated), the console and docs jobs when touched, `golden-ddl` when a service's `store/` or `migrations/`, `packages/ops_store`, `deploy/database`, the engine's store, the checkpointer's tables or `deploy/images/chains` changed (the `store` key in `scripts/ci-plan.sh`; the engine and checkpointer are the packages `HOSTED` in `deploy/database/models.py` compiles into the agents chain), and the maintainer review. `golden-ddl` runs `deploy/database/tests/test_mssql_ddl.py` (the SQL Server DDL the models compile to equals `deploy/database/golden/mssql`; no server, about a minute) whenever the plan's `store` key is true, with no `heavy` or `full` term, so the pull request that changes a model without `make db-ddl-golden` is the one that goes red; the queue and a develop push run it on the same key, and `repo pool-deploy` runs it again on a full plan. A pull request that also edits a make file or `uv.lock` plans the full suite without `heavy`, which ran neither `checks` nor `repo`: a new `import httpx` in a service met `http-clients-in-their-owners`, and the model gateway's route met a real Caddy, first in the merge queue. The `checks` job's `if:` holds for that plan too (`checklist` is true and `full` or `heavy` is not; `checklist` is true for any change, documents only included, because entries such as known-traps and md-images read Markdown), so any plan runs the whole check list (`make checks`, whose entries include `lint-imports` and `gateway-route`; the job installs the Caddy the staging image ships) in one job: `checks` on a narrow plan or a full plan that is not heavy, the `repo` job's `checks` part on a heavy one. The exception is a push to `rc/*` or `hotfix/*`: its release term runs `checks` and the `repo` job's `checks` part both. `store-mssql` is one matrix entry per unit of `scripts/mssql-store-tests.json` (the shared packages and each service), side by side, each with its own SQL Server; in turn they took 30 minutes. The slow jobs (`repo`, `store-mssql` and `release-proof`) have `needs.plan.outputs.heavy == 'true'` in their `if:`; `scripts/ci-plan.sh` prints `heavy=false` for a `pull_request` event unless the pull request is titled `[ci full]` or labelled `ci:full` (a label starts no run, because a run restarted by a label cancels the one in progress and leaves its checks failed: push, or run `make gha-verify BRANCH=<branch>`). The merge queue (`merge_group`), pushes to develop and pushes to `rc/*` or `hotfix/*` run them, so every change passes them before it reaches develop, except `store-mssql`, which the queue never plans (below). A push to develop is always a full plan (`scripts/ci-plan.sh`: every service and package suite, the repo job's check list and script tests, the console, docs, SQL Server and use-case jobs), whatever paths changed and whether or not the merge queue's run tested the commit, because the queue and a pull request plan by path and a service change that broke a script test reached develop that way; the staging deploy waits for that run's `ci-ok`. `ci-ok` counts a skipped job as passed. It runs `scripts/ci_ok.py` from the base's `scripts/` (the pull request's base, or the queue's in a group), unpacked into a separate folder so no module it imports comes from the pull request. `ci.yml` itself still comes from the pull request, so a change to it is protected by review of `.github/`, not by this copy. `scripts/tests/test_ci_plan.py` fails when `store-mssql` or `repo` is planned on a pull request, so a SQL Server failure first shows on the develop push. A pull request and a merge queue group plan neither the four `usecases` runners nor the SQL Server copies (`usecases=false` and `mssql=false` in the plan, whatever changed; decided 2026-12-21: they were the queue's heaviest jobs). A push to develop, whose plan is full, runs both; a pull request titled `[ci full]` or labelled `ci:full` asks for both by hand; the nightly runs every use case. A red from either first shows on the develop push, and the staging deploy waits for that run's `ci-ok`, which counts both skipped as passed.

The fewest jobs that keep each failure named: the `package` job runs every planned package's suite one after the other (a `PASS` or `FAIL` line each), the services whose verify takes under 3 minutes (documents, files, models, runner) share one `service` job the same way, and agents-service and tools-service split their tests into 4 and 3 shards (`SHARDS` in `scripts/ci-plan.sh`, each under about 12 minutes). A job costs 45 to 60 seconds of checkout, setup and database container before its first test.

The result cache (`scripts/ci_cache.py`, called by `scripts/ci-plan.sh`) covers the `service` jobs only. A job's key is its service and part (the checks and each test shard of one service are separate jobs) plus the hash of its input set: every file of the service and of each workspace member it depends on (`scripts/dependants.py --hash`), `uv.lock`, `pyproject.toml`, the files that say how a job runs (`.github/workflows/ci.yml`, the setup action, the make files, `scripts/`, `.importlinter`) and the value of each setting the service declares in `config/ci-cache-settings.json`. A service that reads a setting it did not declare runs with no key and the plan prints a warning, and `make checks` (`ci-cache-settings`) fails on it. A green `service` job of a push to develop or of the merge queue stores its result with `actions/cache/save`; `ci_cache.py record` refuses a failure, a laptop and a pull request. A run finds a result by asking the Actions cache list for the key, which shows the entries of every ref (a restore would see only its own ref's and `main`'s, and a queue ref's entries are neither develop's nor `main`'s). A pull request drops a job whose key exists on develop. Develop's run after a merge and the merge queue drop a job whose key exists on develop or was stored by the queue, so develop skips what the queue just passed on the same tree. A push to a release branch and a pull request titled `[ci full]` or labelled `ci:full` read nothing and run every job planned. A job that develop skipped is not stored again under develop, so a pull request, which reads develop's entries only, does not see it. Because a pull request plans a service only when that service's own files changed, and those files are in the hash, an ordinary pull request does not hit: the hits left are a revert and a plan that is full for a path outside every service. The saving is develop's run after a merge. Reuse across pushes of one pull request and for a release candidate's re-cut needs results written by pull request runs or read by `rc/*` pushes, which the cache does not do yet (the package, console, docs, `checks` and `repo` jobs are not cached either). A job that develop skips leaves no log of its passing tests at the merge commit; the queue's run of the same tree holds it.

The `repo` job is one matrix entry per `repo_jobs` item of the plan: each suite of the full plan outside the services (`pool-pyright`, `pool-store`, `pool-engine`, `pool-packages`, `pool-deploy`), `checks` (ruff on `packages/`, the check list, the maintainer-review history), `scripts` (the script tests on `pytest -n auto --dist loadfile`) and `sdk` (`sdk-verify`, `changelog-verify`), all in parallel.
