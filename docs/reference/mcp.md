# MCP

Status: current.

Your team uses Claude, Cursor or ChatGPT every day, and each person wants it to look up a loan, a policy or a case in
your own systems. Handing an assistant a password or an API key for every system is the shortcut many teams take, and it
leaves nobody able to say what the assistant did. Ops AI serves your team's tools at one MCP address instead. The
assistant holds no credentials, and every call it makes goes through the same tool gateway as an agent's call, so it
meets the same permissions, approvals, limits, masking and records.

## Connect an assistant to your team's tools

<!-- site: steps -->
1. **Ask the operator to turn MCP on.** The address is off until the install's feature flags include `mcp_gateway`.
2. **Copy your team's address.** The console shows it under Channels › MCP.
3. **Add it to the assistant, with a key.** A team admin creates the key in the console under Settings › Team › API keys with the `read` scope. MCP clients send it as `Authorization: Bearer ok_...`, which the platform accepts for a key as well as the `X-Api-Key` header that other routes use. Any client that takes a JSON configuration uses the address and the key:

   ```json
   {
     "mcpServers": {
       "ops-ai-claims": {
         "url": "https://ops.example.com/api/tools/mcp/team_claims",
         "headers": { "Authorization": "Bearer ok_..." }
       }
     }
   }
   ```

4. **Or sign in instead of using a key.** Leave the header out, and the assistant opens a browser. You sign in to Ops AI and allow the connection on a consent page. The connection then lasts 8 hours by default, and you sign in again after that.

With a key in the header, the assistant connects at once. When it works, the assistant lists your team's read tools and
the team's published skills as prompts, and you can see each call it makes in the tool call log, marked as coming over
MCP with the assistant's name.

If the operator has not turned MCP on, the address answers that MCP is off for this install and names the setting to add.

## What an assistant can do on the address

A write never runs on the assistant's word alone. It waits for a person, and the call is recorded either way.

<!-- site: sequence caption="A write from an assistant waits for a person's approval, then runs through the tool gateway and is logged" -->
1. **Assistant → Tool gateway**: Calls a write tool at the team address
2. **Tool gateway → Person**: Holds the call and asks for approval, whatever the team's approval settings
3. **Person → Tool gateway**: Approves the call
4. **Tool gateway → Your system**: Makes the call as a test run, using the app's test account when the team has one
5. **Tool gateway → Assistant**: Returns the result
   - The call is in the tool call log, marked as coming over MCP with the assistant's name.

| Part | Behaviour |
|---|---|
| Team address | `/api/tools/mcp/<team>` lists the team's read tools the caller may use, the team's published skills as prompts, and four tools for the workspace itself: `list_templates`, `install_template`, `draft_agent` and `invite_people` |
| MCP links | `/api/tools/mcp/<team>/<link>` serves a chosen set of the team's tools and published workflows, made on Channels › MCP. Any other tool is refused; a paused link answers that it is paused; each call is recorded with the link |
| Who the call is for | The person who signed in, or the API key's team, with their own permissions. The address's team must be theirs |
| Test runs | Every call is a test run: it uses an app's test account when the team has one |
| Writes | `install_template` and `draft_agent` only make a draft, so they do not wait. The draft still needs its publish review. Every other write waits for approval, as drawn above |
| Rate limit | The gateway counts calls per workspace and operation each minute, and also counts each person or API key on its own: 30 calls a minute to one operation by default, set with `OPS_TOOLS_RATE_PER_CALLER_PER_MIN`. A caller who reaches their own limit does not use up the count the team shares, and the refusal says it was the caller's own limit. The platform tools have their own windows |

## Give a script access to one link

A key for the whole team opens the whole team address. When a script or a system with no person behind it needs one
link's tools, make the key from that link's Keys tab. Such a key reads only and opens that link alone. On the team address
or on another link it is refused with `key_target`, so a leaked script key reaches the tools of one link and no others.
The [HTTP API](http-api.md) page describes keys and scopes.

## Settings

| Setting | What it does | Default | Who changes it |
|---|---|---|---|
| MCP address on this install | Serves the MCP addresses. While off, an address answers that MCP is off for this install | Off | The operator, with `mcp_gateway` in the install's feature flags (`OPS_FLAGS`) |
| Assistant connection length | How long an assistant stays connected before the person signs in again | 8 hours, at most 30 days | A Security admin, in Governance › Policies (`mcpConnectionHours`) |
| Connected assistants | See and disconnect the assistants you allowed | | Each person, in My security. The page appears only when the install turns on `sample_settings` |

## Limits

- Agents over MCP are planned. Today an assistant reaches a team's tools, its skills and, through a link, its workflows.
- The team address lists read tools only. A write is reached through a link or by name, and waits for a person.

## Next

<!-- site: cards -->
- **[Egress and connections](../security/egress-and-connections.md)**: The gateway every MCP call goes through.
- **[Access, approvals and audit](../security/access-approvals-and-audit.md)**: How a held write is approved.
- **[HTTP API](http-api.md)**: API keys and the routes behind MCP links.
