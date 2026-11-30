# Install a plugin

Status: current.

If your teams want an app that Ops AI does not ship with, such as a CRM or a document service, and someone has written
a plugin for it, this page shows how to install it and turn it on. A plugin reaches a team in two steps, shown below.
This page covers both steps, for the console and for a script, and how an installed plugin is updated. Writing a plugin
is covered in [Building a plugin](plugins.md).

## Install a plugin

<!-- site: sequence caption="From a plugin folder to a team signed in: the person who runs Ops AI installs once, and each team turns it on" -->
1. **Platform admin → Plugins folder**: Installs the plugin once for the whole install
2. **Platform admin → Tools service**: Restarts the tools and kb services, which load every plugin that passes validation
3. **Tools service → Team admin**: Offers the app to every team
4. **Team admin → Tools service**: Turns the app on and sets its settings
5. **Team admin → Tools service**: Signs in, and the account is kept for the team

You can make a plugin available to an install in three ways:

| How | When to use it |
|---|---|
| Put its folder in the install's plugins folder (`plugins/` in the repository, `OPS_PLUGINS_DIR` in Docker and Kubernetes) | Every plugin that an install runs, whether it is built in or brought by a customer |
| Add it to the environment the tools service runs in (`uv add`) | A packaged plugin on a developer's stack |
| List its folder in `OPS_PLUGIN_PATHS` (a JSON list) | A plugin under development, without copying it |

If the same plugin turns up in two places, such as a copy in the plugins folder and a checkout in `OPS_PLUGIN_PATHS`,
Ops AI loads neither of them. The `plugin_failed` entry in the start-up log names both places, so you can see which
copy to remove, and a stale copy can never run in place of your checkout.

The command line does the copying for you:

```
uv run opsai plugin install ../ops-ai-plugins/plugins/salesforce
uv run opsai plugin remove opsai.salesforce
```

`opsai plugin install <folder>` validates the plugin first, and copies its package folder into the plugins folder only if
it passes, replacing any earlier copy whole. Add `--into` to copy into a folder other than `./plugins`.
`opsai plugin remove <id>` deletes a plugin. After either command, restart the tools and kb services so they pick up the
change.

Compose mounts the checkout's `plugins/` read-only at `/plugins` in the tools and kb containers. Set
`OPS_PLUGINS_HOST_DIR` to mount another host folder instead. For a Compose install, run `opsai plugin install --into
<that folder>` and restart both services. Nothing else is needed.

The tools and kb services load every plugin when they start. A plugin that fails validation is left out and logged at
start as `plugin_failed` with its error, and every other plugin still loads.

If you maintain Ops AI and cut releases, [Plugins in the image](../deploy/release.md#plugins-in-the-image) shows how a release image carries pinned plugins and how to keep a developer's machine on the same list.

## Turn a plugin on

Until you install a plugin, there is nothing to turn on. The plugin routes answer 404, and the kb service refuses a plugin
source with `tools_unavailable`. Once a plugin loads, every team is offered it. The platform admin decides which plugins
are installed, and withdraws one by taking it out of the plugins folder.

Each team turns the app on in the console, in the app's Connect window, where it also sets its settings and signs in
([Apps](apps.md#turn-an-app-on)). The calls below do the same steps from a script.

Every team that does not bring its own OAuth app uses Ops AI's own app for the plugin, and that app comes only from the
install config. Register the app once with the vendor, then set its client in the deploy's secret store:
`OPS_PLUGIN_CLIENTS='{"opsai.salesforce": {"id": "<client id>", "secret": "<client secret>"}}'`. The tools service reads
it at start and never writes the secret to the database, and no route sets or shows it. If a team brings its own OAuth app, Ops AI stores it once for that team, and every account that signs in through it uses that one copy.

| Who | Call | What it does |
|---|---|---|
| Platform admin | Install config `OPS_PLUGIN_LOCKED='{"opsai.salesforce": {"api_version": "61.0"}}'`, then restart the tools service | Fixes a lockable setting for every team. Taking the plugin out of the plugins folder stops every team's calls, which then read "isn't installed on this system" |
| Team admin (`connections.manage`) | tools service `PUT /v1/apps/plugin:opsai.salesforce/team` with `{enabled, settings, signIn, kind, credentials, clientId, clientSecret}` | Turns the app on for the team and makes the team's complete default account in one call, for its sign-in kind (see [Accounts and sign-in kinds](apps-setup.md#accounts-and-sign-in-kinds)). Turning it off again keeps the account and settings |
| Team admin | `POST /v1/apps/plugin:opsai.salesforce/accounts` with `{name, sandbox: true, ...}` and the same sign-in fields | Adds a sandbox account, such as a Salesforce sandbox org. Test runs use it and live runs never do. Its sign-in address and the instance its sign-in names are its own |
| Security | Nothing to list for the plugin's own hosts | The hosts in the manifest's `egress` (filled in with the team's settings) are reached by that plugin's sign-in, token, test and tool requests without being listed. No other call reaches them unlisted. Private, loopback, link-local and metadata addresses stay refused |
| Team admin | `POST /v1/apps/plugin:opsai.salesforce/accounts/{id}/sign-in`, then `POST /v1/sign-ins/complete` | Signs the team in. Settings marked `from_token` are read from the token answer here and kept on that account |

A plugin that signs in with a key, a password, a token or a signed assertion keeps the credential on the team's account.
[Accounts and sign-in kinds](apps-setup.md#accounts-and-sign-in-kinds) lists each kind and its fields, who signs in, and how a
team keeps several accounts of one app. A plugin whose tools run inside another app is described in
[Package apps](plugins.md#package-apps).

After that, builders grant the plugin's tools to agents like any other tool, and a knowledge base adds a source with
`POST /v1/sources` and `{type: "tool", config: {plugin: "opsai.salesforce", source: "articles"}}`. Nobody can edit,
publish or delete the plugin's tool module, and a new plugin version replaces it.

## Update an installed plugin

Updating is behind the `plugin_updates` install flag (`OPS_FLAGS`), which is off by default. While it is off, a plugin's
tools are written once and every team calls the installed manifest. When it is on, each team runs the plugin version it
took:

| What | How |
|---|---|
| The team's version | Its binding records the version, a digest of the tool declarations (the plugin-wide headers and each tool's manifest entry) and the declarations themselves. A team takes the installed version when it turns the plugin on |
| An upgrade | The operator installs the new package and restarts the tools service. The account's tool row follows it, keeping each tool's id and keeping a dropped tool as a switched-off row. Nothing changes for a team until it takes the update |
| Calls and lists | They are built from the team's version. A changed tool keeps its request and inputs, a dropped one still answers and stays listed, and a new one is neither listed nor callable. A Python tool always runs the installed package's function |
| The review | `GET /v1/apps/plugin:{id}/update` shows both versions, and each new, changed and removed tool with its inputs added, removed and changed. `GET /v1/tool-uses?tools=` on the agents service names the team's agents and workflows that use each one |
| Taking it | `POST /v1/apps/plugin:{id}/update` with the installed digest that the review was read at. If another upgrade has happened since, it answers 409 `update_changed`. Keeping the current version is not taking the update |

The sign-in (addresses, scopes and the lookup after sign-in), the endpoint and the egress hosts are not versioned per
team. They are always the installed version's.
