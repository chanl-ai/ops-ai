# The opsai command line

Status: current.

Your agents, workflows and knowledge bases change every week, and each change is a set of clicks that nobody can compare
or repeat. The `opsai` command does from a terminal what the console does: author and publish agents and workflows, start
runs, decide Human tasks, chat, and manage apps, knowledge, secrets and people. It ships with the Python SDK and calls
the same API with the same permissions, so a change you keep as a file can be reviewed, applied again after each edit
and run from CI.

## Start a run from your terminal

<!-- site: steps -->
1. **Install it.** [Install the CLI](../guide/install-cli.md) shows how, including from a private package index.
2. **Sign in.** `opsai login` asks for your work email and password and keeps the session in a profile. It signs in with a password only. Where people sign in through the company's identity provider, use an API key in `OPS_API_KEY` instead, because signing in through the provider from the command line is planned.
3. **Start a test run and wait for it.** The run ends or stops at a Human task, which is a step that waits for a person to decide. The command prints where the run ended.

```bash
opsai login --base-url https://ops.example.com --team team_claims
opsai people me
opsai runs start wf_card_dispute --input "cardholder=Jordan Example,amount=120.00" --wait
```

A run is a test run unless you pass `--live`, and a test run uses an app's test account when it has one. `opsai people me`
prints who you are signed in as and your teams, so it is a quick check that the profile works.

If the profile is missing or the password is wrong, the command prints the refusal and exits non-zero, and you run
`opsai login` again.

## Keep your definitions in version control

Every change made in the console is a change nobody can diff, repeat on staging or hand to a colleague. A definition kept
as a file and applied with `opsai agents apply` or `opsai workflows apply` can live in version control and go through
review like code.

`opsai workflows export` writes `base` in the file: the version and digest it was read at. `opsai workflows apply` sends
them and, once the version is stored, writes the new ones back, so the same file can be edited and applied again. When
someone saved a newer version since, it stores nothing and exits 3: export to another file and carry your change over,
because exporting over an edited file loses the edit. Remove `base` to replace the newest version, and from a file that
came from another install.

