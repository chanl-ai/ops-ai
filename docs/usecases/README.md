# Use cases

Status: current.

A use case is one user-visible behaviour checked end to end through a public surface: the HTTP API, the SDK, the
CLI or the console. This folder is the central testing surface for those layers. Each service keeps its own unit and
integration tests (pytest in the Python services); use cases only drive what a client can drive.

## Run them

Use cases converted to Gherkin stories (the sanity set so far) run with
`make uc UC=<id|@tag> TARGET=<local|branch|staging|url> LAYER=<api|sdk|ui|all>` on a stack that is already up; see
[Use cases as Gherkin stories](../packages/usecase-bdd/overview.md). Every other use case runs as below.

| Task | Command |
|---|---|
| Prerequisite: PostgreSQL :5477 and OPA :8181 | `make db-up` |
| One use case, every layer it lists | `make usecase-test UC=uc-001` |
| One layer | `make usecase-test UC=uc-002 LAYER=ui` |
| A use case against staging | `make usecase-test UC=uc-958 LAYER=api ENV=staging` (also `sdk`, `cli` and `ui`; the same guard applies to all four): the target loads your staging app from `~/.config/ops-ai/staging.env`, sets `OPS_ENV=staging`, `OPS_USECASE_BASE_URL` and `OPS_USECASE_STAGING_HOST`, and the script calls `https://<app>/api/<service>` and starts nothing, runs no migration or seed and makes no database. The harness (`lib/usecase_harness.py`) is the one place that picks the URL and the credentials: locally `dev_user(name, team=)` gives the dev headers; on staging `as_role(api, role)` signs in as that role's account in `~/.config/ops-ai/staging-roles.env` (`make env-pull SECRETS_PROJECT=<project>` fetches the file; optional) and sends its session token only; a role with no account fails, and dev headers are refused. The host must be exactly `OPS_USECASE_STAGING_HOST`, and only a use case whose `Deployed` cell names the layer runs, with the same refusal on every layer (`safe` is every layer in the row, `safe: api` or `safe: api, ui` only those). Page tabs (sdk Python, sdk TypeScript, cli) take the staging address and the role's session from the same source as `client()` (`lib/page_staging.py`), name what they create in the page's `Names it makes` row so each name gets the run's prefix, and are swept by that prefix when the tab ends. A ui script signs in as the role account on the console's own sign-in page through `uiTarget(role, ...)` and ends with `T.cleanUp()` (`lib/ui_staging.py`). A workflow that has run cannot be deleted (409 `definition_has_runs`), so the sweep archives it, and the cleanup check counts what the roles team still lists under the prefix, which must be zero. A run prints `MODEL-CALLS <n> (staging)`; for a page or a ui script `n` is the runs of workflows the run made that contain an AI step. Only a use case that touches only its role's team, takes its URL and credentials from the harness and removes what it made may carry `safe` (`make usecase-lint DEPLOYED=1` lists the api scripts that could) Run the use cases that turn a team policy on (uc-988, uc-989, uc-1405) one at a time and with no other run beside them: a policy change ends every session signed in before it, so another run's calls are refused (401 `permissions_changed`), and a second run that reads the policy while the first has it on puts it back on. A run that is stopped puts back and sweeps what it can; one killed outright leaves its rows under the prefix it printed at its start, and leaves the policy it turned on (AI steps for the team) on. The next run then takes on as the team's own value and keeps it, so put it back first: Settings, Policies, AI steps in workflows, off for that team. |
| All of them | `make usecase-test` |
| Registry, one entry, coverage | `make usecase-list`, `make usecase-show UC=uc-002`, `make usecase-coverage SERVICE=agents-service` |
| Register a new one | `make usecase-add AREA=<area> TITLE="<short title>" [LAYERS=api,sdk,cli]` (`usecase-new` is the older form) |
| Every use case with its last run | `make usecase-list [AREA=<area>]`; the generated copy is `docs/usecases/index.md` (`make usecase-index`) |
| What changed since the last green run | `make usecase-update UC=<id>` |
| One use case, each step in plain words | `make usecase-run UC=<id> [LAYER=<layer>]`; full output in `.logs/usecases/<id>/<layer>.log` |

Every use case writes all its output (screenshots, logs, scratch files) under one root: `.logs/usecases/<id>/`, or
`$OPS_EVIDENCE_DIR/<id>/` when that is set. `evidenceDir()` in the Node harness and `evidence_dir()` in the Python one
return it, and `scripts/check_usecase_outputs.py` fails a script that writes elsewhere.

Run make under your secrets manager as for the rest of the stack. The scripts do not need model keys and the runner
removes them.

## Working in this folder

This folder holds docs and their scripts together, so its agent guidance lives here rather than in a `CLAUDE.md`
(`scripts/check-docs.mjs` refuses upper-case file names under `docs/`). Rules shared with every folder are in the root
`CLAUDE.md`, "Working in one folder".

| Task | How |
|---|---|
| Add a use case | `make usecase-new SERVICE=<service> TITLE="<title>"` takes the next id, adds the registry row, writes the doc from the template and an api script that fails until it is written; then write one script per layer the row lists, then set its row to current |
| An api or sdk script | Python, `<service>/scripts/test-uc-NNN-api.py`, on the checks and scripted services in `lib/usecase_harness.py` |
| A ui script | Node, `<service>/scripts/test-uc-NNN-ui.mjs`, with `withUiStack`, `chromium` and `check` from `@ops-ai/usecase-runner/harness`; headless Chromium against a production build of the console (example: `console/scripts/test-uc-047-ui.mjs`) |
| Run it | `make usecase-test UC=<id> LAYER=<layer>`; stories from the latest runs: `make usecase-report UC=<id>` |
| Lint the use cases | `make usecase-lint` (also in `make checks`) checks every page's layout, the doc-grade tabs (at most 40 lines a block, real names, no harness, a why-comment per step, a named proving step) that each use case has a check that can fail and that each test id a script writes out is one the source can draw; `LEDGER=<ledger.json> make usecase-lint` adds the red-run evidence. Findings it tolerates are in `scripts/usecase-lint-baseline.txt`, which only shrinks. CI and the nightly leave out a row marked draft (`make usecase-test` still runs it), so one with a script, or a page with code tabs for a layer it lists, is set current; those still waiting are its `draft` rows, and adding one needs a maintainer's review. CI and the nightly also leave out a row marked deployed-only, so nothing runs it until a person does. The mark names the issue that keeps an owner for it, as in `deployed-only #770`. Such a row walks a console that is already running, named by `STG_ORIGIN`, which CI does not set. Lint allows the word only where each script of the row is a Node script that refuses to start without it (`requireStagingOrigin`) before it does anything. `make usecase-lint DEPLOYED=1` lists which api scripts could carry `safe` in the Deployed column |
| Lint | ruff skips `docs/usecases` (`pyproject.toml`, `extend-exclude`); run `uv run ruff check docs/usecases/<service>/scripts/<file>.py` on a script you change |
| Try a behaviour on the live stack first | The make targets (`api`, `chat`, `kb-*`, `apps-*`, `tools-*`, `runs-*`, `tasks-*`, `memories-*`) call the routes the console uses, as a seeded person (`AS=`), in place of an ad-hoc script or SQL; `make test-data-clean` removes what they made (`make/CLAUDE.md`) |
| A scripted chat on the live stack | `make chat-script FILE=docs/usecases/chat/<x>.yaml AS=james` prints PASS or FAIL per turn. These files are not run by `make usecase-test`, and each turn reaches whatever model the stack's aliases point at. They are `.yaml`, since `check-docs.mjs` accepts only `.md`, `.html`, `.pdf`, `.png`, `.svg`, `.gif` and `.yaml` names here |

## Rules

