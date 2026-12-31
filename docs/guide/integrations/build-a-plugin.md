# Build a plugin

Status: current.

If your team uses a system that has no app in the catalog, such as a ticket desk, a plugin adds it once for everyone. No agent then needs its own copy of the request details or its own key. This page shows how to build a plugin and install it.

A plugin is one package that says how a team signs in, which tools agents may call and what knowledge a knowledge base can take from it. Most plugins are a single manifest file with no code, because each tool is a request template that the gateway runs.

<!-- site: compare caption="A tool on a custom app, and a plugin" -->
- **Tool on a custom app**: Built on **Add custom app** for your own team.
  - **Who can use it**: Only your team
  - **Made of**: A tool you build in the console
- **Plugin**: Installed once for the whole install.
  - **Who can use it**: Every team, once its admin turns the app on
  - **Made of**: One manifest, usually with no code

## Build and install

<!-- site: steps -->
1. **Write the manifest.** It names the sign-in, the settings, the hosts the plugin may reach and the tools.
2. **Check and test it.** `validate` reads the manifest offline, and `test` runs your tests against a fake of the system.
3. **Install it.** `install` copies the plugin into your install's plugins folder.
4. **Turn the app on.** After a restart, the app shows in **Data Gateway › Connected apps** for every team, and a team admin turns it
   on like any other app.

## Plugin files

This plugin signs in with an API key and has one read tool.

```
ticketdesk/
  pyproject.toml
  src/ops_plugin_ticketdesk/__init__.py
  src/ops_plugin_ticketdesk/plugin.yaml
  tests/test_tools.py
```

The manifest describes everything the plugin does. It lives in `src/ops_plugin_ticketdesk/plugin.yaml`:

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

The package file names the entry point that Ops AI uses to find the plugin, and the module loads the manifest beside it.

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

```python
from ops_plugin_sdk import Plugin

plugin = Plugin.beside(__file__)
```

`tests/test_tools.py` calls each tool against a fake of the system. Copy the worked test for this plugin from [Building a plugin](../plugins.md), because `test` has nothing to run without it.

## Run the plugin commands

The plugin commands come from the plugin kit, a separate package installed beside the command line with `ops-ai[plugin]`.
From a checkout of Ops AI, run them with `uv run`, as below. Without the kit, `opsai plugin` stops with an install hint.

```bash
uv run opsai plugin validate ./ticketdesk
uv run opsai plugin test ./ticketdesk
uv run opsai plugin install ./ticketdesk --into <your plugins folder>
```

Expected output from `validate` and `test`:

```text
OK acme.ticketdesk 0.1.0: 1 tools, 0 knowledge sources, 0 templates
1 passed
```

`install` validates the plugin again and copies it into the install's plugins folder. A plugin that fails validation is not copied. Unless you pass `--into`, `install` copies into `./plugins`. To take a plugin out again, run `opsai plugin remove <id>`.

Restart tools-service and kb-service after installing. The app then shows in **Data Gateway › Connected apps** for every team, and a team admin turns it on like any other app. [Install and turn on a plugin](../plugins-install.md) shows how an operator installs plugins on Compose and Kubernetes,.

## Offer knowledge

A knowledge base can read from your plugin once it has a tool that lists items and a tool that fetches one. Ops AI runs the schedule, retries, saved copies, versions and deletes, and it cleans, splits and searches the text. The plugin only talks to its system.

Add these two tools under `tools`. `list_articles` answers each item's id, title and time of change. Its last page also gives a `watermark`, the time that the next sync starts from.

```yaml
  - name: list_articles
    title: List help articles
    description: Help articles changed since a time, a page at a time
    access: read
    knowledge: list_items
    input:
      since: { type: string, required: false, default: "1970-01-01T00:00:00Z", description: "Only articles changed after this time" }
      cursor: { type: string, required: false, description: "The page after the one that gave it" }
    request:
      method: GET
      path: /articles
      paging: { rule: link, next: next }
    transform: >-
      {%- set items = [] -%}
      {%- for a in data.articles -%}
      {%- set _ = items.append({"id": a.id, "title": a.title, "updated_at": a.updated_at, "url": a.url}) -%}
      {%- endfor -%}
      {%- if data.done and items -%}{{ {"items": items, "watermark": items[-1].updated_at} | tojson }}
      {%- else -%}{{ {"items": items} | tojson }}{%- endif -%}
  - name: get_article
    title: Get a help article
    description: One help article with its text
    access: read
    knowledge: get_item
    input:
      id: { type: string, description: "The article id" }
    request:
      method: GET
      path: "/articles/{id}"
    transform: >-
      {{ {"id": data.id, "title": data.title, "updated_at": data.updated_at, "url": data.url,
          "mime": "text/html", "encoding": "text", "content": data.html} | tojson }}
```

