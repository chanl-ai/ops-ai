# Ops AI console: working rules

Status: current.

Ops AI is the operations console for a bank's AI agents (demo tenant: Harbor & Pine Bank). These rules are
enforced by `pnpm verify` (type-check, the embed app's type-check, since it draws these chat components through its own `@/lib/api`, and `scripts/check-standards.mjs`), which the pre-commit hook runs.
A rule that is not checked by the script is still a rule; the script covers the ones a grep can prove.

This app runs Next.js 16 (`next` 16.4.1), whose APIs and file conventions differ from older releases; read the notes in
@AGENTS.md and the matching guide in `node_modules/next/dist/docs/` before writing Next.js code. Rules shared with every
other folder (onion order, one stack, calling the API as a person, tests, commits) are in
[Working in one folder](../../CLAUDE.md#working-in-one-folder).

## Run and check from this folder

| Task | Command (in `apps/console/`) |
|---|---|
| The console on the live stack | `make up` from the root serves it at http://localhost:3016 with every area on the services; `make -C ../.. logs SVC=console FOLLOW=0` prints its log |
| The console on the mock alone | `pnpm dev` (:3016) or `pnpm dev:runtime` (:3017, chat on the agents service); not while `make up` holds the port |
| Type-check | `pnpm typecheck` |
| Standards check | `pnpm check:standards` (`scripts/check-standards.mjs`; `--write-baseline` locks in a drop it reports; rule 23 holds page sizes above 50, browser-side sums and counts, and `fetch(` outside `lib/api` to `scripts/data-baseline.json`) |
| Unit tests | `pnpm test` (`node --test 'src/**/*.test.ts'`, beside the code they test under `src/lib/`); one file from the repo root: `make console-test FILE=apps/console/src/lib/<file>.test.ts` |
| All of the above, plus the embed app's type-check | `pnpm verify` |
| Production build | `pnpm build` |
| Make verbs | `make help`: `install`, `run`, `lint`, `typecheck`, `verify`, `stop`, `logs`, `health`, `clean`. `make test` prints "no tests yet" and runs nothing; use `pnpm test` |

The console type-checks against the TypeScript SDK's build (the SDK's `dist` folder), made by `pnpm install`. After a
route change regenerates the SDK (`make openapi`), rebuild it with `pnpm --filter @chanl-ai/ops-ai build` (or
`make sdk-verify`, which builds it as part of its test); until then `tsc` reports fields the services already return as
missing (TS2339).

## Checking a screen in a browser

Check every changed route headless with Playwright before calling the change done. `chromium` comes from
`@ops-ai/usecase-runner/harness`, which resolves from the repo root.

| Check | How |
|---|---|
| Against the live stack | A scratch Node script run from the repo root: open http://localhost:3016/login, sign in as a seeded person (their emails are in `services/platform-service/seed/people.json`; the dev password is `platform_demo_password` in `packages/ops_service_kit/src/ops_service_kit/settings.py:287`), visit the route, collect `pageerror` events and take a screenshot at 1440 and 390 wide |
| As a repeatable check | A ui use case: `docs/usecases/<service>/scripts/test-uc-NNN-ui.mjs` with `withUiStack` and `chromium` from the harness (example: `docs/usecases/console/scripts/test-uc-460-ui.mjs`), run with `make usecase-test UC=<id> LAYER=ui` |
| Loading, error and empty states | On the mock (`pnpm dev`), add `?mock=slow`, `?mock=error` or `?mock=empty` to the route |
| Developer pages | `/dev/*` (the widget gallery and others) answer only under `next dev` or with `OPS_ALLOW_PREVIEW_PAGES=1` (`src/proxy.ts:10`) |

Before the browser, call the routes the screen uses as the same person: `make api GET <path> AS=<role> SVC=<service>`,
or the area's own targets (`chat`, `kb-*`, `apps-*`, `tools-*`, `runs-*`, `tasks-*`, `memories-*`), never an ad-hoc
script or SQL; `make test-data-clean` removes what they made ([make/CLAUDE.md](../../make/CLAUDE.md)). A screen that shows the wrong data
because the route returns it is fixed in the service, never in the hook or component.

## Where things live

| Path | Holds |
|---|---|
| `src/app/` | Routes (App Router); `(auth)` holds sign-in, `_shell` the signed-in frame, `dev` the developer pages |
| `src/components/ui/` | shadcn primitives (`components.json`: style `new-york`, registries `@ai-elements` and `@shadcnblocks`); never edited |
| `src/components/shared/` | The app's own building blocks over the primitives (`PageLayout`, `DialogShell`, `FormField`, `FileUpload`, `DeleteDialog` and the rest of the Components table below) |
| `src/components/<area>/` | One folder per console area |
| `src/hooks/` | Data hooks (`<area>-queries.ts`) |
| `src/lib/api/` | `contract.ts` (`OpsApi`), `<area>-contract.ts` and `<area>-http.ts` per area, `ops-sdk.ts` for screens on the generated SDK, `index.ts` (the only env reader), `mock/` (the only fixtures) |
| `src/lib/types/` | Shared types |
| `scripts/` | `check-standards.mjs` with its baselines, `bake-workflow-positions.ts` (`pnpm bake:workflows`) |

## Known traps

- A commit (or merge) that brings new routes fails the pre-commit typecheck with `does not exist on type 'RawService<operations>'` => the hook reads the built SDK (the dist folder `pnpm --dir sdk/typescript` builds), which `make sdk` does not rebuild; run `pnpm --dir sdk/typescript exec tsc -p tsconfig.json` (or `make up`, which builds it when stale) and commit again
- A list of tools from several apps logs React's duplicate key warning => a tool's `id` is its name inside its app (two apps can each have `open_case`); key the row on the app and the id, as `src/app/data/tools/page.tsx` does
- A new record is missing from a picker or a list until the read's `staleTime` ends (30 seconds unless it sets its own; the model and tool lists keep five minutes) => read it through `usePagedQuery`, `useServerList` or `useOptionSearch`, or give the read `meta: PICK_LIST` (`src/lib/pick-lists.ts`); any mutation then marks it out of date, and a write that is no mutation (an upload, a sign-in in another window) calls `expirePickLists`
- A settings page with no route of its own in `AREAS` (`src/lib/api/index.ts`) falls to the unserved `/settings` entry and shows the sample banner above real data => pass `sample={false}` (or `sample`) on `SettingsPageLayout`; `src/app/settings/live-pages.test.ts` fails otherwise
- A link built from stored or model-written data => pass it through `safeHref` or `consolePath` (`src/lib/safe-href.ts`); CodeQL does not recognise them as a sanitizer and may still flag the sink, so write no second link check to quiet it and say so on the pull request
- A chat client call to a `/v1/...` route written as `/threads/...` => the chat client's base is the service root (its `/chat/...` paths carry no prefix), so the call 404s; write the `/v1` in the path as the other area clients do
- A write refused because the record changed elsewhere (409) leaves the old state and its buttons on screen => invalidate the queries in `onSettled`, not only `onSuccess`
- Every page shows "can't reach its services" with no failed request, and a read's error is `ops.raw.<service>.<op> is not a function` => the SDK's dist is older than its generated sources (`make sdk` does not build it); `make restart SVC=console` rebuilds it, or run `sh scripts/ensure-sdk-ts-built.sh`
- A page for a team's own setting (`team.manage`, `access.manage`) gated with `useCanInTeam` refuses a team admin => use `useCan`, which reads the cell in the acting team; `useCanInTeam` holds only Security-team cells and workspace-wide roles
- `next dev` exits on an agent-detection security nudge when `AI_AGENT`, `CLAUDECODE` or `CLAUDE_CODE_ENTRYPOINT` are set => unset them for the dev server
- A record page split into tabs that are routes, with `LeaveGuard` on its form => pass `within` the record's path, or every tab link with unsaved text asks to leave
- In a worktree, `tsc` or the commit hook misses a field the regenerated SDK has, or fails in `components/ui/chart.tsx` on `TooltipContentProps` => node_modules links point at the main checkout's SDK and older packages (recharts 2, develop pins 3); run `CI=true pnpm install --frozen-lockfile` in the worktree, or `bash scripts/lane.sh --link <worktree>`, then `sh scripts/ensure-sdk-ts-built.sh`
- A `RichTextEditor` inside a disabled `<fieldset>` still takes typing, because a fieldset does not lock a contenteditable, and the text is lost on save => pass the editor `readOnly` from the page's own lock (`FieldSourceContext` in the step sheet, `editable` on the agent page)
- Items in a bounded flex column that are `overflow-hidden` (the viewer's page places) shrink to fit the frame, so a 300-page column renders blank => give each `shrink-0`; and a `h-full` frame whose parent has no height of its own is auto, so cap it (`max-h-[85vh]`) or every page of a long document counts as in view
- A `refetchInterval` worked out from the data alone keeps polling after a 403 or 404, because React Query keeps the last data => read `query.state.error` too and return false for a refusal, as `poll` in `src/lib/jobs.ts` does
- A route that answers only once its work has run (Sync now) leaves the page on the old state until it ends, and polling that starts from fetched data never starts => give the mutation a key and poll while `useIsMutating` counts it, as `useSyncAsked` in `src/hooks/knowledge-queries.ts` does
- A delete that invalidates the deleted record's own queries asks for it again (404), and removing them while its screen is mounted does the same on the next render => use `refreshAfterDelete` (`src/lib/refresh-after-delete.ts`)
- A click on a row's name leaves the list although the row opens a panel => the table makes the first cell the row's link, so that cell draws no link of its own; put the record's page link in the panel
- A number box that saves `Number(text)` turns a space into 0 => treat `text.trim() === ''` as empty before converting
- A button in a step sheet that changes nothing (a retry) is dead for a viewer, because the sheet's disabled `<fieldset>` locks it => draw it as `Button asChild` over a `span` with `role="button"`, `tabIndex={0}` and a key handler
- A read that comes back redraws the controls a person is in, and their typing is lost or lands in another box => hold what is drawn until the focus has left it and its menus, and move no focus (`useHeldRows` in `tool-inputs-field.tsx`); the delete key needs no care, `onBeforeDelete` in `definition-editor.tsx` acts only from the canvas or the panel itself

## Reference docs

| Topic | Doc |
|---|---|
| Every page and what it shows | [docs/console/page-plan.md](../../docs/console/page-plan.md) |
| Settings tree, chat, agents and workflows | [docs/console/](../../docs/console/) |
| Product designs by area | [docs/design/](../../docs/design/) |
| Use cases the console must pass | [docs/usecases/README.md](../../docs/usecases/README.md) (rows with service `console`) |
| The SDK screens move onto | [docs/sdk/](../../docs/sdk/), [sdk/CLAUDE.md](../../sdk/CLAUDE.md) |

A `feat` that changes this folder needs a What's new fragment (`changelog/<topic>.json`: title up to 10 words, description up to 25), a `fix` only when a console user would notice it; the release folds fragments into `changelog/releases/` ([Commits](../../CLAUDE.md#commits)).

## Layers (one direction only)

| Layer | Path | May import | Must not |
| --- | --- | --- | --- |
| Types | `src/lib/types/` | nothing app-level | contain data |
| API contract + clients | `src/lib/api/` | types | be imported by components |
| Mock (the only fixtures) | `src/lib/api/mock/` | types, contract | be imported outside `src/lib/api/` |
| Hooks | `src/hooks/` | api, types | render UI |
| Components | `src/components/` | types (type-only), other components, hooks for local UI state | fetch data or import `@/lib/api` values |
| Pages | `src/app/` | components, hooks, types | define fixtures or call `api` directly |

- Every value a screen shows comes from a hook backed by `OpsApi` (`src/lib/api/contract.ts`). Adding data means: type → contract → `http.ts` → mock → hook.
- Counts, totals and stats are computed by the API, never aggregated in a component.
- A screen that moves to a real service calls it through the generated SDK (`@chanl-ai/ops-ai`, a workspace package built on `pnpm install`): a hook runs `sdk((ops) => ops.raw.<service>.<operation>(...))` from `src/lib/api/ops-sdk.ts`, which sends through `fetchWithIdentity` (token, team, one renew) and turns refusals into `ApiError`. Types come from the SDK (`OpsAI['raw'][service]`), not hand-written copies. Example: `src/hooks/systems-queries.ts`. The area clients (`*-http.ts`) stay until their screens move.
- `NEXT_PUBLIC_OPS_API_URL` set → every area uses the real HTTP client; unset → mock. `NEXT_PUBLIC_OPS_CHAT_API_URL` set → `api.chat` uses HTTP to that service (the Runtime) and every other area stays as above (`pnpm dev:runtime`). `NEXT_PUBLIC_OPS_CASES_API_URL` set → `api.cases.runs`/`run` and `api.reviews` use the agents service the same way. `NEXT_PUBLIC_AUTH_PROVIDER` picks the sign-in adapter. Only `src/lib/api/index.ts` reads env, each service's URL through `address()` (`address.ts`; all but `NEXT_PUBLIC_OPS_API_URL`): a finished build gets its URLs at start, and an empty one is not set.

## Components (reuse before writing)

| Need | Use | Never |
| --- | --- | --- |
| Page header | `PageLayout` (icon, title, one-line description, actions, `backHref` on record pages) | hand-built headers |
| Switch between a section's pages | `TitleSwitcher` via `PageLayout` `switcher` (pages from `sectionFor` in `lib/nav.ts`) | a tab strip of sibling routes under the header |
| List | `DataTableWithViews` + `DataTableColumnHeader` + faceted filters with counts + server pagination via `useListParams` + `selectColumn` + bulk actions; a list that adds rows in place passes `useCreatedRows` as `created`, so the new row shows first, marked New, whatever page or search it is on, until a later write removes or changes it; removes go through a query hook so the table sees them (standards rule 22) | raw `<table>`, client-side paging of full lists |
| Create one thing (≤ 7 fields) | `DialogShell` size `md`, then navigate to its page to edit | a `/new` page |
| Create an entity | One-screen New X dialog (name plus one required field) → draft on its detail page; the guided wizard, template or import is the second button | a wizard as the only way in. Exception: New agent opens the chat builder page, and its New X dialogs are Start blank and Upload spec |
| Sign in / step-up | AuthProvider seam via `hooks/auth-queries`; `useStepUpGate` before an approval whose tool or workspace policy asks for a step-up (the API refuses that one without it) | importing an adapter directly |
| Create in steps | `DialogShell` + `Stepper` ("Step X of N", Back/Next, editable review step, fixed body height) | a wizard page |
| Revisitable settings | Form on the page (`SettingsSection`, sticky unsaved bar, versioned save) | a settings dialog |
| Inspect a row | `DetailSheet` with prev/next and `scrollKey` | navigating away for a peek |
| Delete | `DeleteDialog` with consequence text (`count` for bulk) | `confirm()` |
| Bulk change | `BulkConfirmDialog` / `BulkFieldDialog` + `toastBulk` (skipped items named by reason) + `useSticky` | silent partial success |
| A list of values or long text in a table cell | `ListCell` / `TextCell` (`components/shared/table-cells.tsx`) | a raw `TableCell` that joins an array or wraps (`check-standards` rule 29) |
| Record page | `RecordLayout` / `AttributeCard` / `FieldRow`, or a settings form with a right rail | bespoke grids |
| Field | `FormField` (label, "(optional)", hint, inline error, `aria-invalid`) | placeholder-as-label |
| Any form | One zod schema (shared with the API types where one exists) + `react-hook-form` with `zodResolver`, rendered through the shadcn `Form` parts and `FormField`; validate on blur and submit, show server errors on the field they belong to, disable submit while saving, keep unsaved changes guarded | `useState` per field, hand-written validation, `<form onSubmit>` reading inputs directly |
| A form drawn from a JSON Schema (a provider's connection fields, an alias's knobs, a workflow step's settings) | `SchemaForm` (`components/shared/schema-form.tsx`): number bounds and defaults from `minimum`, `maximum` and `default`, a field marked `x-secret` always masked, and `defaults` mode for a setting that starts at the catalog default (Default or Changed, Reset per field). The request body and the checks are built in `lib/model-forms.ts` | a screen per provider or a hand-written list of settings |
| Upload a file | `FileUpload` (`components/shared/file-upload.tsx`): presigned upload through the Files API, progress, scan state, limits from Settings → Storage; pass the `fileId` on | `<input type="file">` with your own request, `FormData`, `fetch` PUT of a `File` (`check-standards` rule 13) |

`components/ui/*` are shadcn primitives adapted from the shared component library: do not edit them; wrap them in
`components/shared/`. Pages adapted from an earlier internal product keep their layout and copy but must be moved
onto the components above and the layer rules before they merge.

## States (every data surface)

- Loading: `PageSkeleton` / `RecordSkeleton` matching the real layout.
- Error: `QueryError` with Try again; record pages also offer a way back.
- Empty: `ListEmpty` / `EmptyState` with the create action; filtered-empty says so and offers Clear filters.
- Review them with `?mock=slow`, `?mock=error`, `?mock=empty` (`?mock=off` resets).

## Behaviour

- Production-affecting actions (publish, promote, move version, gate edits, deletes) confirm with the consequence stated.
- Workflows are the only deployable unit; agents are versioned settings pinned by a workflow at publish.
- Publishes are requested, validated (tests advisory, structural errors block) and approved by a different person in Reviews.
- Effects never return a value (`useEffect(() => { … })`): an expression body that returns a Promise or element crashes React.

## Copy

Product copy only: no developer explanations, no "(s)" plurals (use `plural()` from `src/lib/format.ts`), sentence case,
buttons say the action, placeholders start with "e.g." and never look like real records, numbers have units.

## Done means

1. `pnpm verify` passes.
2. Every changed route returns 200 and renders in Chrome without console errors.
3. An independent reviewer (a person or a fresh coding agent, in a browser, this file and `docs/console/page-plan.md` as the standard) has exercised the change, and its blockers and majors are fixed.

## Engineering standards

The rules the code in this folder is held to, each with a real example from this repository and the check that
enforces it: [console, SDKs and CLI](../../docs/architecture/standards/console-and-sdk.md) (`UI1` to `UI7`), [configuration](../../docs/architecture/standards/configuration.md) (`CF1` to `CF6`), [tenant isolation and access](../../docs/architecture/standards/tenancy-and-access.md) (`TN1` to `TN5`, `AC1` to `AC5`). The index of every rule is
[engineering standards](../../docs/architecture/engineering-standards.md); a review cites the rule id.