| Rule | Detail |
|---|---|
| Scripted model only | A script starts its own agents service on the scripted model (`services/agents-service/scripts/scripted_server.py`) on ports and a database the run owns: free ports picked at start and a database `ops_usecase_r<pid>_<hex>` dropped when the run ends, so two sessions' runs never meet (`OPS_USECASE_*` set explicitly wins). The runner removes `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` from the script's environment unless `APPROVED_REAL_CALLS=<n>` is set, with n the number of real calls approved |
| A pass needs evidence | A script prints one `PASS <name>` or `FAIL <name>: <detail>` line per check. The runner passes a use case only when the script exits 0, printed no FAIL line and printed at least one PASS line. A check the harness makes for itself (the console's tsconfig is as the run found it, what the run made is deleted, a screenshot or clip is the size the harness expects) prints `HOUSE <name>` and does not count toward that PASS line; a failing one still prints FAIL. A page step that calls `skip()`, and a script that prints its own `SKIP <step>: <reason>`, did not run that step: the run fails unless the use case's doc has a `Skippable layers` row (a two-column table, as a page has) naming the layer. Mark a layer only when the skip is the environment's, not the step's: uc-986 api on staging, which has no second team, and uc-agents-5 ui without a real model. `absentAfter(proof, absent, name)` and `waitOrFail(name, wait)` from the harness are the way a ui script checks that something is not on a page, or waits for it: an absence check fails when the proof element never draws, and a wait that times out is a FAIL line |
| Every use case names its non-vacuous check | The check that fails when the behaviour breaks, often a refusal paired with the success it guards. Each doc says which check that is |
| The status column is not evidence | It records the last state someone saw; only `make usecase-test` decides |
| A ui stack runs the real stack's sign-in | `withUiStack` starts platform-service unless the script passes `platform: false`, so the console signs in and lists teams through it as on the shared stack (`resolveStack` in `packages/usecase-runner/src/harness.ts`). A script that leaves `platform` unset gets the dev builder (James) signed in for it: each browser context starts with his session, and each call to the run's services that carries no `Authorization` or `X-Api-Key` is sent as him. `signedInAs: '<dev role>'` names another seeded person, for a page whose rows another team owns. A script that sets `platform: true` signs in on `/login` itself. A page that reads tool modules also needs `tools` |
| The console is a production build | A ui run serves the console with `next start` on a build made once per source hash and console switches, whichever services the stack starts (`packages/usecase-runner/src/console-build.ts`, cached in `apps/console/node_modules/.cache/console-build-<hash>`, the three newest under a day old are kept). A run copies the build and swaps its placeholder service URLs for its own ports (an empty one for a service it does not start, which the console reads as not set), so a cold build costs one run and later runs start in seconds. `OPS_USECASE_CONSOLE=dev` runs `next dev` instead. Dev-only pages (`/dev`, `/preview`) answer because the run sets `OPS_ALLOW_PREVIEW_PAGES=1` |
| A reload shows the saved cache first | The console opens a page on its saved query cache (`apps/console/src/lib/query-cache.ts`) and refreshes it behind, and a list keeps its rows while a search is asked. Records a script makes by API are missing from that first draw, so a script waits for the count it expects (or the request's answer), never for the first row |
| An Example folder runs on the run's own sample team | A script that runs a folder under `examples/` wraps its steps in `recipe_stack()` (`lib/recipe_stack.py`): it starts the sample-team stack on the run's ports and database (`lib/sample_team_stack.mjs`, the stack `withUiStack({ sampleTeam: true })` gives a ui script) and sets what the folder signs in with, `OPS_<SERVICE>_PORT` and `OPS_DEMO_PASSWORD`, with `OPS_ADMIN_ENV` naming no file, so a step that needs a workspace admin stops instead of reading the developer's own. `example_tests(folder)` runs the folder's own tests and counts a skipped test as failed, since a folder skips its tests when it cannot sign in |
| Layers | `sdk` scripts call the SDK in `sdk/python` or `sdk/typescript`; `cli` scripts run a command a person runs, today the sample team installer (`scripts/sample_team.py`) and later `ops` from `packages/ops_plugins`. A layer whose provider is missing reports "not available yet; run LAYER=api" and exits 3 when nothing else ran |
| Stories | Each doc opens with a `## Stories` table (`# \| Story \| Layer \| Steps \| Proved by`), four or five plain stories; checks are named by their step number, so a run reports each story as works or broken with the step that failed. `make usecase-report UC=<id>` prints the stories from the latest runs |

## Shared steps

Setup that several scripts repeat is a named step. Every step calls the public SDK (TypeScript in
`packages/usecase-runner/src/steps.ts`, imported as `@ops-ai/usecase-runner/steps`; Python in `docs/usecases/lib/steps.py`),
so a script that uses one also proves the SDK can do it. A step the SDK cannot do is a product gap: file a card and show
the step as open in the use case, rather than adding a raw HTTP call or a helper that hides it. A request a script still
makes by hand goes through `required(res, what)` (`@ops-ai/usecase-runner/harness`), which throws on a refused request so
a failed create stops the script as setup and not as a later FAIL on an empty id.

| Step (TypeScript / Python) | What it does | SDK call |
|---|---|---|
| `signInAs` / `sign_in_as` | Signs a seeded person in; the client acts in `team_ops`, another team, or none (the workspace admin) | `OpsAI.signIn`, `raw.platform.auth_sign_in` |
| `makeTeam` / `make_team` | The workspace admin creates a team with a first admin, who invites each member; each accepts with a name and a password. Returns a client per member | `raw.platform.teams_create`, `members_invite`, `invites_accept` |
| `addKnowledgeBase` / `add_knowledge_base` | A knowledge base with a push source and its items, indexed on return (Python: written, not yet run) | `raw.kb.knowledge_bases_create`, `sources_create`, `sources_put_item` |
| `publishAgent` / `publish_agent` | Creates an agent on the stack's first chat alias and sends it for publish; live on return when the stack auto-approves | `agents.create`, `agents.publish`, `raw.agents.agents_list_model_aliases` |
| `runWorkflow` / `run_workflow` | Starts a run and waits until it ends or stops at a human task (`taskId`) (written, not yet run) | `runs.start`, `runs.wait` |
| `madeThings` / `Made` | Records what a run made; `cleanUp` / `clean_up` removes it in reverse order and reports every leftover. A team is archived, since the platform deletes one 30 days later | the matching `*_delete_*` and `teams_archive` calls |
| `clientFor` | An SDK client pointed at the run's services, acting as the person whose access token it is given | `new OpsAI({ services, accessToken })` |

## Layout

| Path | Holds |
|---|---|
| `docs/usecases/README.md` | This registry; the runner reads the table below |
| `docs/usecases/<service>/<topic>.md` | The use case, named for its topic, with its id in the header: preconditions, steps and expected results, acceptance layers, non-vacuous check |
| `docs/usecases/<service>/scripts/test-uc-NNN-<layer>.py` or `.mjs` | One script per layer; Python for api, Node with Playwright for ui |
| `docs/usecases/lib/steps.py` | The Python shared steps (table above) |
| `docs/usecases/lib/usecase_harness.py` | Checks, the four thread calls, and the scripted services, shared by the Python scripts |
| `packages/usecase-runner/` | Registry parser, layer resolver, PASS/FAIL reporter, exit codes, and the ui harness; `scripts/usecase.mjs` calls it |

Exit codes: 0 every run use case passed, 1 a use case failed or a required script is missing, 2 usage error or a
malformed registry, 3 nothing ran because the requested layer is not available yet.

## Registry

| Id | Service | Title | Layers | Status | Deployed |
|---|---|---|---|---|---|
| uc-001 | agents-service | Chat turn with citation | api | passing |
| uc-002 | agents-service | Write tool pauses and an approval resumes it | api, ui | passing |
| uc-003 | agents-service | Simple workflow through the four thread calls | api | passing |
| uc-004 | agents-service | Complex workflow with fan-out, grade loop, review pause and send | api | passing |
| uc-005 | agents-service | A pause survives a restart | api | passing |
| uc-006 | agents-service | SLA timer breach escalates | api | passing |
| uc-007 | tools-service | A tool write without a token is refused | api | passing |
| uc-008 | agents-service | A paused workflow is decided from the console | api | passing |
| uc-009 | agents-service | Self-approval is refused | api | passing |
| uc-010 | tools-service | A builder manages a tool module | api, ui | passing |
| uc-011 | tools-service | A tool call runs through the registry and is logged with its caller | api | passing |
| uc-012 | tools-service | A builder imports tools from OpenAPI and MCP and calls them on allowed hosts only | api, ui | passing |
| uc-013 | tools-service | Connect an app with an API key | api, ui | passing |
| uc-015 | tools-service | Tool module details page | ui | passing |
| uc-018 | agents-service | Chat with an agent | api, sdk, cli, ui | passing |
| uc-019 | agents-service | Create a workflow from draft JSON, validate, test, publish and start it | api | passing |
| uc-020 | agents-service | Chat starts a workflow | api | passing |
| uc-021 | platform-service | Sign in, session, refresh, sign out | api, ui | passing |
| uc-023 | platform-service | Invite people and change their roles | api, ui | passing |
| uc-025 | platform-service | Audit | api, sdk, cli, ui | passing |
| uc-026 | platform-service | Anonymous and dev boundary | api | passing |
| uc-027 | agents-service | An approval outlives its token | api | passing |
| uc-028 | agents-service | An agent runs on the model its publisher chose | api | passing |
| uc-038 | tools-service | A failed tool call says which side failed, and a test call reaches the real system (live, OPS_LIVE_EGRESS=1) | api | passing |
| uc-040 | tools-service | Security decides a tool module review | api, ui | passing |
| uc-041 | tools-service | Workflow approvals use agents-service workflows | api | passing |
| uc-042 | tools-service | A module's call counts and activity come from real calls | api | passing |
| uc-047 | console | Sub-pages show as rows in the sidebar, in the area they belong to | ui | retired |
| uc-048 | agents-service | An agent is granted and calls a published tools-service operation | api | passing |
| uc-049 | agents-service | A write runs only after as many people as its policy names approve it | api, ui | passing |
| uc-052 | console | Access is Read or Write in the console | ui | passing |
| uc-053 | console | The requester cannot approve a workflow's access; another person can | ui | passing |
| uc-054 | console | Import presets access per operation and asks for no connection | ui | passing |
| uc-055 | console | A bank API goes from import to a governed agent call | ui | superseded |
| uc-056 | console | A grant no longer offered shows as stale and can be removed | ui | passing |
| uc-057 | console | A write held in a chat is listed in Reviews and approved there | ui | passing |
| uc-058 | console | Another person's chat stays private: a teammate gets 404 | api, ui | passing |
| uc-059 | console | A builder sets a write's approval policy on the module page | ui | passing |
| uc-060 | models-service | An alias reaches the fake OpenAI or the real one by its connection's base URL | api | passing |
| uc-073 | console | Chat widgets draw by shape on the dev widget page | ui | superseded |
| uc-074 | console | The chat thread draws a cited answer and a tool call with AI Elements | ui | passing |
| uc-080 | kb-service | A banker asks an agent and gets an answer cited by page and section from uploaded PDFs | api | passing |
| uc-061 | console | Tool results draw as widgets by shape through chat | ui | passing |
| uc-072 | console | A banker decides a drafted write inside the chat | ui | passing |
| uc-075 | console | A department's PDFs become a cited answer through the console on kb-service | ui | passing |
| uc-078 | console | The advisor's helper answers about a customer and compares products | api, ui | passing |
| uc-079 | console | The branch policy agent answers from the manual or says it does not know | api, ui | passing |
| uc-084 | agents-service | An agent finds a workflow with search_tools and runs it; its agent step answers by schema | api, ui | passing |
| uc-081 | agents-service | Basic workflow nodes run through the queue, and a worker killed after the tool step leaves the tool called once | api, ui | passing |
| uc-085 | agents-service | An agent refuses a blocked topic before answering, through a guardrail it pins by version | api, ui | failing |
| uc-086 | console | An agent with three tools | sdk, cli, ui | ui passing |
| uc-087 | console | A banker finds, starts and continues chats: suggested prompt, regenerate, stop, retry, server search and paging | ui | passing |
| uc-088 | agents-service | A builder sets the limits callers override within and publishes them with the agent | ui | passing |
| uc-089 | console | An agent shows a table and a figure in chat with no tool behind them | ui | passing |
| uc-090 | console | A builder edits an operation's input, access and approval policy and sees its secrets | ui | passing |
| uc-091 | console | A banker narrows the agent for a thread within its limits and attaches a file it cites by page | ui | passing |
| uc-092 | agents-service | A builder designs a workflow in forms, publishes it through review, pauses, resumes and cancels a run | ui, sdk | passing |
| uc-095 | console | An agent fills a pinned widget and lays out its own in chat | ui | passing |
| uc-093 | files-service | A member stores a file once and it is downloaded, held and deleted under its rules | api | passing |
| uc-094 | files-service | Another team's file is missing on every files-service route | api | passing |
| uc-096 | console | Make, fill, ask and retire a knowledge base | sdk, cli, ui | passing |
| uc-097 | console | A builder saves create dialogs and account settings with Enter, and Cancel never saves | ui | passing |
| uc-098 | console | A builder pages and searches a growing list on the server | ui | superseded |
| uc-099 | console | A viewer sees the team's records read-only | api | passing |
| uc-100 | console | The console matches the page plan: Overview, no Templates, All chats under Chat, reviewer | ui | superseded |
| uc-103 | console | A builder edits a widget with forms; JSON stays the advanced view | ui | passing |
| uc-104 | console | A guardrail has its own page and an agent pins one of its versions | ui | passing |
| uc-105 | console | A Security admin sets where each purpose stores its files and with which credential | ui | passing |
| uc-108 | console | A chat shows when its budget is spent and the person continues; an admin raises it | ui, sdk | passing |
| uc-109 | console | An agent embedded on an intranet page answers from another origin; an unlisted origin is refused | ui | passing |
| uc-116 | console | A builder issues and revokes the mint key a bank's server starts widget sessions with; a viewer sees no key controls | ui | passing |
| uc-119 | console | A bank page shows the full chat through the loader and the embed app; approvals wait for Human Tasks; forged messages and other pages are refused | ui | passing |
| uc-117 | agents-service | A bank's server mints a widget session with the deployment's key; the chat's approval is decided through Reviews | api | passing |
| uc-110 | console | A Security admin adds a secret and a host with Enter, and Cancel sends nothing | ui | superseded |
| uc-101 | console | A builder builds and debugs a tool operation on its full-width workbench: draft mock and transform, a typed secret, the request sent | ui | passing |
| uc-106 | console | Lists tab once per row, mock-backed pages say Preview, and versioned settings save from the button | ui | superseded |
| uc-107 | console | A Security admin manages every secret in one place: usage, rotation reaching every operation, refused delete, team scope | ui | passing |
| uc-111 | platform-service | A person stays signed in across make up: the database migrates in place, never wiped on a chain mismatch | ui | passing |
| uc-112 | console | A builder works the Files page on files-service: views, search, references, download, guarded delete, an admin's hold | ui | passing |
| uc-113 | console | A builder picks a knowledge base past the first hundred and a tool, searched on the server | ui | passing |
| uc-118 | platform-service | An admin reads the roles and their grids, what each person may do in shared teams, and a role change reaching the next token | api | passing |
| uc-115 | console | A run shows its workflow graph read-only with what passed, failed and was skipped | ui | passing | safe |
| uc-114 | agents-service | An admin decides which publishes need a review: never publishes at once, always opens a review, a builder cannot change it | ui | passing |
| uc-121 | console | A builder designs a workflow on a canvas that fills the page at a readable zoom | ui | passing |
| uc-122 | console | A builder edits steps in a side sheet and adds them from a tabbed panel | ui | passing |
| uc-123 | console | Run and review controls show only to roles that can use them | ui | superseded |
| uc-125 | console | A page on sample data says so and cannot be saved, while a live setting persists | ui | superseded |
| uc-127 | console | The live console's fields are lighter than the page, widget columns resize, tab labels fit, record lists select and show ids | ui | superseded |
| uc-152 | console | The live settings follow the approved tree: a settings sidebar with Find, and moved pages that old routes redirect to | ui | passing |
| uc-170 | console | Govern > Policies lists the workspace's policies from platform-service, a Security admin saves one, a builder may change the ones his role covers | ui | passing |
| uc-124 | agents-service | A workflow turns an uploaded invoice into fields a person can check | api, ui | passing |
| uc-128 | agents-service | Chat starts on the team's default agent, which asks specialists; @ hands the chat over and back | api, ui | passing |
| uc-130 | console | An agent's Channels tab shows its chat default, embeds with sites, keys and usage, and calling workflows; an embed retires for good | api, ui | passing |
| uc-132 | console | The agent shows every generic widget kind in a chat, each drawn once from its schema-checked data | ui | passing |
| uc-133 | agents-service | A test reply shows the knowledge searched and cited, the tools called and where it would pause | ui | passing |
| uc-134 | agents-service | An agent remembers each person; they list, correct, export and forget what it keeps | api | passing |
| uc-135 | agents-service | People see, correct, forget and export what an agent remembers about them, from the chat | ui | passing |
| uc-136 | console | Embedding an agent's chat works from the console: the mint-key snippet, Chat widget under New deployment, and no embed button for whoever may not change the agent | ui | passing |
| uc-137 | console | A changed publish review setting applies to the next tool module publish, with no restart | ui | passing |
| uc-138 | console | Knowledge, source and file pages follow what the caller may do with each record | ui | passing |
| uc-139 | console | The console works cases: the list with both deadlines, server filters, a case's timeline, and runs under Workflows | ui | passing |
| uc-140 | console | The demo walk on the shared stack: cited chat, a guardrail, a bank read, a held write approved, a run's agent step, a workflow as a tool, and the court order mailbox | ui | superseded |
| uc-141 | console | The one Activity page lists a run by name, filters by kind on the server, narrows to a source, and opens the run | ui | passing |
| uc-142 | console | Channels on real data: the hub, tab dots and an email landing match /v1/channels; Deployments lands on Channels; an embed's version changes in its row | ui | passing |
| uc-143 | console | Access › Tool access lists every workflow's tool access by view, counted on the server | ui | passing |
| uc-129 | kb-service | Add files from Files to a knowledge base | sdk, cli, ui | passing |
| uc-160 | platform-service | A person resets their password by a mailed link and signs in with it; the demo password stops working for them | api, ui | passing |
| uc-161 | platform-service | A first OIDC sign-in creates a chat-only member once, and the console offers SSO for that email | api, ui | passing |
| uc-162 | platform-service | A person signs in through SAML and steps up at the same provider, which must ask again | api | passing |
| uc-711 | platform-service | Leaving a group at the identity provider ends only the membership that group gave | api | passing |
| uc-712 | platform-service | Company sign-in required: passwords refused on company domains except for break-glass Security admins | api | passing |
| uc-713 | platform-service | An admin tests a company provider, turned off, and sees what it sent; nobody is signed in or made | api | passing |
| uc-163 | platform-service | A password in an SSO-only workspace, another provider's answer and a reused code are refused | api | passing |
| uc-164 | platform-service | Workspace admins create a team with its first admin, rename, archive and restore it; others cannot | api, ui | passing |
| uc-212 | platform-service | A workspace sets its security and default teams, and SSO groups put new people in mapped teams | api | passing |
| uc-213 | platform-service | A Security admin sets an OIDC provider on Settings > Govern > Security > Sign-in, and its domain routes sign-in only once its DNS TXT record is verified | api, ui | passing |
| uc-214 | platform-service | Five wrong passwords lock sign-in and step-up for fifteen minutes, reset mail is capped at three an hour, and a reset ends the lock | api, ui | passing |
| uc-215 | platform-service | A SAML provider with signed requests and required encryption signs a person in; another key, old key transport and a plain assertion are refused | api | passing |
| uc-216 | platform-service | A person invited as a viewer reads the team's work, changes none of it, invites nobody and acts in no other team | api, ui | passing |
| uc-217 | platform-service | A person invited as a builder creates and edits agents and asks to publish, but decides no review and changes no members or policies | api, ui | passing |
| uc-218 | platform-service | A person invited as a reviewer decides a builder's publish request and edits no agent | api, ui | passing |
| uc-219 | platform-service | A person invited as an admin invites, changes a role that reaches the next token and removes a member, only in their team, never the last admin | api, ui | passing |
| uc-220 | platform-service | A person invited as a Security team admin sets sign-in providers and policies, another team's admin cannot, and the right moves with the security team | api, ui | passing |
| uc-150 | agents-service | An email with a PDF in a watched mailbox starts one workflow run, with the PDF in Files; a redelivery starts none | api | passing |
| uc-151 | console | A builder sets up Email received on the canvas: team mailbox, folder and filters | ui | passing |
| uc-192 | agents-service | An email with a PDF in an IMAP mailbox (GreenMail) starts one workflow run through tools-service, the password a Secrets-page secret | api | passing |
| uc-199 | agents-service | A builder connects a team mailbox, tests it, binds a workflow, pauses and resumes it; mail starts runs only while it runs | api, ui | passing |
| uc-200 | agents-service | A send_reply naming a team mailbox leaves from its own sender (Mailpit), once per key; another team's call sends nothing | api | passing |
| uc-209 | agents-service | A Start workflow step starts one live child per list item in the parent's team, keyed so a retry starts none twice; a test run's children are test runs | api, ui | passing |
| uc-210 | agents-service | A court order notice in the court order mailbox runs on the workflow runner: one case per debtor, name-only debtors not matched, a 422 hold back to review, a redelivery opens nothing | api, ui | passing |
| uc-223 | agents-service | A PDF and a CSV mailed through GreenMail become court order cases in one child run each; refused files are skipped, a low read waits for a person, the reply leaves from the mailbox | api | passing |
| uc-224 | agents-service | A person corrects a document read in Human Tasks and sees the reply and cases | ui | passing |
| uc-225 | agents-service | A reviewer takes a workflow Human Task and sees its deadline | ui | passing |
| uc-226 | agents-service | A mailbox workflow takes every shape of email | api, ui | passing |
| uc-227 | console | A file is read on its own page: Preview, Extract with a document type, each field with its confidence, its quote hidden from a team that hides personal data, and Read as on the Files list | ui | passing |
| uc-228 | console | Starting a run from the list and the editor, and a run and a case on their own pages, with screenshots for a before-and-after comparison | ui | passing |
| uc-243 | documents-service | Builders manage document types, versions, samples and test runs in the console | ui | passing |
| uc-244 | agents-service | Extract on a file saves what was read, and deleting the file purges it | api, ui | passing |
| uc-229 | agents-service | A guarded answer streams as it is written and is replaced when its check fails | ui | failing |
| uc-230 | tools-service | A workflow step notifies an outside system's webhook with a case's data | api | passing |
| uc-231 | agents-service | A Calculate step works out a court order's amount and deadline | api, ui | passing |
| uc-232 | console | The sidebar names the workspace from platform-service, the header does not repeat it, and Tools › Workflows lists the registry directory, not the mock | ui | superseded |
| uc-245 | agents-service | A team's mailbox runs end to end: connected and tested in the console, bound through a review, a PDF read, checked and decided by a person, a case opened, the reply sent from the mailbox, a redelivery ignored | ui | passing |
| uc-246 | agents-service | A mixed court order email is read by kind in parallel: a case and a webhook per document, a person checks the doubtful read, and the sender gets a reply | ui | passing |
| uc-247 | agents-service | A builder tests an agent on a real chat thread the server marks test | api, ui | passing |
| uc-253 | agents-service | A builder tests an agent in the right panel of its page, with the chat page's components | ui | passing |
| uc-254 | agents-service | A builder copies a task type and an API caller opens typed Human Tasks | api, ui | current |
| uc-258 | agents-service | A Classify step routes a message by meaning, and is off until the team turns AI steps on | api, ui | current |
| uc-259 | agents-service | A Summarise step summarises text, and an answer outside its schema takes the error port at once | api | current |
| uc-260 | agents-service | An Extract from text step reads fields from a message | api | current |
| uc-261 | agents-service | A Draft step writes a reply and sends nothing | api | current |
| uc-262 | agents-service | One workflow classifies, summarises, extracts and drafts on the fake model | api, ui | current |
| uc-263 | agents-service | A typed task opens with task assist when the team turns it on | api, ui | current |
| uc-264 | console | Every page draws the shared header | ui | superseded |
| uc-265 | agents-service | Personal data is masked in an agent's replies, stored messages and workflow step output | api, ui | current |
| uc-266 | tools-service | A workflow's write is checked against the team's sending policy before it goes out | api, ui | current |
| uc-390 | tools-service | A tool signs in with an API key from its connection, in a header or the query, by environment | api | current |
| uc-391 | tools-service | A tool signs in with a username and password from its connection, by environment | api | current |
| uc-392 | tools-service | A tool signs in with a bearer token from its connection, by environment, and a replaced token reaches the next call | api, ui | current |
| uc-393 | tools-service | A tool signs in with an OAuth client ID and secret: one token, reused, fetched again after a 401 on a read, never resent on a write | api | current |
| uc-394 | tools-service | A person signs a connection in once with the team's account, and tools use and refresh its token | api, ui | current |
| uc-395 | tools-service | A tool presents a client certificate from its connection to a system that requires one | api | current |
| uc-396 | tools-service | A builder adds an MCP server behind OAuth by its address, signs in once, and its tools run through the same executor | api, ui | current |
| uc-397 | tools-service | A workflow's tool step reaches its error and timeout ports on mock answers in a test run, and live reaches the system | api | current |
| uc-410 | tools-service | An assistant lists and runs a team's read tools over MCP with an API key; writes and teams the key is not in are refused | api, ui | current |
| uc-267 | console | Admins see roles, a person's effective access and why an action is refused | ui | current |
| uc-233 | console | Start run is a form generated from the trigger's input schema; a file input uploads or picks files and the run gets their ids | ui | passing |
| uc-257 | console | Tables size each column by what it holds: names trimmed to one line with the whole value on hover, numbers right-aligned, a dash for an empty cell, and the name pinned on a phone | ui | superseded |
| uc-248 | agents-service | A hold on a customer's account: matched, worked out, approved in time or by a supervisor after the deadline, placed, noted on a case, and the outside system told | ui | passing |
| uc-249 | agents-service | A complaint email: each attachment recognised and its read kept, the complaint read and triaged by an agent, a case by urgency, a hold started, and an approved reply | ui | passing |
| uc-250 | documents-service | Every fixture of four document types is read end to end | api, sdk | current |
| uc-251 | agents-service | A case reads assembled: typed fields in its case type's order, what it waits on and the drafted action, its run, workflow and file; approved on the task page, the action reads approved | api, ui | passing |
| uc-252 | agents-service | A builder archives a workflow: it starts no run and leaves both lists, its run kept; restored, it serves its live version again | api, ui | passing |
| uc-400 | agents-service | A workflow forks into two checks and a Join: the step after it runs once with both by the step they came from; a skipped branch is null; a fork meeting at a plain step is warned | api, ui | passing |
| uc-401 | agents-service | A never-run workflow's steps list their output fields by port, from type, settings, answer or operation; a misspelt mapping is warned on save | api | passing |
| uc-512 | agents-service | A builder reads a workflow step in plain words, sees what it receives with the last run values, and picks a field by name that the next run reads | api, sdk, ui | new |
| uc-402 | agents-service | A parent reads three attachments in children two at a time, one fails, and goes on once with every result in item order | api, ui | passing |
| uc-403 | agents-service | A workflow waits two seconds, waits until a date or goes on when it is past or not a date, and a waiting review is reminded in Activity until decided | api, ui | passing |
| uc-331 | files-service | A file is read with Detect from the Files page | api, ui | passing |
| uc-398 | console | A crafted PDF runs no script in the viewer | ui | current |
| uc-399 | kb-service | People and services read knowledge usage, refs, search and workflow refs on one route each | api | passing |
| uc-256 | console | A case page says what it is about, what it waits on and what is next | ui | current |
| uc-404 | console | The console says when its services are out of reach, when a session has ended and when a linked task is gone | ui | current |
| uc-450 | console | The demo team shows each case and workflow once, and Dispute Desk finds a seeded dispute's charge at the bank | ui | current deployed-only #770 |
| uc-445 | console | Start a run opens the chosen workflow's form at once, names fields by their titles, offers choices as selects, and uploads or picks a file | ui, sdk, cli | passing | safe |
| uc-466 | console | Start run draws the trigger's start form: a test email runs as a mailbox email does and reaches a Human Task; Files starts a workflow with a file; sub-workflows are not offered; a re-upload under another purpose reuses the file | ui | passing |
| uc-469 | console | A person lands on Chat's home, asks what needs them, approves a Human Task from its card and sees the run move on | ui | passing |
| uc-460 | console | A reviewer works Human Tasks grouped by case, decides beside a fixed decision panel with step-up and options, moves to the case's next task, is offered no Reassign, and every old task link opens there; each task says its step in words, the approvals it needs and what the reader may do, and search runs on the server | api, ui | passing |
| uc-477 | console | An email-started run's page tells the email, the read beside the document and a row per run it started, named, with its case and Human Task; an unmatched debtor gets a No customer matched case and task | ui | passing |
| uc-500 | console | A case says what is left, on whom and by when, how its work began (form, email or by hand), one timer, and one feed of what happened in the run page's sentences | ui | passing |
| uc-508 | console | Activity, a Human Task's write preview, the case list's first response and the run page read a step in the API's words: no tool, node or workflow id, the outcome in words | ui | passing |
| uc-517 | console | The console has no preview mock pages: an agent's ID to copy, an allowed host added in place from a tool, and every former preview route answers 404 but human-tasks | ui | passing |
| uc-525 | console | A workflow waits for long-running work: Extract from file parks on a long read and resumes on extraction.finished, a Wait for step resumes on its signed callback or times out by its own port | ui | passing |
| uc-486 | console | Workflow steps are laid out with gaps and port order and lines go around steps, re-routed when a step is dropped, in the preview, the step editor (Tidy up and Undo) and a run's canvas | ui | passing |
| uc-505 | console | Pages wait for the person's team after sign-in: a remembered team they do not hold gives way to theirs, and a record in another team says not found, or in another team, with a switch | ui | superseded |
| uc-510 | console | What's new lists the changelog newest first in plain words with a Coming next tab, and its unread dot clears once opened | ui | passing |
| uc-516 | agents-service | An account admin sees every background process and what it did; a builder is told the page is not theirs; a stopped worker reads late then stopped; a team sees only its own background jobs in Activity | ui | passing |
| uc-526 | agents-service | Another team's records answer not found | api, ui | passing |
| uc-531 | tools-service | A builder adds a Python function tool that runs sandboxed: it reads two bound tools through ops.call, hands a secret by name that the bank receives and no log holds, and is stopped at an unbound tool, a socket, its time limit and its memory cap | api, ui | passing |
| uc-532 | models-service | An account admin saves a model provider key on Settings and a model call signs in to the provider with it; no other person sees or sets one | ui | passing |
| uc-552 | console | A person works from one Chat, with Overview, their chats and the pages of one area in a folding sidebar, and an ended session keeps their draft | api,ui | passing |
| uc-560 | console | Screens open from saved data, and every request logs its time and returns Server-Timing, with one request id across services | api | passing |
| uc-558 | tools-service | Connect your own Salesforce account | api, sdk, cli, ui | planned |
| uc-561 | agents-service | Memory follows a person across a team's agents and they take it back | api | api passing |
| uc-562 | console | Every list, record and settings page reads well on a phone and on a desktop: no preselected decision, phone lists show the name, search boxes and descriptions read in full, tab strips scroll with a cue, a way back on record pages | ui | superseded |
| uc-563 | platform-service | A developer installs the sample team with one command, and a second run makes nothing | cli | passing |
| uc-564 | tools-service | A team turns on the Salesforce plugin, and its agents work cases and cite its articles | api, sdk, cli, ui | draft |
| uc-565 | agents-service | A SQL Server install migrates agents to the head | api | api passing machine |
| uc-581 | tools-service | An agent queries Salesforce seven ways, a page at a time, and nothing it types changes a query | api, ui, cli | current |
| uc-566 | agents-service | Agents starts and a chat turn saves its checkpoint | api | api failing |
| uc-567 | agents-service | Every workflow run ends with a clear outcome: a run nothing is working on shows Stuck with the reason and Retry, and an email whose run will not start is set aside with Run again | api,ui | passing |
| uc-568 | agents-service | Document workflows: a builder reads any document as full text or proposed fields, shares a workflow as a form, runs it once per row of a CSV, and builds a two-source workflow from a description | api, ui, cli | passing |
| uc-580 | console | Superseded by uc-607: connecting systems from one grid and one large dialog; its steps moved to uc-607 and its script is removed | ui | superseded |
| uc-588 | tools-service | A developer's plugin signs in every way a system asks, and its agents call it | api, sdk, cli, ui | draft (api, sdk pass) |
| uc-607 | console | A team connects apps from one catalog: a catalog of apps, Connect in a small window, an app's page where a person connects their own account and a tool runs with it | api, sdk, cli, ui | draft |
| uc-583 | tools-service | A team connects a system that allows only certificate sign-in, and its agents call it | api | draft |
| uc-584 | tools-service | A plugin sends the headers, forms, sign-in steps and limits a system needs | api, cli | draft |
| uc-609 | tools-service | A team reviews a plugin update before its tools change | api, ui | draft |
| uc-590 | agents-service | A team installs a plugin's agent, skill, workflow and document type as its own copies, through the checks a person's create goes through | api, sdk, cli, ui | passing |
| uc-605 | models-service | A team runs its agents on its own Azure OpenAI resource, set on Settings or at install, and calls stay in its region | api, cli, ui | passing |
| uc-610 | agents-service | An agent with many tools finds the one it needs by searching, and runs it through the same checks | api | current |
| uc-613 | tools-service | An agent reads a team's file and a document's fields by its type, and never another team's | api, ui | api, ui passing |
| uc-611 | tools-service | A developer builds a REST tool and runs it for real | api, sdk, ui | current |
| uc-612 | tools-service | An install turns a feature on or off from its config | api, ui | passing |
| uc-614 | platform-service | A developer calls any API as a standard dev user | api | passing |
| uc-615 | tools-service | A team admin sets its own app credential and tests it with their account | api, sdk, cli | draft (api, sdk pass) |
| uc-616 | tools-service | Usage shows only this team's tool calls and whom each ran as | api, sdk | passing |
| uc-617 | tools-service | An app that fails says why: an expired account, a run waiting for a person's account, an unknown host | api | draft |
| uc-618 | tools-service | Turning an app off names its users, a leaver loses their accounts, and Replace rotates a key | api | draft |
| uc-619 | agents-service | A new team's assistant answers from its knowledge and files | api | passing |
| uc-620 | agents-service | Any file a workflow or chat reads ends read or with a reason | api, ui | draft |
| uc-621 | agents-service | A builder runs the three foundation Examples | sdk | current |
| uc-622 | agents-service | A builder asks the first three published agents | sdk | current |
| uc-623 | agents-service | Test-run a workflow from a file | sdk, cli | current |
| uc-624 | agents-service | A builder runs the two composition Examples | sdk | current |
| uc-625 | tools-service | Connect comes back Connected in any window, for every sign-in app | ui | draft |
| uc-626 | tools-service | Apps screens offer only what you may do, in plain words | api, ui | draft |
| uc-627 | tools-service | A team connects Salesforce at its company address and its agents query that org | api, ui | draft |
| uc-628 | tools-service | An admin turns an app on in one window and everyone can use it | api, ui | draft |
| uc-629 | files-service | A file's page shows its preview or says why not | ui | draft |
| uc-668 | tools-service | An advisor's meeting log saves the opportunity and its note together, or neither | api | current |
| uc-671 | tools-service | Connectors for people: one row per app, an app off for the team, a per-chat connector set | api, ui | current |
| uc-672 | documents-service | A scan, a half scan and a filled form are each read once by documents-service and cited from a knowledge base by the OCR'd page | api, sdk | passing |
| uc-673 | agents-service | A scanned file attached in chat is read with OCR and reaches the agent whole | api, ui | passing |
| uc-674 | tools-service | An app's page shows one state and its next action | ui | current |
| uc-675 | kb-service | A website source keeps a knowledge base current, and answers cite it | api, sdk, cli | passing |
| uc-676 | kb-service | Push knowledge from another system | api, sdk, cli, ui | passing | safe: api |
| uc-677 | kb-service | Turn on rerank and query rewrite | api, sdk, cli, ui | passing |
| uc-678 | kb-service | Take in SharePoint libraries and Confluence spaces | api, sdk, cli, ui | passing |
| uc-691 | tools-service | A second live org signs in at its own address and a call naming it reaches it | api | current |
| uc-692 | tools-service | A second account of an app that is not Salesforce signs in at its own server | api | current |
| uc-693 | tools-service | Every account row says what it points at, also for an app that declares nothing and a custom app | api | current |
| uc-694 | tools-service | A call naming another person's own account or another team's account is refused | api | current |
| uc-695 | agents-service | A workflow step that names an account runs in that account | api | current |
| uc-696 | agents-service | An agent runs in the account it names, and a step it starts runs in the step's | api | current |
| uc-697 | agents-service | A chat uses the account picked for it, and a new chat starts on the default | ui | current |
| uc-698 | tools-service | A call naming an account that no longer exists is refused, never sent to the default | api | current |
| uc-699 | tools-service | Two accounts of one app in one team never share a name | api | current |
| uc-700 | tools-service | A test run that names a live account uses the test account or is refused | api | current |
| uc-701 | agents-service | Renaming an account changes no published version, and the next publish names the dead name | api | current |
| uc-702 | tools-service | A person adds a second account of their own at their own address and makes it their default | api, cli | current |
| uc-703 | tools-service | Add account is on the Accounts tab for whoever manages apps, and never for a member | ui | current |
| uc-704 | agents-service | The model is told the account each app uses and cannot switch it in words | api | current |
| uc-705 | tools-service | Callers from before several accounts keep working | api, sdk | current |
| uc-706 | tools-service | A package app runs on the chosen org and never on one without the package | api | current |
| uc-707 | agents-service | An account a workflow or agent names is not deleted until nothing names it | api, ui | current |
| uc-708 | agents-service | An expired sign-in on an account a step, agent or chat names waits for a new sign-in and never uses another account | api | current |
| uc-709 | tools-service | Changing who signs in to each person makes calls act as the person, and schedules keep the shared login | api | current |
| uc-710 | console | A new row shows right after it is added, whatever page or search the list is on | ui | passing |
| uc-720 | models-service | A refused model call in chat says what went wrong with the provider and what to do, worded for an admin or a member | ui | passing |
| uc-721 | tools-service | A connected app writes at once: every tool on and writes run without asking until a team admin turns asking on, per team or per app; a turned-off tool says how to turn it on | api, sdk, ui | passing |
| uc-730 | console | A team admin decides whether agents ask before changing an app with one switch on Approvals, who answers once it is on, and a test-account checkbox under Advanced | ui | current |
| uc-731 | agents-service | A team that makes a second guardrail of the same name is refused with name_taken, and the first keeps the plain slug | api | draft | safe |
| uc-733 | platform-service | A person connects an assistant to a team's MCP address with their company sign-in; a console token, another address and a person who left the team are refused | api, ui | passing |
| uc-740 | agents-service | Start a skill from a template | sdk, cli | page |
| uc-741 | agents-service | List and install templates from an assistant | mcp | page |
| uc-742 | agents-service | A team's skill is an assistant's prompt | mcp | page |
| uc-743 | agents-service | Prepare a client meeting from the slash menu | api, sdk, cli, mcp, ui | page |
| uc-744 | agents-service | Update an opportunity from the same skill | api, sdk, mcp, ui | page |
| uc-745 | agents-service | Skills stay out of reach without the right | api, mcp | page |
| uc-746 | agents-service | Only published skills are offered | api, mcp | page |
| uc-747 | agents-service | A required input must be filled | api, mcp | page |
| uc-748 | agents-service | A pick over the reply's budget is refused | api | page |
| uc-749 | agents-service | A part needing a tool the agent lacks is locked | api | page |
| uc-750 | agents-service | An admin limits what the menu offers | api | page |
| uc-723 | console | The console lists every area as an open sidebar section, offered only by what the person may open: admin, builder, reviewer, viewer, a chat-only person and a person in two teams; with the area_tabs flag on, the area tabs come back | ui | passing |
| uc-722 | console | The areas rest on server facts: the seeded people hold the cells the areas are built from, and the tool-call list shows one call by its id | api | passing |
| uc-workflows-1 | agents-service | A Schedule trigger starts one run when its tick is due and once per key, and a saved schedule starts one run at each slot from the worker's clock | api, sdk, cli | passing |
| uc-workflows-2 | agents-service | A builder reads why a test run failed: its kind, code, the failed step, a sentence for an end user and the End it stopped at | api, sdk, cli | passing |
| uc-workflows-3 | agents-service | A workflow started from chat outlasts the wait: the call shows a run still going, and the card follows the run to its end | api, ui | current |
| uc-platform-1 | platform-service | A team's running work is counted for that team only, and the delete check names it and stops the deletion | api | passing |
| uc-751 | agents-service | Evals keep saved cases and runs for the team | api, sdk, cli, ui | current |
| uc-752 | agents-service | An agent answers from a knowledge source with a citation, in mock and real mode | api, sdk, ui | works |
| uc-753 | tools-service | An agent reads with a tool, asks for approval, and the write runs only after approval, in mock and real mode | api, sdk, cli | works |
| uc-754 | tools-service | Approval fails closed: when the approval rules cannot be read, a write that needs approval is refused and never runs | api | works |
| uc-755 | tools-service | A team holding only a workflow grant on another team's tool module uses it through the workflow and cannot edit, publish, run, revoke or delete it | api, ui | works |
| uc-756 | agents-service | A shared form filled in signed out starts a workflow with knowledge and a tool, a person approves a step, and the run finishes with a record | api, ui | works |
| uc-757 | agents-service | A builder writes a skill with steps and an agent brief, and a chat follows the steps | api, sdk, cli, ui | current |
| uc-948 | agents-service | A builder edits an agent's brief and what it uses on one page; a viewer and a member read it | api, sdk, cli, ui | current | safe: api |
| uc-949 | platform-service | A new workspace chats and writes with no extra setup; the first admin connects a model key | api, sdk, ui | current |
| uc-761 | console | A builder edits a workflow that saves itself, publishes it past its problems and compares its versions | sdk, cli, ui | current |
| uc-1404 | console | The workflow editor saves only what a person changed and undoes it step by step | ui | current | safe |
| uc-1405 | console | A paused agent stops the publish of a workflow that runs it | ui | current | safe |
| uc-1406 | console | The skill editor saves a field when it is left and a change after an idle moment | ui | current | safe |
| uc-762 | agents-service | A builder tries one path of a skill: reads run, a write is planned and sent once only when confirmed, and nothing is stored | api, ui | current |
| uc-763 | agents-service | A run outlives a killed worker and redrives from its failed step | api | works |
| uc-764 | console | An agent page shows its save state, its model, knowledge, tools and skills on the main page, and a channels tab | ui | draft |
| uc-765 | console | A builder asks two versions of an agent one question and reads the replies side by side | ui | passing |
| uc-766 | console | A role given to a group, and the approvals cell on the role's page | ui | draft |
| uc-767 | console | A person who only chats sees My connections in the sidebar and can chat | ui | draft |
| uc-768 | console | One create form holds a name to the same rule the server keeps | ui | draft |
| uc-769 | console | My connections is a page of its own, the same for an admin and a member | ui | draft |
| uc-770 | tools-service | Admins see people's app sign-ins and end one | ui | current |
| uc-771 | agents-service | A builder takes a new skill to its first publish in under ten minutes | ui | current |
| uc-781 | console | Record editors and list pages share one header, one tab strip and one section style | ui | draft |
| uc-772 | kb-service | Search a long document's pieces on the server | api | draft | safe |
| uc-782 | agents-service | Only a person who may decide a review decides, resumes or replays it | api | current |
| uc-790 | tools-service | A chat user never chooses between their own login and the team's | api, ui | current |
| uc-779 | files-service | A watched folder brings files in | api, ui | passing |
| uc-780 | console | A long list or text in a table cell stays inside its column | ui | superseded |
| uc-791 | models-service | A provider type added as a file shows in the add list | api, ui | current |
| uc-792 | models-service | An admin connects Anthropic and an agent's model settings reach its chat | api, ui | current |
| uc-agents-1 | agents-service | An agent's tools are chosen by app: searched, opened, all of an app's tools added in one save, and listed by app with counts | api, ui | draft | safe: api |
| uc-agents-2 | agents-service | An agent is applied from a spec file, read back the same, and a bad file is refused with each field's path | api, sdk, cli, ui | current |
| uc-agents-3 | agents-service | An agent answers only from the knowledge bases it was given, never from the team's other bases | api | draft | |
| uc-950 | agents-service | A workflow stops on a value that never arrives and a review names its deciding role | api | current |
| uc-951 | agents-service | A builder adds steps that join the selected one and keys act only on the canvas | ui | current |
| uc-952 | models-service | Every account chats on the install's shared default model | api, ui, sdk | draft |
| uc-953 | models-service | Only the install's holder changes the shared default model | api | draft |
| uc-955 | models-service | A key at its spending cap refuses the call that could pass it | api | draft |
| uc-954 | tools-service | Turning an app on again with each person signing in applies it | api | draft |
| uc-956 | kb-service | Open a document beside the text read from it | api, cli, ui | passing |
| uc-957 | kb-service | Open a deck or Word file as pages | api, cli, ui | passing |
| uc-984 | kb-service | Staff ask a knowledge base about real documents and get the fact, the page and a plain reason | api | current |
| uc-958 | platform-service | A signed-in role reads its own profile | api | passing | safe |
| uc-959 | agents-service | A test chat streams typed events and a turn can be stopped | api, sdk, ui | current |
| uc-1330 | agents-service | A chat reply survives rare connection faults | ui | current |
| uc-960 | tools-service | A developer uploads a Python function as a code tool from the SDK | sdk, ui | draft |
| uc-961 | agents-service | A chat answer from a code tool draws and reloads | api | draft |
| uc-962 | agents-service | A builder describes an agent and gets a draft | api, sdk, cli | current |
| uc-963 | agents-service | A builder brings an agent in from a file or a blank start | api, sdk, cli, ui | current |
| uc-964 | agents-service | A workflow step waits for its plan to be approved | api, ui | current |
| uc-965 | agents-service | Edit an agent's brief and skills | sdk, cli, ui | draft |
| uc-966 | agents-service | A workflow's agent step holds a write for a reviewer, sends it once approved and stops with the reason when rejected | api, sdk, cli, ui | current |
| uc-968 | agents-service | A failed run continues on the fixed workflow version | api, ui | current |
| uc-980 | tools-service | A builder finds a tool by describing its job | api | draft | safe |
| uc-981 | tools-service | Re-importing an API shows what changed and updates the module | api | draft | safe |
| uc-982 | tools-service | Each app shows the state its test call proves | api | draft | safe |
| uc-983 | tools-service | An app on an address not yet allowed sends Security a request | api | draft |
| uc-967 | platform-service | One caller cannot spend everyone's limits; retired: proven by the tools-service and platform-service lockout tests, since no person reaches these limits through the target | api | retired |
| uc-985 | kb-service | A knowledge base writes a cited answer in its test | api | draft |
| uc-986 | kb-service | Delete one document from a knowledge base | api, cli | draft |
| uc-987 | platform-service | A person of another team cannot read this team's knowledge or tools | api | draft |
| uc-990 | kb-service | Delete a knowledge base and free its documents | api | draft | safe |
| uc-988 | agents-service | Sort a support email and draft the reply: the category and the draft's text are checked, not only the run's end | sdk | draft | safe |
| uc-989 | agents-service | Read an invoice file into fields: the values read are checked, not only the run's end | sdk | draft | safe |
| uc-991 | platform-service | The second line reads the risk portfolio, a project hub and a draft | ui | draft |
| uc-992 | models-service | A rate-limited model call is retried and answered once; retired: proven by models-service tests/test_litellm_provider.py, since no person holds a model key on the target | api | retired |
| uc-agents-4 | agents-service | A person retries a chat reply that failed on a busy model | ui | passing |
| uc-agents-5 | agents-service | A person sets up a new agent tab by tab and tests it in chat | ui | passing |
| uc-agents-6 | agents-service | A case record keeps its case number and account id readable and masks a person's own numbers | api | passing |
| uc-agents-7 | agents-service | A Salesforce write waiting for approval is masked for a viewer and real for its approver | api | draft |
| uc-993 | kb-service | Open one document in the sheet and on its page and read it the same | ui | draft |
| uc-994 | kb-service | A document says what it is and what it claims | api | current |
| uc-995 | tools-service | A team is never offered another team's tool | api | passing |
| uc-996 | tools-service | A tool asks first at once | api | draft |
| uc-997 | documents-service | Split a loan packet and move a page | api | draft |
| uc-998 | documents-service | One notice of a packet is read apart from its neighbours | api, sdk, ui | draft |
| uc-999 | documents-service | A read the model could not finish goes to a person who must fill the required fields | api, sdk, ui | draft |
| uc-1000 | platform-service | A risk admin creates a project, makes the Policy library and asks both | api, sdk, cli, ui | current |
| uc-1001 | platform-service | A risk admin assesses a project and sets its level by hand | api, sdk, cli, ui | current |
| uc-1002 | documents-service | A filled-in form is read without asking the model | api, sdk, ui | draft |
| uc-1003 | kb-service | The demo knowledge seed wires the advisor to the bank tools on a fresh stack | cli | passing |
| uc-1004 | documents-service | Correct a split loan packet through the SDK | sdk | draft |
| uc-1005 | platform-service | A risk admin downloads a project's evidence file | api, sdk, cli, ui | current |
| uc-1006 | agents-service | A document read lists every field in its order with a mark for how it was read, and shows lists and groups in place | ui | draft |
| uc-1007 | platform-service | Record what each kind of API key reaches | api | draft |
| uc-1008 | kb-service | A source whose document failed to read says Degraded with the count | api | draft |
| uc-1010 | platform-service | A risk admin keeps a risk register | api, sdk, cli | draft |
| uc-1011 | kb-service | Add Word forms and macro-enabled Office files | sdk | current |
| uc-1012 | agents-service | Fair run turns | api | draft |
| uc-1307 | kb-service | Try a search with other options before saving them | api | draft |
| uc-1306 | kb-service | Add data in four ways without leaving the page | api, ui | draft |
| uc-1400 | kb-service | See how far a sync is, what failed and try it again | api, ui | draft |
| uc-1304 | kb-service | An app that starts with the stack syncs, changes and loses a page | api | draft |
| uc-1312 | kb-service | Bring in Confluence and keep it current | api, sdk, ui | current |
| uc-1313 | kb-service | Bring in Zendesk and keep it current | api, ui | draft |
| uc-kb-1 | kb-service | A knowledge sync survives a stopped server | api, ui | draft | |
| uc-kb-2 | kb-service | Keep a document's trust current | api, cli, ui | draft | |
| uc-kb-3 | kb-service | Clean up a knowledge base's documents | api, cli, ui | draft | |
| uc-kb-4 | kb-service | Search several knowledge bases in one call | api, sdk, cli, ui | draft | |
| uc-kb-5 | kb-service | Work a knowledge base's unanswered questions | api, sdk, cli, ui | draft | |
| uc-1240 | kb-service | Search says when nothing answers | api | draft |
| uc-1241 | kb-service | An agent on all team knowledge bases declines an uncited answer | api | passing |
| uc-1242 | kb-service | An agent narrows its knowledge search to one collection | api | passing |
| uc-1200 | kb-service | Twelve awkward documents keep their text | api | failing |
| uc-1201 | kb-service | A website page inside one form is indexed with its text | api | passing |
| uc-1202 | kb-service | A page with a small article keeps its body text | api | passing |
| uc-1203 | kb-service | An HTML table with merged cells answers with the right column | api | passing |
| uc-1204 | kb-service | A cleaned page keeps a sentence that starts like boilerplate | api | passing |
| uc-1205 | kb-service | A document emptied by cleaning says why | api | passing |
| uc-1206 | kb-service | A numbered procedure answers with its step numbers | api | passing |
| uc-1220 | kb-service | A bad source rule is refused and the source still syncs | api | draft |
| uc-1221 | kb-service | A base with Table rows on answers a fee question from one row | api | draft |
| uc-1222 | kb-service | A fixed-size source answers a question worded like a heading | api | draft |
| uc-1223 | kb-service | A source moved to another collection is found by a condition on it | api | draft |
| uc-1224 | kb-service | A condition on a mapped detail field narrows a search | api | draft |
| uc-1260 | kb-service | A row on page two of a long PDF table answers under its column heading | api | passing |
| uc-1261 | kb-service | A percent in a workbook answers as a percent | api | passing |
| uc-1262 | kb-service | A filled PDF form is found by a condition on one of its fields | api | passing |
| uc-1263 | kb-service | An email with an attached price list answers from the attachment and cites the email | api | passing |
| uc-1310 | knowledge | See a failed job and try it again from one page | api, sdk, cli, ui | current |
| uc-1014 | agents-service | Chat gives the conversation the screen, on a laptop and on a phone | ui | draft |
| uc-agents-8 | agents-service | An agent names its owner, sponsor and data class, and a team can require an owner to publish | api, ui | draft |
| uc-1401 | kb-service | Set how a search chooses chunks and says nothing answers | api, sdk, cli | current |
| uc-1402 | kb-service | Try a source's settings on one document before saving | api, sdk, ui | current |
| uc-1320 | documents-service | A masking team never reads a real number from a document | api, ui | current |
| uc-1015 | agents-service | A builder works on an agent's page with its limits and accounts | ui | current |
| uc-1016 | agents-service | A builder opens every step type and reads only plain words | ui | current |
| uc-1017 | agents-service | A workflow asks a person a question and goes on with the answer | sdk, cli | current |
| uc-1321 | agents-service | Every publish decision is in the audit log | api, sdk, cli | current |
| uc-1340 | agents-service | a reply that changes nothing says so | ui | passing |
| uc-1341 | files-service | A box open on a document writes over nothing changed meanwhile | ui | current |
| uc-1342 | files-service | Start a document from a template | api | current |
| uc-1407 | files-service | Make a client's investment proposal as slides | api | current |
| uc-1403 | documents-service | Try a document type before you save it | sdk, ui | current |
