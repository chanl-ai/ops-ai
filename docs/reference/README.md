# Reference

Status: current.

You know what you want Ops AI to do: start a workflow from a nightly job, decide a task from a script, or let an
assistant reach your team's tools. This tab holds the exact shape of each call. Every surface reaches the same API under
the same permissions. Choose by where your code runs, because each one can do the same things.

## Pick the way in

| You are | Use |
|---|---|
| Writing a service or script in Python or TypeScript | The SDK, which handles paging, retries and errors |
| Calling from another language, or from a system that only speaks HTTP | The HTTP API |
| Automating from a shell or a CI job | The `opsai` command line |
| Giving an AI assistant your team's tools | MCP |

## Your options

<!-- site: cards -->
1. **[HTTP API](http-api.md)**: Sign-in headers, list paging, errors and where each area's routes live.
2. **[Python SDK](../sdk/python.md)**: Start workflows, decide their tasks and manage a team from Python.
3. **[TypeScript SDK](../sdk/typescript.md)**: The same client for Node and the browser.
4. **[The opsai command line](cli.md)**: Every area of the product from a terminal, for scripts and CI.
5. **[MCP](mcp.md)**: A team's tools in Claude, Cursor or ChatGPT, through the same gateway as an agent.

## List your team's agents from a shell

Create an API key in the console under Settings › Team › API keys. The address `ops.example.com` below is a placeholder
for your install, and `team_claims` stands for your team's id. If this prints your agents, every other call in this tab
works the same way.

```bash
export OPS_API_KEY=ok_...   # the key you created
export OPS_TEAM=team_claims
curl "https://ops.example.com/api/agents/v1/agents?pageSize=2" \
  -H "X-Api-Key: $OPS_API_KEY" -H "X-Team-Id: $OPS_TEAM"
```

## Keep a hand-written script working across 1.0.0

Scripts that call routes by hand break on the changes the 1.0.0 release made. Lists answer 50 rows at most, and request
bodies refuse fields a route does not declare. Every refusal also carries one error format. The SDKs absorb those
changes, and direct HTTP callers have to handle them.

## What is not built yet

Agents over MCP are planned, and so are the public package indexes for the SDKs. Everything else on this tab is built.

## Next

<!-- site: cards -->
- **[Quickstart](../guide/quickstart.md)**: Run Ops AI and your first workflow before reaching for the reference.
- **[Upgrading](../sdk/upgrading.md)**: What to do for each release, and how to move the SDKs to 1.0.0.
- **[Changelog](../sdk/changelog.md)**: What each release added, and the 1.0.0 changes for callers route by route.