A workflow file that a pipeline applies from version control goes without `base`. It is not compared, so it replaces the
newest draft. [Keep an exported file](../guide/workflows.md#keep-an-exported-file) lists each case.

## Options every command takes

| Option | What it does | Default |
|---|---|---|
| `--profile NAME` | Which saved sign-in to use | The current profile, or `OPS_PROFILE` |
| `--team TEAM` | The team the command acts in | The profile's team, or `OPS_TEAM` |
| `--base-url URL` | The install's address | The profile's address, or `OPS_BASE_URL` |
| `--json` | Machine-readable output | Text for people |
| `--quiet` | Print only what a script needs | Off |

Each option works before the verb and after it, in every area: `opsai workflows --profile staging list` and
`opsai workflows list --profile staging` do the same. Given in both places with different values, the one after the
verb wins. `--as ROLE` (a local stack only) follows the same rule.

A list prints one short line per row, and `(none)` when it is empty; `templates list`, `egress list`,
`resources list`, `agents tool-options` and `agents references` print the whole answer either way. `--json` prints
the whole answer as the API gave it, on one line, so a script reads `--json` and never the text:

| Command | Text | `--json` |
|---|---|---|
| `opsai agents list` | Id, name, role and version of each agent | Every agent in full, with its instructions |
| `opsai workflows types` | Id, label and group of each step type | Every step type with its parameters |
| `opsai people me` | Your name and email, then one line per team with your role | The same, with your permissions, policies and flags |

Profiles are kept in `~/.config/ops-ai/config.json`, readable only by you, and `OPS_CONFIG` names another file. An API
key in `OPS_API_KEY` is used when there is no saved session. If a saved sign-in exists, the Python command sends its token ahead of the key, so point `OPS_CONFIG` at a file that holds `{}` when a script must act as the key.

## Exit codes in a script

The command exits 0 when it is done. A refused or failed call, and a run that ended failed, exit by the error's kind, so a
script can tell a refusal from a failed app without reading the text:

| Kind | Exit code |
|---|---|
| input | 2 |
| refused | 3 |
| upstream | 4 |
| timeout | 5 |
| internal | 6 |

Exit 1 means the command rejected a value before calling the API. Exit 2 means the API refused the input, or the command found a usage or setup problem.

## Every area and verb

| Area | Verbs | For |
|---|---|---|
| `login` | | Sign in and keep the session in a profile |
| `logout` | | End a profile's sign-in and remove its tokens; takes `--profile`, not `--base-url` or `--as` |
| `workflows` | `init`, `convert`, `types`, `type`, `validate`, `plan`, `apply`, `export`, `save-copy`, `diff`, `publish`, `pause`, `archive`, `run`, `send-test-email`, `list`, `forms`, `batch-start`, `batch`, `watch`, `inspect`, `trace`, `test`, `retry`, `decide`, `schedule` | Author a workflow as a file, publish it and run it; `schedule show\|save\|clear\|kinds\|preview` sets when it runs by itself; `show` prints the saver's name, the last outcome with the clock's reason, and why it is idle |
| `agents` | `validate`, `apply`, `export`, `publish`, `publish-check`, `pause`, `chat`, `run`, `test`, `trace`, `eval`, `list`, `tool-options`, `grant-tools`, `references`, `add-reference`, `sections`, `sections-apply`, `sections-reset` | Author an agent and its brief, grant it tools and what the brief mentions, test it, run its eval cases and publish it |
| `chat` | `agents`, `threads`, `start`, `say`, `show`, `calls`, `connected`, `approve`, `reject`, `submit`, `transcript`, `transcripts`, `script`, `evals` | Chat as the chat screen does; script a conversation and score it |
| `runs` | `list`, `start`, `show`, `events`, `cancel`, `retry`, `redrive`, `bulk` | Start and follow workflow runs; `redrive` sends a failed run again from its failed step (it fails with a `TypeError` today; use the console or `bulk`), and `retry` continues a stuck run from its last step, and `bulk` redrives or cancels every run a filter matches |
| `jobs` | `list`, `show`, `retry`, `cancel` | Background jobs, as the Jobs page lists them. `list` filters by `--state`, `--kind`, `--since` and `--search`, takes `--team all`, shows one page (`--page`), and says which services could not be reached. `retry` and `cancel` are sent once, and exit 3 when the job's state does not allow them |
| `tasks` | `list`, `types`, `show`, `decide`, `approve` | Work the Human tasks queue |
| `cases` | `list`, `types`, `show`, `note` | Read cases and add notes |
| `threads` | `list`, `show`, `inbox` | Read conversations |
| `apps` | `list`, `show`, `on`, `add-tool`, `accounts`, `default`, `mine`, `connect`, `test`, `auth-configs`, `people`, `end-sign-in` | Turn on apps, connect accounts, and see or end each person's sign-ins |
| `connectors` | `list`, `connect`, `finish`, `accounts`, `disconnect` | Your own sign-ins on apps |
| `tools` | `list`, `show`, `run`, `calls`, `call`, `create`, `discover`, `import`, `request-review`, `decide-review`, `publish` | Take an OpenAPI description to a published tool, and read the call log |
| `secrets` | `list`, `create`, `rotate`, `rename`, `delete` | The team's secrets; a value is read from `--value` or standard input and never printed |
| `egress` | `list`, `allow-host`, `allow-range`, `remove-host`, `remove-range` | The hosts and ranges tools may reach (Security admins) |
| `policies` | `get`, `set` | The team's policies |
| `kb` | `bases`, `show`, `documents`, `sources`, `source`, `items`, `text`, `card`, `create`, `add-source`, `scopes`, `delete`, `delete-document`, `set`, `push`, `add-file`, `add-text`, `sync`, `search`, `changes`, `change` | Knowledge bases and what is in them. `text` and `card` read a document ([Read the text from code](../guide/knowledge.md#read-the-text-from-code)) |
| `files`, `documents` | `list`, `show`, `upload`, `limits`, `watch`; `types`, `type`, `extractions`, `extraction`, `split` | Files, watched folders and what is read from files. `documents split` cuts a file into its documents, `split show` lists them and `split move` saves a new layout ([Split a document packet](../guide/use-cases/split-a-document-packet.md)) |
| `resources`, `templates` | `list`, `plan`, `add`, `update`, `remove`; `list`, `install` | Copy an app's agents, skills and workflows, or a template, into the team |
| `skills` | `list`, `show`, `versions`, `apply`, `export`, `publish`, `references` | Keep a skill as a file, publish it and read its versions; see [Skill examples](../guide/examples/skills.md#manage-skills) |
| `guardrails`, `widgets` | `list`, `show` | Read the team's guardrails and widget templates |
| `people` | `list`, `invite`, `roles`, `role`, `me` | Members, invites and roles; an invite is printed unless `--send` |
| `models` | `aliases`, `providers`, `provider-types`, `catalog`, `knobs`, `keys`, `test` | Model aliases and their prices; providers and keys for account admins (no key value is shown) |
| `memories` | `list`, `forget`, `forget-agent`, `export` | What agents remember about you |
| `test-data` | `clean` (lists; `--confirm` removes) | Find and remove what test runs made |
| `plugin` | `validate`, `test` | Build and check a plugin (needs the plugin extra) |

`opsai <area> --help` lists each verb's arguments.

## Limits

- `workflows form`, `eval`, `replay` and `fork` are listed by the command but planned; they do nothing yet.

## Next

<!-- site: cards -->
- **[Install the CLI](../guide/install-cli.md)**: Install it, including from a private package index.
- **[Python SDK](../sdk/python.md)**: The same calls from Python.
- **[HTTP API](http-api.md)**: The routes underneath every command.
