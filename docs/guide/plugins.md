# Building a plugin

Status: current. Plugins load from the install's plugins folder, with no switch. What is not built yet is listed at
the end. Installing a plugin and turning it on for a team are in [Install and turn on a plugin](plugins-install.md).

If your team needs a system that Ops AI does not ship with, this page shows how to write a plugin for it.

A plugin brings one outside system to Ops AI as a single installable package: how a team signs in to it, the tools
agents may call on it, the knowledge it can feed into a knowledge base, and agent templates that use those tools. It is
a Python package holding a manifest file. Most plugins are only that file: the tools service runs each tool from
its request template, so no plugin code runs for them. A tool's paging, and a query built from a model's values, are
data too. Python is used only where the manifest cannot say what a tool does, such as making several requests or
reading a binary answer. The worked example is Salesforce in the built-in plugins repository; every path below is
relative to that folder unless it says otherwise. Changes to that repository go on a branch and through a pull request.

The manifest file is `plugin.yaml`. The Salesforce example lives at `plugins/salesforce/`.

## What a plugin holds

| Part | Where | What it does |
|---|---|---|
| Manifest | `src/ops_plugin_salesforce/plugin.yaml` | Id, version, connection, settings, tools, knowledge sources and templates, schema `ops-ai/plugin@2` |
| Entry point | `pyproject.toml`, group `ops_ai.plugins` | How tools-service finds the installed plugin: `salesforce = "ops_plugin_salesforce:plugin"` |
| Plugin object | `src/ops_plugin_salesforce/__init__.py` | `plugin = Plugin.beside(__file__)`, which reads the manifest next to it |
| Python tools | a module beside the manifest | Functions marked `@tool(access=...)`, named from the manifest by their full import path, `function: <package>.<module>:<function>`. Salesforce has none; `services/tools-service/tests/plugin_desk/kb.py` in ops-ai is a small one |
| Templates | `src/ops_plugin_salesforce/templates/` | Agents, skills, workflows and document types the manifest lists under `templates`; a team adds its own copy from the App's Resources tab |
| Tests | `tests/test_tools.py` | Each tool against a fake of the system, through the SDK's runner |

## Start a new plugin

The smallest plugin is four files: a package file, a manifest, the line that loads the manifest, and one test. This one
signs in with an API key and has one read tool. Make the folder anywhere, then check and test it from the ops-ai
checkout, as below.

```
ticketdesk/
  pyproject.toml
  src/ops_plugin_ticketdesk/__init__.py
  src/ops_plugin_ticketdesk/plugin.yaml
  tests/test_tools.py
```

`pyproject.toml` names the package and the entry point tools-service finds it by:

```toml
[project]
name = "ops-plugin-ticketdesk"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
dependencies = ["ops-plugin-sdk"]

[project.entry-points."ops_ai.plugins"]
ticketdesk = "ops_plugin_ticketdesk:plugin"

[build-system]
requires = ["hatchling>=1.25"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/ops_plugin_ticketdesk"]
```

`src/ops_plugin_ticketdesk/__init__.py` loads the manifest beside it:

```python
from ops_plugin_sdk import Plugin

plugin = Plugin.beside(__file__)
```

`src/ops_plugin_ticketdesk/plugin.yaml` is the plugin itself (every field is in The manifest, below):

```yaml
schema: ops-ai/plugin@2
id: acme.ticketdesk
title: Ticket desk
version: 0.1.0
sdk: "1"

connection:
  kinds: [api_key]
  api_key: { placement: header, name: X-Api-Key }
  sign_in: [team]
  health_check: { path: /me }

settings:
  api_url: { type: string, default: "https://api.ticketdesk.example", title: API address }

egress: ["{api_url}"]
endpoint: "{api_url}"

tools:
  - name: get_ticket
    title: Get a ticket
    description: One ticket by its number, with its subject and status
    access: read
    input:
      number: { type: integer, description: "The ticket number, such as 4182" }
    request:
      method: GET
      path: "/tickets/{number}"
```

`tests/test_tools.py` calls the tool against a fake of the system, as tools-service would:

```python
import httpx
from ops_plugin_ticketdesk import plugin

from ops_plugin_sdk.testing import Fake, call

SETTINGS = {"api_url": "https://api.ticketdesk.test"}


def test_get_ticket_sends_the_number_in_its_path() -> None:
    seen: list[httpx.Request] = []

    def desk(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"number": 4182, "subject": "Printer jam", "status": "open"})

    client = Fake(httpx.Client(transport=httpx.MockTransport(desk)), "k-1")
    out = call(plugin, "get_ticket", {"number": 4182}, SETTINGS, client)
    assert seen[-1].url.path == "/tickets/4182"
    assert out["status"] == "open"
```

Then, from the ops-ai checkout:

```
uv run opsai plugin validate ../ticketdesk
uv run opsai plugin test ../ticketdesk
```