Then name the two tools as a source. `complete_list_days: 1` lists everything once a day, which finds articles deleted from a system that does not report deletes.

```yaml
knowledge_sources:
  - name: articles
    title: Help articles
    list: list_articles
    get: get_article
    complete_list_days: 1
    schedule: { kind: daily, time: "02:00" }
```

`knowledge_contract` checks that a sync can page through the list, fetch an item, find a change and notice a delete. Save this as `tests/test_articles.py`:

```python
import httpx
from ops_plugin_ticketdesk import plugin

from ops_plugin_sdk.testing import Fake, knowledge_contract

SETTINGS = {"api_url": "https://api.ticketdesk.test"}


def test_help_articles_can_be_read_into_a_knowledge_base() -> None:
    held = {
        n: {"id": n, "title": f"Article {n}", "updated_at": f"2026-10-0{n}T09:00:00Z",
            "url": f"https://help.test/{n}", "html": "<p>Restart it.</p>"}
        for n in ("1", "2", "3")
    }

    def desk(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/articles":
            return httpx.Response(200, json=held[request.url.path.rsplit("/", 1)[1]])
        since, after = request.url.params.get("since", ""), int(request.url.params.get("after", 0))
        rows = sorted((a for a in held.values() if a["updated_at"] > since), key=lambda a: a["updated_at"])
        page, done = rows[after : after + 2], after + 2 >= len(rows)
        more = {} if done else {"next": f"/articles?since={since}&after={after + 2}"}
        return httpx.Response(200, json={"articles": page, "done": done, **more})

    def change() -> str:
        held["1"]["updated_at"] = "2026-10-09T09:00:00Z"
        return "1"

    def delete() -> str:
        del held["2"]
        return "2"

    client = Fake(httpx.Client(transport=httpx.MockTransport(desk)), "k-1")
    assert knowledge_contract(plugin, "articles", client, settings=SETTINGS, change=change, delete=delete) == []
```

`validate` now prints `3 tools, 1 knowledge sources`. After the plugin is installed and its app is turned on, a person adds it from a knowledge base with **Add data source › Connect an app**.

Write Python instead of a request when the system needs several calls for one page, as Zendesk and Confluence do. The [manifest reference](../plugins.md#knowledge-sources) lists the optional tools: changes since a time, deleted items, pickers and a preview.

## Manifest fields

| Part | What it says |
|---|---|
| Connection | The sign-in kinds it accepts, whose account calls use (team, person or both), and a health check path. See [Sign in with a key or password](sign-in-keys.md), [OAuth](sign-in-oauth.md) and [a certificate](sign-in-certificates.md) |
| Settings | Values that a team fills in, such as an API address. An install can fix a setting for every team |
| Egress | The hosts the plugin's calls may reach, declared here or listed by a Security admin. No other host is reachable, and private and metadata addresses stay refused |
| Tools | Each tool's inputs, whether it reads or writes, and its request. Paging and shaping the answer are data too |
| Knowledge sources | Listing and reading tools that a knowledge base syncs from, with a schedule |
| Templates | Agents, skills and workflows that a team can add as its own copies |

You need Python only where a manifest cannot say what a tool does, such as several requests in a row or a binary answer. The [full manifest reference](../plugins.md) lists every field.

## Not supported yet

- Python tools cannot run in a separate process yet. They run inside the tools service.
- A plugin cannot declare inbound webhooks yet. This is planned.
- The console has no page for an install's plugins or its locked settings, because they are set in the install config.

## Next

<!-- site: cards -->
- [Plugin manifest reference](../plugins.md): Every field, paging, sign-in steps and updates.
- [Integrations](overview.md): The apps that Ops AI ships with, as worked examples.
