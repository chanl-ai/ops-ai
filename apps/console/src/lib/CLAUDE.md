# Console helpers in src/lib: working rules

Status: current.

Rules for the helpers every page shares. The folder-wide rules are in [the console guide](../../CLAUDE.md); the rules for the whole repo are in [Working in one folder](../../../../CLAUDE.md#working-in-one-folder). The standards for this code are in [console, SDKs and CLI](../../../../docs/architecture/standards/console-and-sdk.md) and the [engineering standards](../../../../docs/architecture/engineering-standards.md); a review cites the rule id.

## Known traps

- A mutation that invalidates the `agent` prefix while the publish dialog is open => the dialog's `publish-check` and `publish-preview` refetch and the service answers 422 for the version just published; use `invalidateAfterPublish` (`apps/console/src/lib/publish-refetch.ts`)
- A page that counts or gates Delete on `agent.usedIn` => the list holds the agent's own wrapper workflow after its first publish; use `workflowsRunning(agent)` (`apps/console/src/lib/agent-use.ts`)
- A chat tool line for a call to another agent drawn from both `toolCalls` and `turn.helpers` => two lines for one call; draw calls through `callsToDraw`, helper lines through `helpersToDraw` and name the line with `askedLabel` (`apps/console/src/lib/tool-calls.ts`); the helper frame says finished for a failed or waiting call too, so those keep their own card
- A call to a service with `identityHeaders()` or a bare `fetch` => the token can have lapsed (the refresh timer runs late in a background tab or after sleep) and the browser logs a red 401 although a retry would work; go through `fetchWithIdentity`, or `freshIdentityHeaders` for a direct upload (`apps/console/src/lib/api/request-identity.ts`), which renew first; a 401 `permissions_changed` after a role or policy change is the service's decision, so one renewal and one retry cover it and the first response still shows in the browser console