`validate` prints `OK acme.ticketdesk 0.1.0: 1 tools, 0 knowledge sources, 0 templates` and `test` prints `1 passed`.
The test runner sends the key as a bearer token whatever `connection.api_key` names, so assert the key's header on a
local stack ([Try a plugin on a local stack](#try-a-plugin-locally)), not in the test. To see it in the console, install it ([Install a plugin](plugins-install.md#install-a-plugin))
and connect it from Connected apps. Salesforce and GitHub in the plugins repository are the fuller examples: OAuth sign-in,
paging, knowledge sources and templates.

## The manifest

| Field | What it says |
|---|---|
| `id`, `title`, `version`, `sdk` | `id` is reverse-domain (`opsai.salesforce`); the part after the last dot prefixes every tool name (`salesforce_query`) |
| `connection.kinds` | Sign-in kinds the system accepts: `oauth2_auth_code`, `oauth2_client_credentials`, `oauth2_jwt_bearer`, `api_key`, `basic`, `bearer` or `none` |
| `connection.authorize_url`, `token_url`, `revoke_url`, `scopes` | The OAuth app's addresses and scopes; `{setting}` placeholders are filled from settings |
| `connection.sign_in` | Who signs in: `team` or `person` (a manifest that still lists the retired `person_or_team` reads as `person`); `person` needs a kind that holds each person's own credential (`api_key`, `basic`, `bearer` or `oauth2_auth_code`), and validate refuses it on a plugin whose kinds are only `none`, `oauth2_client_credentials` or `oauth2_jwt_bearer` |
| `connection.api_key` | For `api_key`: `{placement: header \| query, name}`, how the system takes its key; validate refuses an `api_key` plugin without it |
| `connection.from_token`, `token_hosts` | Settings read from the token answer, and the host suffixes such a value must end in |
| `connection.after_sign_in` | One lookup after sign-in that fills a setting (Salesforce's instance from UserInfo); see Headers, forms and sign-in steps |
| `connection.client_auth`, `authorize_params` | How the OAuth client is sent on the token call, and extra parameters on the sign-in address |
| `connection.health_check` | The path Test connection calls |
| `connection.labels` | The system's own words on the Connect form, by a sign-in kind's id or a field's name, such as `{password: API token}`. Without it the form says ours, such as Username and Password |
| `connection.sign_in_errors` | What a refused sign-in says, by the system's error code: `{error, description_contains?, say, who}`; see Where a team signs in |
| `connection.credential_settings` | Settings that belong to the OAuth app's registration (a Microsoft tenant, an Okta domain): the team's app credential holds them, and every account signing in with it reads them from there |
| `connection.identity` | Up to three settings whose values tell one account of the app from another (Salesforce's `instance_url`), shown under each account's name on every screen and in what the model is told. Never a secret. With none declared, the platform shows what the sign-in filled, then the account's own sign-in address, then who signed in, so every account shows something |
| `settings` | Values a team sets. `default`, `lockable` (the install can fix it for every team, `OPS_PLUGIN_LOCKED`), `from_token` or `after_sign_in` (only the sign-in sets it), and `choices` and `other` (the only values it takes; see Where a team signs in), and `asked` (which window asks for it; see Where a setting is asked) |
| `headers` | Headers on every request the plugin makes, a Python tool's too; a tool's own `headers` add to them |
| `error_when` | Where the system reports a failure inside a 200 answer (Slack's `error`); see the fields table below |
| `egress` | The hosts a tool may reach, usually a setting such as `{instance_url}` |
| `endpoint` | The base address every request template is relative to |
| `tools` | Each tool's `name`, `title`, `description`, `access` (`read` or `write`), `input`, `headers`, `amount_max`, `requires_approval`, `rate_limit_per_min` (calls a minute, 60 when left out), `shape` (how chat draws the result), `knowledge` (`list_items` or `get_item` for a knowledge source's tools), then either `request` (method, path, `query`, `body` or `form`, `paging`) and an optional Jinja `transform`, or `function` |
| `knowledge_sources` | A source's `list` and `get` tools, its optional `changes`, `deleted` and `scopes` tools, its `inputs` and `egress_from`, and its `schedule` (Knowledge sources below) |
| `templates` | Each template's `kind` (`agent`, `skill`, `workflow`, `document_type`, `case_type`, `task_type` or `guardrail`), `id`, `version`, `path` (its file, relative to the manifest), and `requires`: `tools` (names without the prefix; validate refuses one the plugin lacks) and `bind` (what a team fills in on its copy, such as `{model_alias: chat}` or `{knowledge_base: "Salesforce articles"}`). A plugin that lists templates (a pack) may leave out `connection`, `endpoint`, `egress` and `tools`: it signs in as no one (`kinds: [none]`) and reaches no host |
| `display` | What the console's App card shows: `logo` (a URL or a `data:` URI), `category`, `description` (one line) and `docs_url` (where an admin reads how to register the system's app or get its key) |

A write waits for a person's approval unless its manifest entry sets `requires_approval: false` (it runs at once); a
write that leaves it out waits, and the team's approval policies may hold more (apps.md, Approvals). A tool's `title` (at most 60
characters, such as "Find cases") is what the tools picker, the agent page and the approval cards show in place of
its operation name.

### Request templates

| Part | How it is written | Example |
|---|---|---|
| `path` | `{input}` for a path segment, URL-encoded; give the input a `pattern` so a value cannot change the path | `"/repos/{owner}/{repo}/issues/{number}"` |
| `query` | A map of parameter names to text; `{{input}}` is checked and written by its `enum` or `format` (below), and text with no `{{...}}` is sent as written | `{state: "{{state}}", per_page: "50"}` |
| `body` | One string of JSON. Each `{{input}}` is written as JSON, quotes included, so it is never put inside quotes; validate refuses one in quotes, one naming no input, and a body that is not JSON once the inputs are written in | `'{"body": {{body}}}'` sends `{"body": "Seen again on \"Leeds\"."}`; `"{{fields}}"` sends a whole object input |
| `form` | A map for a form-encoded body (Headers, forms and sign-in steps) | Slack's `chat.postMessage` |


## Package apps

A package app is a plugin whose tools run inside another app, such as a lending or life-sciences package installed in a
Salesforce org. It has no accounts of its own. Each call signs in with the chosen account of the app it runs on and
reaches that account's address. The manifest says so in `connection`:

| Field | What it does |
|---|---|
| `kinds: [none]` | Required with `runs_on`, because the package never signs in by itself |
| `runs_on` | The plugin id of the app it runs inside (`opsai.salesforce`). `endpoint`, `egress` and headers are filled in with that app's settings for the chosen account, so `{instance_url}` is the org's |
| `requires` | The objects the package installs in the app. Optional |
| `requires_check` | A path from `/`, with `{name}` for each required object, that answers 404 or 400 where the object is missing (`/services/data/v{api_version}/sobjects/{name}/describe`). Required with `requires` |

`opsai plugin validate` refuses `runs_on` with another kind, `runs_on` naming the plugin itself, `requires` without
`runs_on`, and a check path that names no object. Turning a package on for a team makes no account, and it is refused
with 400 `host_app_missing` when the install lacks the app it runs on.

| Case | What happens |
|---|---|
| A call names an account under the app it runs on (`runContext.accounts: {"plugin:opsai.salesforce": "EU org"}`) | The package's tool signs in with that account, chosen as that app's own calls choose one |
| A call names an account under the package's own app id | 404 `ACCOUNT_NOT_FOUND`, because the package has none |
| The app it runs on is off for the team, or not installed | 403 `APP_OFF_FOR_TEAM` naming that app, or `PLUGIN_DISABLED` |
| The chosen account's last Test found a required object missing | 409 `PACKAGE_MISSING` naming the account, before any request leaves the tools service |
| The account was never checked (it signed in before the package was installed) | The call runs, and its next Test records the check |

The check runs with every passing Test, which also runs after each sign-in. It reads each object's path through the
account's sign-in and saves `health.packages` on the account, by package id, with the objects missing.
`GET /v1/apps/plugin:{package}/accounts` lists the accounts of the app it runs on, each with `appId` (the key a step or
agent names it under) and `missingObjects`, so a picker can show an account as unavailable.

## Paging and queries

A listing tool says how it reaches its next page in `request.paging`, with one of five rules:

| Rule | Fields | Example |
|---|---|---|
| `link` | `next`: the answer field holding the next page's address; a key starting with `@` is one name even where it holds a dot, and an address with no host joins under the endpoint's path unless it already starts with it | Salesforce's `nextRecordsUrl`, Graph's `@odata.nextLink`, Confluence's `_links.next` |
| `link_header` | none: the next page's address is the answer's `Link` header, `rel="next"` | GitHub, GitLab |
| `token` | `next`: the answer field holding a token; `param`: the parameter it is sent back as | Salesforce UI API's `nextPageToken`, sent as `pageToken` |
| `offset` | `items`: the answer's list; `limit`: the page size; `offset_param` and `limit_param` when not `offset` and `limit` | Salesforce's `parameterizedSearch`, with `limit_param: overallLimit` |
| `page` | `limit`: the page size; `param` (default `page`) and `limit_param` (default `limit`); `start`, the first page's number (default 1); `items` when the list is not the whole answer | An API that takes `page=2&per_page=50` |

With `offset` and `page`, a page shorter than `limit` is the last. A list answer that pages is returned as
`{records: [...], next_cursor}` while there is a next page, and as the list on the last one.

An agent's call gets one page and a `next_cursor`, and asks again with the cursor alone for the next. tools-service
seals the cursor to the tenant, the connection and the tool, so a caller cannot change it or use it on another tool. A
page address is followed only as a GET to one of the plugin's hosts, carrying the connection's sign-in and nothing of
the first call. A knowledge sync reads every page, up to 200 a run, and starts the listing again from its watermark
when the system has forgotten a saved page.

A query is built from the tool's inputs in `request.query`, a map of parameter names to templates: `{{name}}` is the
input's value, checked and written in by its format. An input a query template uses must declare an `enum` or a
`format`; `opsai plugin validate` refuses one with neither, and one with only a `pattern`, which is for path segments.

| Format | Checked | Written as |
|---|---|---|
| `soql_string` | Text | Escaped so it cannot leave its quotes; the template writes the quotes (`'{{subject}}'`), and validate refuses one without them |
| `sosl_term` | Text | SOSL's reserved characters escaped, so a term cannot close `FIND {...}` and add a clause |
| `jql_string` | Text | For Jira: a backslash and a double quote escaped with a backslash; the template writes the double quotes (`text ~ "{{q}}"`) |
| `cql_string` | Text | For Confluence, escaped as `jql_string`; between double quotes |
| `kql_phrase` | Text | For Microsoft Search and SharePoint: a double quote becomes a space, since KQL has no escape inside a phrase, and a single quote is doubled, so `O'Brien` stays inside SharePoint's `querytext='"{{q}}"'`; between double quotes, where `AND`, `OR` and `author:` are read as words |
| `odata_string` | Text | For Microsoft Graph and Dynamics `$filter`: a single quote doubled; between single quotes (`name eq '{{q}}'`) |
| `salesforce_id` | 15 or 18 letters and digits | As given |
| `date-time` | A date and time, any offset | UTC, `2026-10-01T09:00:00Z` |
| `date` | A date | `2026-10-01` |

Every quoted format must sit inside one quoted string of its kind in the template; `opsai plugin validate` refuses
`{{q}}` bare, between two strings (`"a"{{q}}"b"`), after an escaped quote (`''{{q}}''`) or in a string that never closes
(`'{{q}}`). A quote of the other kind inside a string is text (`summary ~ '"' AND text ~ "{{q}}"` passes), and a
`kql_phrase` may sit inside a single-quoted literal (`querytext='"{{q}}"'`). Formats apply only in `request.query`: a
body or form sends an input as it is, so validate refuses a text format on an input no query uses. A plugin written in
Python that builds one of these queries itself calls the same function: `soql_string`, `jql_string`, `cql_string`,
`kql_phrase` or `odata_string` from `ops_plugin_sdk.formats`.

An enum's values are written as the manifest gives them, and may hold only letters, digits, space, `_`, `-` and `.`.
An array input renders its checked items joined by commas. Inputs nest as `type: object` with `properties` and
`type: array` with `items`, up to three levels and fifty items. An input with a `default` fills its place when a call
leaves it out. An input a query uses is not also sent as its own parameter. `find_cases` in the Salesforce manifest
is the worked example:

```yaml
- name: find_cases
  title: Find cases
  access: read
  input:
    status: { type: string, enum: [New, Working, Escalated, Closed] }
    since: { type: string, format: date-time, required: false, default: "1970-01-01T00:00:00Z" }
  request:
    method: GET
    path: /query
    query:
      q: >-
        SELECT Id, CaseNumber, Subject, Status FROM Case
        WHERE Status = '{{status}}' AND LastModifiedDate > {{since}} ORDER BY LastModifiedDate, Id
    paging: { rule: link, next: nextRecordsUrl }
```

## Headers, forms and sign-in steps

Eight fields cover what a system asks for beyond a path and a query. Each is data, checked by `opsai plugin validate`
and run by tools-service.

| Field | What it does | Example | What validate refuses, and why |
|---|---|---|---|
| `headers` (plugin), `tools[].headers` | Sent on each request: the plugin's first, then the tool's, then the connection's sign-in, which wins over a name they share. Fixed text or `{setting}`; a header whose setting is unset is left out | Graph's `ConsistencyLevel: eventual`, `Sforce-Query-Options: batchSize={query_batch_size}` | `Authorization`, `Proxy-Authorization`, `Cookie`, `Host` or the API key's name in any case, `{{`, or a secret setting: a header never carries a credential. Headers on a Python tool: it takes the plugin's |
| `request.form` | A form-encoded body in place of `body`; each field fixed text or `{{input}}`, a field whose input is not given left out | Slack's `chat.postMessage`, Stripe's creates | A form with `body`, a form on GET or DELETE, a field naming no input |
| `connection.authorize_params` | Added to the sign-in address; fixed text or `{setting}` | Atlassian's `audience: api.atlassian.com`, `prompt: consent` | A name the platform sets (`state`, `client_id`, `redirect_uri`, `code_challenge`, `scope`, `response_type`, `login_hint`, `resource`): tools-service drops those on every connection anyway |
| `connection.client_auth` | How the OAuth client is sent on the token call: `body`, `basic` or `private_key_jwt` | Zoom takes only `basic` | On a plugin with no OAuth kind |
| `connection.after_sign_in` | One GET with the token just issued, whose value at `read` fills `setting`. `url` is https, or a path on the sign-in host (the origin of `token_url`) | Salesforce: `{url: /services/oauth2/userinfo, read: urls.custom_domain, setting: instance_url}`; Atlassian: `read: "[0].id"` of accessible-resources | A host outside `egress`, a setting not marked `after_sign_in`, an unreadable path, no `token_hosts` |
| `tools[].amount_max` | The most the tool's `amount` input may be; a call over it, or without an amount, is refused before it leaves | A core-banking transfer | No number input named `amount`, or a paged tool |
| `error_when` | The answer path where the system reports a failure inside a 200 answer. A value there (text, `true`, an object's `message` or `code`, or a list's first item) fails the call, from a data tool and from a Python tool's `ctx.http` alike, as `UPSTREAM_ERROR` with `<App> refused the call: <code>.`; a code listed in `connection.sign_in_errors` fails as `AUTH_EXPIRED` with that entry's `say`. Nothing, `false`, an empty list or an answer that is not JSON is a success | Slack: `error_when: error` (`{ok: false, error: channel_not_found}`); a GraphQL API: `error_when: errors` | A path that does not parse, such as `errors[x` |
| `tools[].shape` | How chat draws the result: `rows` (a table; one list inside an envelope, such as a query's `records` beside `totalSize` and `done`, is read as the rows), `series`, `record` or `metric`. Left out, chat infers it, and reads such an envelope the same way | A query tool that answers `{totalSize, done, records}` | A value other than the four shapes |

Every request template also refuses a secret reference (`{{NAME}}` in capitals): tools-service resolves those from the
calling team's secrets, so one in a plugin would send the team's secret to the plugin's host. A team setting that a
header renders and that holds `{{` or a line break turns the plugin's calls off for that team, naming the setting.

The lookup follows no redirect, and fails the sign-in, storing no token, when it answers anything but 200, names no
value, names an address outside `token_hosts`, or names a plain value with anything but letters, digits, `.`, `_`, `-`
and `:`. The team admin's own sign-in sets or replaces the value; a person's own sign-in sets it only when none is held,
and one that reaches a different site is refused as "signed in to another site", so one person cannot point the team's
calls at another tenant. That rule is `settle_at_sign_in` in tools-service's `plugins/host.py`, the one place it lives.

## Team sign-in and refusals

A setting with `choices` takes only one of them, or, with `other`, a host the person types: `other.value` is the
setting's value with `{host}` where the host goes, and the host must end in one of `other.hosts`. tools-service refuses
any other value with a 400 when the app is turned on or an account is added, before any sign-in starts, so a typed
address never sends a person or a token outside the system. `GET /v1/apps/{id}` answers each setting's choices and
`other`, so the Connect window draws the question from the plugin. A choice with `test_account: true`, or a host ending
in one of `other.test_account_hosts`, starts the window's Test account switch on; the person can change it.

When the system refuses a sign-in, on the redirect back (`error`, `error_description`) or at the token exchange (the
token answer's `error`), `POST .../sign-in/complete` answers 422 `sign_in_refused` with `details: {message, who,
providerCode}` and records the refusal on the account, which then reads refused. `message` is the first
`sign_in_errors` entry whose `error` is the code and whose `description_contains`, when given, is in the description
(any case); `{app}` and `{credential}` in `say` are the app's title and the name of the app credential the account
signs in with. With no entry the platform says:

| Code | Says | Who |
|---|---|---|
| `access_denied` | `<App> access was not given. Connect again to retry.` | person |
| `invalid_client` or `incorrect_client_credentials`, at the token exchange | `The client secret for <credential> is wrong. Replace it on its Credentials page.` | admin |
| anything else | `<App> refused the sign-in: <description>` | person |

Salesforce, in the plugins repository:

```yaml
connection:
  sign_in_errors:
    - error: invalid_client
      description_contains: must be installed
      say: Your Salesforce admin needs to install Ops AI's app in your org first.
      who: admin
    - { error: OAUTH_APP_BLOCKED, say: Your Salesforce admin has blocked Ops AI's app. Ask them to allow it., who: admin }
settings:
  login_url:
    type: string
    title: Where do you sign in to Salesforce?
    default: "https://login.salesforce.com/services/oauth2"
    choices:
      - { value: "https://login.salesforce.com/services/oauth2", label: login.salesforce.com, hint: Production and developer orgs }
      - { value: "https://test.salesforce.com/services/oauth2", label: test.salesforce.com, hint: Orgs used for testing, test_account: true }
    other:
      label: Your company's address
      hint: Your Salesforce My Domain
      placeholder: acme.my.salesforce.com
      value: "https://{host}/services/oauth2"
      hosts: [.my.salesforce.com, .my.salesforce.test]
      test_account_hosts: [.sandbox.my.salesforce.com]
```

`opsai plugin validate` refuses a choice whose value is not of the setting's type, an `other` with no `hosts`, a value
without `{host}` or a suffix without its leading dot, a `sign_in_errors` entry with no `say` or no `who`, and a
`credential_settings` name that is not a setting.

## Where a setting is asked

`asked` names the one window that asks for a setting, and the console draws that window's fields from the manifest,
so no plugin needs console code:

| `asked` | Asked in | Held by |
|---|---|---|
| `config` | The auth config's New and Edit windows; Connect and Add account when the picked config leaves it unset | The auth config when it sets one, and every account on it reads that value; else each account's own. Ops AI's app sets none, so its accounts are always asked |
| `connect` | The Connect and Add account windows | The account, or the team when the sign-in addresses do not name it |
| `settings` | The app's Settings tab only | The team |
| unset | An account's own when the sign-in addresses name it, else the team's | As asked |

Each field's type comes from the setting: `type` (`string`, `number`, `integer`, `boolean`), `title` as its label,
`default`, and `choices` with `other` for a value that must be one of a list or a host under allowed suffixes. A field
with no `default` must be filled. The auth config's permissions are a field too: one box per `connection.scopes`
entry, with `required: true` ones ticked and locked.

tools-service checks every value against the same declaration when an auth config is created or edited: an unknown
setting or one outside its choices is refused with a 400 whose message names the allowed values in a sentence, and the
console builds the form's checks from the declaration (`configSchema` in `apps/console/src/lib/field-schema.ts`), so
both refuse the same values. Changing an `asked: config` value or the permissions on an auth config re-renders the
sign-in addresses of every account on it and marks each to sign in again. The Connect window shows a value the
picked config sets as "Signs in at" with a link to edit the config, and asks for one it leaves unset.

Salesforce asks where to sign in on the auth config, because one Connected App belongs to one org:

```yaml
connection:
  authorize_url: "{login_url}/authorize"
  token_url: "{login_url}/token"
  scopes:
    - { id: openid, label: "Know which account signed in", required: true }
    - { id: api, label: "Records, with the signed-in user's permissions", required: true }
settings:
  login_url:
    type: string
    title: Where do you sign in to Salesforce?
    asked: config
    default: "https://login.salesforce.com/services/oauth2"
    choices:
      - { value: "https://login.salesforce.com/services/oauth2", label: login.salesforce.com }
      - { value: "https://test.salesforce.com/services/oauth2", label: test.salesforce.com, test_account: true }
    other: { label: Your company's address, value: "https://{host}/services/oauth2", hosts: [.my.salesforce.com] }
```

`opsai plugin validate` refuses `asked` on a setting the sign-in fills (`from_token` or `after_sign_in`).

## Write a Python tool

A function receives a `Context` and its inputs as keyword arguments, and returns what the tool answers. Every
parameter after `ctx` is declared under the tool's `input`, since tools-service checks each call against the declared
inputs and refuses anything else; `opsai plugin validate` reports a parameter left out. A listing tool declares `since`
and `cursor` with `required: false`, because its first page has neither.

| `ctx` member | Use |
|---|---|
| `ctx.settings.<name>` | The team's settings, with defaults and locked values applied |
| `ctx.http.get/post/patch/request` | The only way out. It adds the connection's sign-in, and refuses a host the manifest's `egress` does not list or the workspace's allow-list does not hold (`EgressDenied`) |
| `ctx.http.download(url)` | A file, for `knowledge.carried`. A knowledge sync takes it as it arrives; on any other call it is `get`. A redirect is answered, not followed: follow it with another `download` |

Raise `BadInput` for an input the tool refuses, `NeedsReconnect` when the system rejects the sign-in, and
`RateLimited` when it asks to slow down. A list tool's `next_cursor` is sealed by tools-service before it leaves, so a
model or a caller cannot change it between pages.

A worked example, added to the Ticket desk plugin from Start a new plugin: one tool that reads a queue's tickets and
counts the open ones, which a request template cannot do. The module sits beside the manifest:

```python
# src/ops_plugin_ticketdesk/tickets.py
from typing import Any

from ops_plugin_sdk import Context, tool


@tool(access="read")
def open_tickets_summary(ctx: Context, queue: str) -> dict[str, Any]:
    tickets = ctx.http.get(f"{ctx.settings.api_url}/queues/{queue}/tickets").json()["tickets"]
    open_ = [t for t in tickets if t["status"] == "open"]
    oldest = min((t["opened_at"] for t in open_), default=None)
    return {"queue": queue, "open": len(open_), "total": len(tickets), "oldest_open": oldest}
```

The manifest names it by its full import path. A short name such as `tickets:open_tickets_summary` is refused with
`cannot import tickets`:

```yaml
  - name: open_tickets_summary
    title: Summarize a queue
    description: How many tickets in a queue are open, and the oldest one
    access: read
    input:
      queue: { type: string, pattern: "^[a-z0-9-]{1,40}$", description: "The queue, such as billing" }
    function: ops_plugin_ticketdesk.tickets:open_tickets_summary
```

Its test answers the request the way the system would, through the same `call` as a request-template tool:

```python
def test_the_summary_counts_the_open_tickets_of_a_queue() -> None:
    def desk(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/queues/billing/tickets"
        return httpx.Response(200, json={"tickets": [
            {"status": "open", "opened_at": "2026-11-01"},
            {"status": "closed", "opened_at": "2026-10-01"},
            {"status": "open", "opened_at": "2026-10-20"},
        ]})

    client = Fake(httpx.Client(transport=httpx.MockTransport(desk)), "k-1")
    out = call(plugin, "open_tickets_summary", {"queue": "billing"}, SETTINGS, client)
    assert out == {"queue": "billing", "open": 2, "total": 3, "oldest_open": "2026-10-20"}
```

`validate` then counts 2 tools, and `test` reports 2 passed.

## Knowledge sources

A knowledge source is one contract every connector follows (`KnowledgeSource` in `ops_plugin_sdk/manifest.py`).
kb-service owns the sync loop, the stored copy of each item, versions, deletes and the schedule; the plugin owns only
how to talk to its system. Every tool is a read, called through tools-service, so the system's token never leaves it.

| Role | Manifest | Answers | Required |
|---|---|---|---|
| List | `list` (`knowledge: list_items`), takes `since` and `cursor` | `{items: [{id, title, updated_at, url?, folder?, marker?}], next_cursor?, watermark?, cursor?, incomplete?}`; a last page's `cursor` is where the changes tool starts next run | Yes |
| Fetch | `get` (`get_item`), takes `id` and optionally `tag` | `{id, title, mime, encoding, content, url, folder?, metadata?, allowed?, marker?, children?}`, or `{unchanged: true}` when `tag` is still the item's version tag | Yes |
| Changes since | `changes` (`list_changes`), takes `cursor` | Items added or changed since the cursor, deleted ones as `{id, deleted: true}`, and the next `cursor` | No: without it each run lists from the watermark |
| Deleted | `deleted` (`list_deleted`) | Ids removed since a time | No: the weekly full listing finds deletes |
| Who can see | `allowed` on a fetched item | User and group ids from the system, stored per version, not yet enforced | No |
| Pickers | `scopes` (`list_scopes`), takes `query`, and `parent` for what one picked scope holds, and `cursor` | `{scopes: [{id, title, kind, parent?, detail?}], next_cursor?}`: sites by name, a site's libraries, spaces. An input naming `picker: <kind>` is filled from the scopes of that kind in Add source, through kb-service's `POST /v1/sources/scopes` | No |
| Preview | `preview` (`preview`), takes `source` | What a source with these settings would take in, before anything is stored: `{found, will_fetch, pages: [{id, outcome, will_fetch}], capped, suggestion?}` | No |

`inputs` describes what a source of this kind is set up with (start addresses, sites, spaces); kb-service checks a
source's values against them (400 `invalid_source_values`) and sends them to each of its tools as the `source` input,
which every such tool declares. `egress_from` names an input holding addresses: on a sync's calls (a service holding
`knowledge:run`) the tool may ask for their hosts beside the plugin's own `egress`, and no agent's or person's call
reaches them. Unlike the plugin's own hosts, these are never exempt from the account's egress list: a new host waits
for an admin's approval under the account's new-hosts policy, as any new outside address does. Adding the source asks
(`POST /v1/knowledge-sources/hosts`, as the person adding it), the source shows `waitingHosts`, its syncs and preview
answer 409 `host_waiting`, and the schedule syncs it once the host is listed. The plugin SDK's test harness treats the
source's hosts as listed.

A tool that a knowledge source names and that takes the `source` input only loads knowledge, whether the input is
required or not (`ops_plugin_sdk.knowledge.loads_knowledge`; no field in the manifest says so). It is made for a
sync, a preview, a picker or a watched folder, and runs for those while the app is on. Nobody is offered it: not for an
agent or the assistant, not in the workflow editor, not on the team's MCP address, and the app's page does not list or
count it. A workflow step or an outside caller that names one still runs it, with the rights they have. An agent or a
skill that names one can be saved, and a template that needs one can be installed, but the agent is not handed the
tool. A skill from such a template can be added only to an agent that already names the tool. A workflow that names one can
be sent to publish only while the app is on and the tool is not taken out
([how to add it back](apps-setup.md#add-a-loading-tool-back)). To let agents use the same system, give the
plugin a tool that takes its own inputs: Salesforce's `list_articles` and `get_article`
are named by a source, take no `source`, and stay tools for agents.

A list item may carry `content` and `mime` when listing had to read it anyway (a crawl following links); kb-service then
does not fetch it again. A listed item with `skipped: "<reason>"` is not taken in, and an indexed copy leaves search
with the reason in the run's log. An item skipped for its size also carries `skipped_code: "TOO_LARGE"`: a watched
folder records it as a failed file with its size, while an item a rule leaves out (no code) is not a failure. `lists_whole: true` says every listing names every item, so each run finds what
left the source; `fetch_at_once` (1 to 16, 4) is how many items kb-service fetches from the source at once; `complete_list_days` (1 to 30, 7) is how often a sync lists the whole source to find what was deleted there, so an app that does not report deletes says 1 and a deleted page is gone within a day; `site:
true` says the items are one website's pages, so a source starts with a website's cleaning; `files: true` says the
items are files with bytes (documents, not pages or records), so Files › Watch a folder offers the source and keeps each
item as an entry with a version per change (the SharePoint app sets it).

A listing that could not see everything says why in `incomplete`, for example "/sitemap.xml answered 503." The run
then ends as partial with that reason and removes nothing, because an item it does not name may still be there.

A preview may offer other values for the source in `suggestion: {message, values}`. The person sees the message with a
button that puts the values in the form. Nothing changes until they press it: the website app offers a site's new
address this way.

A Python tool may set its own `If-None-Match`, `If-Modified-Since`, `Accept` and `Accept-Language` on a request
(`ctx.http.get(url, headers=...)`); any other header is refused. `Response.content` holds the body's bytes for an
answer that is not text, and a function raises `NotFound` (NOT_FOUND) for an item gone at its source. The answer to one request is read as it streams in and refused past 25 MB with `RESPONSE_TOO_LARGE` (`TooLarge` in the SDK); redirects are not followed for a tool, which follows them itself (the website plugin follows up to five on its own site).

A source with large files fetches each with `ctx.http.download(url)` and returns `**knowledge.carried(response,
size=size)` among the item's fields, `size` being the bytes the system lists for the file. A file carried whole comes
back as `encoding` and `content`; one a sync takes as it arrives comes back as `encoding: "stream"` and `size`, and its
bytes follow without being held in memory. When they do not match `size` the sync keeps the earlier copy and names the
file. List `size` on each item and child too, so a sync can refuse a file over its limit before it is downloaded. A
plugin that returns `content` keeps working, up to 25 MB. In a plugin that declares `error_when`, a download is checked
too: an answer that names 25 MB or less, or names no size and says it is JSON, is read whole first, and one that holds
an error fails the call instead of becoming the file.

SharePoint and OneDrive (`plugins/sharepoint`) and Confluence Cloud and Data Center (`plugins/confluence`) are on the
same contract, pinned in `deploy/plugins.json`. SharePoint lists picked sites' document libraries (or picked libraries)
through Microsoft Graph, finds changes and deletes with one delta token per library, stores each file's permissions as
`allowed`, and picks sites then libraries; Confluence lists picked spaces' pages (and their attachments when
`attachments` is on), finds changes with CQL `lastmodified` and picks spaces. Both pass `knowledge_contract` against a
fake of their system in their own tests, and kb-service's `tests/test_connector_plugins.py` syncs each through its one
sync path; neither has been run against a real tenant or site.

The Website plugin (`plugins/web` in the plugins repository, pinned in `deploy/plugins.json`) is the first source on
this contract: a site's pages from its sitemaps and links, robots.txt obeyed, one request a second, a conditional
fetch per changed page, and a preview that flags pages showing their text only with JavaScript. It ships as part of the
product: it is on for every team, has no switch and is in no list of apps. A plugin you install keeps its switch, even
when it says `site: true`.

kb-service keeps each fetched item as a `knowledge_snapshot` file before reading it, fetches only items whose marker
moved, sends back the version tag it holds so an unchanged item costs no transfer, saves its place after every page,
resumes after a rate limit, and pauses the source when the connection needs signing in again. A source can only use a
connection the team signs in to as a team, since a scheduled sync has no person behind it; a plugin with no sign-in
needs no connection.

`ops_plugin_sdk.testing.knowledge_contract(plugin, source, fake, settings=, values=, change=, delete=)` checks a
plugin against its fake system: it finds places through the scopes tool (when the source has one), lists every item
page by page, fetches one, checks a matching tag answers `unchanged`, finds a
change through the changes tool (or the watermark) and a delete through the deleted tool (or a full listing). It
returns the problems found; a plugin's own tests assert it returns none.

## Check and test a plugin

Clone the plugins repository beside ops-ai once, then run both from the ops-ai checkout:

```
git clone https://github.com/chanl-ai/ops-ai-plugins.git ../ops-ai-plugins
uv run opsai plugin validate ../ops-ai-plugins/plugins/salesforce
uv run opsai plugin test ../ops-ai-plugins/plugins/salesforce
```

`validate` prints `OK <id> <version>: N tools, N knowledge sources, N templates`, or each problem with its field. It
refuses, among others, an unknown sign-in kind, a write used as a knowledge tool, a template that needs a tool the
plugin lacks, and a Python tool whose `access` disagrees with its manifest entry. `test` runs the plugin's own pytest
suite with the plugin's `src/` on the path, so a plugin in its own repository needs no install to be tested. A test
calls a tool as tools-service would with `ops_plugin_sdk.testing.call(plugin, tool, args, settings,
Fake(client, token))`, where `client` is an `httpx.Client` bound to a fake of the system, usually through
`httpx.MockTransport(handler)` with a handler that answers like the system (`tests/test_tools.py` in Salesforce,
`tests/fake_github.py` in GitHub).

`testing.call` builds the request with the same kit functions tools-service uses: each input left out as its
`default`, the plugin's and the tool's `headers` (a header naming an unset setting left out), then the bearer token,
which wins a name they share. A paged tool answers one page and a `next_cursor` that is the page state as plain JSON,
which a test passes back as `{"cursor": ...}`.

## Try a plugin locally

A local stack calls a plugin's system the way it calls any outside system: over https on port 443, to a host on the
workspace's egress list. To point it at a fake of the system instead, serve the fake over https on this machine's
private address (not 127.0.0.1) with a certificate for the system's host names, then tell tools-service where those
names are and to trust that certificate. GitHub's `tests/fake_github.py` does the serving and prints what to set.

| Step | How |
|---|---|
| 1. Start the stack with the fakes | `make up DEMO_MODEL=fake` |
| 2. Install the plugin | `uv run opsai plugin install <plugin folder>`, then `make restart SVC=tools` and `make restart SVC=kb` |
| 3. Serve the fake | `uv run --directory services/tools-service python <plugin>/tests/fake_github.py --dir .run/fake-github`; it prints its address, certificate and host map |
| 4. Point tools-service at it | In `.env`, set `OPS_EGRESS_EXTRA_CA=<certificate>` and add the fake's names to `OPS_EGRESS_RESOLVE`, for example `'{"github.test":"<address>","api.github.test":"<address>"}'`, then `make restart SVC=tools`. The stack bundles that certificate with the fake bank's and merges the map with its own; the map is used in development only |
| 5. Allow the hosts | As a Security admin, Settings › Govern › Security › Egress: Add host for each name, and Add range for `<address>/32` |
| 6. Turn it on and connect | [Turn a plugin on](plugins-install.md#turn-a-plugin-on), then the App's Connect window ([Apps](apps.md#turn-an-app-on)) with the fake's client id and secret, and the system's settings pointed at the fake's names |

A person's browser opens the sign-in page at the fake's name too, which no DNS answers. In a browser test, route that
host to the fake's address, as `scripts/demo-salesforce/walk.mjs` does with `context.route`; by hand, add the names to
`/etc/hosts` with the fake's address and accept its certificate once.

To have an agent call a plugin's tool in chat on the fake model, grant the tool to the agent and send
`call <tool> {json}`, such as `call github_list_issues {"owner": "acme-logistics", "repo": "dispatch-api"}`: the fake
calls that tool with that JSON object as its input, then replies with the gist of the result (models.md, The test model). No real
model is needed.

## Proof

Use cases uc-564 and uc-581 run all of this against a fake Salesforce on main: `make usecase-test UC=uc-564` and
`make usecase-test UC=uc-581`, then `make usecase-report UC=<id>` for their stories. uc-581 runs the seven query tools,
paging, the checks on query values, the sync's restart and the tools picker's titles. uc-588
(`make usecase-test UC=uc-588`) turns on one test plugin per sign-in kind from `services/tools-service/tests/plugin_kinds`
against `docs/usecases/lib/fake_multi_auth.py`, a person's own sign-in from chat, each person's own API key (steps
20-22), and a client certificate;
`docs/usecases/tools-service/scripts/evidence-uc-588-stripe.py` runs the bearer kind against Stripe in test mode.
uc-583 (`make usecase-test UC=uc-583`) turns on Entra, Google and DocuSign style plugins from
`services/tools-service/tests/plugin_signed` against `docs/usecases/lib/fake_token_endpoint.py`, which checks each
assertion as Entra does. uc-584 (`make usecase-test UC=uc-584`) runs the six fields of Headers, forms and sign-in steps
from `services/tools-service/tests/plugin_fields` against `fake_multi_auth.py`, and Salesforce's UserInfo lookup against
the fake Salesforce; `docs/usecases/tools-service/scripts/evidence-uc-584-stripe.py` sends a header, a form and an amount
limit to Stripe in test mode.

## Not built yet

| Gap | Today |
|---|---|
| A console page for the install's plugins and locked settings | Install config only (`OPS_PLUGINS_DIR`, `OPS_PLUGIN_LOCKED`); the team's switch and sign-in are the App's Connect window |
| An end-to-end use case in a plugin's own repository | A plugin repository has `opsai plugin test`; end-to-end proof is ops-ai's use cases above, or a walk through [Try a plugin on a local stack](#try-a-plugin-locally) |
| Per-person access lists | Stored on the binding, not enforced |
| Plugins running out of process | Python tools run inside tools-service |
| Inbound webhooks a plugin declares | Designed; not built yet |
| One rate window per connection, Retry-After, and recorded fakes with standard cases | Planned |
