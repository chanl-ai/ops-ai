# Push knowledge from another system

Status: draft for review.

In this example we will make a knowledge base for an insurer's claims handbook, write a page into it, have the policy system push its product sheets into it, and search it, so every passage names the page and version it came from. It assumes a signed-in builder in the team and nothing else: the knowledge base starts empty.

| Use case | |
|---|---|
| Id | `uc-676` |
| Area | Knowledge |
| Runs | Python, TypeScript, CLI; console steps in their own script |
| Run it | `make usecase-test UC=uc-676` |

## Who is in it

| Person | Role | Signs in as |
|---|---|---|
| The claims knowledge owner | Builder | the `builder` profile |

The run gives each person a profile on a stack it starts for itself, so the code below is the code you run against
your own deployment once your profile points at it.

## Before you start

```python tab="Python" tab-group="language"
from ops_ai import OpsAI
from ops_ai.errors import BadRequest
import pytest

ops = OpsAI.from_login("builder")
```

```ts tab="TypeScript"
import assert from 'node:assert/strict';
import { OpsAI } from '@chanl-ai/ops-ai';

const ops = OpsAI.fromLogin('builder');
```

```bash tab="CLI"
set -euo pipefail
export OPS_PROFILE=builder
```

## Steps

### 1. Create a knowledge base

The knowledge owner makes an empty base for the handbook.

```python tab="Python" tab-group="language"
handbook = ops.knowledge.add_base("Claims handbook", owner="claims.lead@insurer.example")
assert handbook["name"] == "Claims handbook"
```

```ts tab="TypeScript"
const handbook = await ops.knowledge.addBase('Claims handbook', { owner: 'claims.lead@insurer.example' });
assert.equal(handbook.name, 'Claims handbook');
```

```bash tab="CLI"
HANDBOOK=$(opsai kb create "Claims handbook" --owner claims.lead@insurer.example --json | jq -r .id)
```

Expected: a knowledge base with no sources and no pages.

### 2. Write a page and search it

The owner writes the water damage rule as a page. A search for its words finds it.

```python tab="Python" tab-group="language"
page = ops.knowledge.add_page(handbook["id"], "Water damage", "Report a burst pipe within 14 days.")
assert page["status"] == "indexed"

found = ops.knowledge.search({"kbIds": [handbook["id"]], "question": "burst pipe report days"})
assert found["passages"][0]["title"] == "Water damage"
assert found["passages"][0]["version"] == "v1"
```

```ts tab="TypeScript"
const page = await ops.knowledge.addPage(handbook.id, 'Water damage', 'Report a burst pipe within 14 days.');
assert.equal(page.status, 'indexed');

const found = await ops.knowledge.search({ kbIds: [handbook.id], question: 'burst pipe report days' });
assert.equal(found.passages[0].title, 'Water damage');
assert.equal(found.passages[0].version, 'v1');
```

```bash tab="CLI"
opsai kb add-text "$HANDBOOK" --title "Water damage" --text "Report a burst pipe within 14 days." --json \
  | jq -e '.status == "indexed"'
opsai kb search "$HANDBOOK" "burst pipe report days" --json \
  | jq -e '.passages[0].title == "Water damage" and .passages[0].version == "v1"'
```

Expected: the page is created and indexed at once; the first passage is the page, at version 1.

### 3. The policy system pushes the same item twice

A push source takes items by name. Sending an item it already holds changes nothing, so the other system can resend
on every run without making duplicates.

```python tab="Python" tab-group="language"
feed = ops.knowledge.add_source("Policy system", [handbook["id"]])
sheet = {"title": "Home cover", "text": "Home cover pays for sudden leaks, not gradual seepage."}

assert ops.knowledge.push(feed["id"], "home-cover.md", **sheet)["outcome"] == "created"
assert ops.knowledge.push(feed["id"], "home-cover.md", **sheet)["outcome"] == "unchanged"
```

```ts tab="TypeScript"
const feed = await ops.knowledge.addSource('Policy system', [handbook.id]);
const sheet = { title: 'Home cover', text: 'Home cover pays for sudden leaks, not gradual seepage.' };

assert.equal((await ops.knowledge.push(feed.id, 'home-cover.md', sheet)).outcome, 'created');
assert.equal((await ops.knowledge.push(feed.id, 'home-cover.md', sheet)).outcome, 'unchanged');
```

```bash tab="CLI"
FEED=$(opsai kb add-source "Policy system" --kb "$HANDBOOK" --json | jq -r .id)
SHEET="Home cover pays for sudden leaks, not gradual seepage."

opsai kb push "$FEED" --name home-cover.md --title "Home cover" --text "$SHEET" --json | jq -e '.outcome == "created"'
opsai kb push "$FEED" --name home-cover.md --title "Home cover" --text "$SHEET" --json | jq -e '.outcome == "unchanged"'
```

Expected: `created`, then `unchanged`; no second sync runs.

### 4. New content under the same name is the next version

```python tab="Python" tab-group="language"
sheet["text"] = "Home cover pays for sudden leaks and for tracing the leak."
assert ops.knowledge.push(feed["id"], "home-cover.md", **sheet)["outcome"] == "updated"

found = ops.knowledge.search({"kbIds": [handbook["id"]], "question": "home cover tracing the leak"})
assert "tracing the leak" in found["passages"][0]["text"]
assert found["passages"][0]["version"] == "v2"
```

```ts tab="TypeScript"
sheet.text = 'Home cover pays for sudden leaks and for tracing the leak.';
assert.equal((await ops.knowledge.push(feed.id, 'home-cover.md', sheet)).outcome, 'updated');

const again = await ops.knowledge.search({ kbIds: [handbook.id], question: 'home cover tracing the leak' });
assert.match(again.passages[0].text, /tracing the leak/);
assert.equal(again.passages[0].version, 'v2');
```

```bash tab="CLI"
SHEET="Home cover pays for sudden leaks and for tracing the leak."
opsai kb push "$FEED" --name home-cover.md --title "Home cover" --text "$SHEET" --json | jq -e '.outcome == "updated"'
opsai kb search "$HANDBOOK" "home cover tracing the leak" --json \
  | jq -e '(.passages[0].text | contains("tracing the leak")) and .passages[0].version == "v2"'
```

Expected: `updated`; the passage quotes the new text, at version 2, and the old text is no longer returned.

### 5. A source fed from Files refuses a pushed item

A file source is filled by uploads, so a pushed item is refused instead of mixing two ways in.

```python tab="Python" tab-group="language"
uploads = ops.knowledge.add_source("Uploads", [handbook["id"]], type="file")

with pytest.raises(BadRequest) as refused:
    ops.knowledge.push(uploads["id"], "stray.md", title="Stray", text="Should not land.")
assert refused.value.code == "source_not_written"
```

```ts tab="TypeScript"
const uploads = await ops.knowledge.addSource('Uploads', [handbook.id], { type: 'file' });

await assert.rejects(ops.knowledge.push(uploads.id, 'stray.md', { title: 'Stray', text: 'Should not land.' }), {
  code: 'source_not_written',
});
```

```bash tab="CLI"
UPLOADS=$(opsai kb add-source Uploads --kb "$HANDBOOK" --type file --json | jq -r .id)

if refused=$(opsai kb push "$UPLOADS" --name stray.md --title Stray --text "Should not land." 2>&1); then exit 1; fi
grep -q '^source_not_written:' <<<"$refused"
```

Expected: refused with `source_not_written`; the base still holds two items.

### 6. The plain search view shows each passage's number and place

The owner pushes a claims process page with two sections into a base of its own and searches it. The command prints the
same piece number and place for each passage as the console's pieces tab, so a reader of the terminal can open the piece
a passage came from.

```python tab="Python" tab-group="language"
claims = ops.knowledge.add_base("Claims process", owner="claims.lead@insurer.example")
claims_feed = ops.knowledge.add_source("Claims process feed", [claims["id"]])
guide = "## Reporting\n\nReport a burst pipe within 14 days.\n\n## Payout\n\nA payout follows within 30 days of the report."
assert ops.knowledge.push(claims_feed["id"], "claims-process.md", title="Claims process", text=guide)["outcome"] == "created"

# The pieces tab counts pieces from 1 and names each one's place; the command line has to print the same two values.
claims_found = ops.knowledge.search({"kbIds": [claims["id"]], "question": "payout within days"})
assert claims_found["passages"]
assert all(p["pieceNumber"] >= 1 and p["location"] for p in claims_found["passages"])
```

```ts tab="TypeScript"
const claims = await ops.knowledge.addBase('Claims process', { owner: 'claims.lead@insurer.example' });
const claimsFeed = await ops.knowledge.addSource('Claims process feed', [claims.id]);
const guide = '## Reporting\n\nReport a burst pipe within 14 days.\n\n## Payout\n\nA payout follows within 30 days of the report.';
assert.equal((await ops.knowledge.push(claimsFeed.id, 'claims-process.md', { title: 'Claims process', text: guide })).outcome, 'created');

// The pieces tab counts pieces from 1 and names each one's place; the command line has to print the same two values.
const claimsFound = await ops.knowledge.search({ kbIds: [claims.id], question: 'payout within days' });
assert.ok(claimsFound.passages.length > 0);
assert.ok(claimsFound.passages.every((p) => p.pieceNumber >= 1 && p.location));
```

```bash tab="CLI"
CLAIMS=$(opsai kb create "Claims process" --owner claims.lead@insurer.example --json | jq -r .id)
CLAIMS_FEED=$(opsai kb add-source "Claims process feed" --kb "$CLAIMS" --json | jq -r .id)
GUIDE=$'## Reporting\n\nReport a burst pipe within 14 days.\n\n## Payout\n\nA payout follows within 30 days of the report.'
opsai kb push "$CLAIMS_FEED" --name claims-process.md --title "Claims process" --text "$GUIDE" --json | jq -e '.outcome == "created"'

# The same search twice: the JSON says which piece and place each passage is, and the plain view has to print them too.
JSON=$(opsai kb search "$CLAIMS" "payout within days" --json)
PLAIN=$(opsai kb search "$CLAIMS" "payout within days")
jq -e '(.passages | length) > 0 and all(.passages[]; .pieceNumber != null and .location != "")' <<<"$JSON" >/dev/null

# "#<number> <place>" side by side, so #1 never stands in for #10 and a place never stands in for another passage's.
jq -r '.passages[] | "#\(.pieceNumber) \(.location)"' <<<"$JSON" | while read -r want; do
  grep -qF -- "$want" <<<"$PLAIN" || {
    echo "the plain view has no '$want'; the JSON passages are $(jq -c '[.passages[] | {pieceNumber, location}]' <<<"$JSON")"
    echo "the plain view printed: $PLAIN"
    exit 1
  }
done
```

Expected: every passage line of the plain view reads `<score> <title> #<piece number> <place>: <text>`, with the piece
number and place the JSON gives for that passage.

### 7. A source is read by the team that uses the base

Team access is the only access there is. Asking for any other is refused with the reason, so nobody is left thinking a
source is open to more people than it is.

```python tab="Python" tab-group="language"
with pytest.raises(BadRequest) as closed:
    ops.knowledge.add_source("Everyone", [handbook["id"]], access="workspace")
assert closed.value.code == "access_unavailable"
assert "Only team access is available" in closed.value.message
```

```ts tab="TypeScript"
await assert.rejects(ops.knowledge.addSource('Everyone', [handbook.id], { access: 'workspace' }), {
  code: 'access_unavailable',
  message: /Only team access is available/,
});
```

```bash tab="CLI"
if closed=$(opsai kb add-source Everyone --kb "$HANDBOOK" --access workspace 2>&1); then
  echo "a source with access workspace was made: $closed"
  exit 1
fi
grep -q '^access_unavailable: .*Only team access is available' <<<"$closed"
```

Expected: refused with `access_unavailable`; no source is made.

Per-person access, where a source shows each document only to the people its own system allows, is not built yet. It is
planned as the next access change.

### 8. Change a source's settings and keep a search to its collection

The owner files the claims feed under a collection and turns text recognition off for it. Only the settings named are
saved, the source reads them back, and a search kept to that collection finds the page while one kept to another finds
nothing.

```python tab="Python" tab-group="language"
saved = ops.raw.kb.sources_update(claims_feed["id"], {"collection": "claims", "parsing": {"ocr": "off"}})
assert saved["collection"] == "claims"

# Read the source back: the two settings changed and the name, which was not sent, is as it was.
shown = ops.raw.kb.sources_get(claims_feed["id"])
assert (shown["collection"], shown["parsing"]["ocr"], shown["name"]) == ("claims", "off", "Claims process feed")

inside = ops.knowledge.search({"kbIds": [claims["id"]], "question": "payout within days", "collection": "claims"})
outside = ops.knowledge.search({"kbIds": [claims["id"]], "question": "payout within days", "collection": "motor"})
assert inside["passages"] and outside["passages"] == []
```

```ts tab="TypeScript"
const saved = (await ops.raw.kb.sources_update({
  path: { source_id: claimsFeed.id },
  body: { collection: 'claims', parsing: { ocr: 'off' } } as never,
})) as Record<string, any>;
assert.equal(saved.collection, 'claims');

// Read the source back: the two settings changed and the name, which was not sent, is as it was.
const shown = (await ops.raw.kb.sources_get({ path: { source_id: claimsFeed.id } })) as Record<string, any>;
assert.deepEqual([shown.collection, shown.parsing.ocr, shown.name], ['claims', 'off', 'Claims process feed']);

const inside = await ops.knowledge.search({ kbIds: [claims.id], question: 'payout within days', collection: 'claims' });
const outside = await ops.knowledge.search({ kbIds: [claims.id], question: 'payout within days', collection: 'motor' });
assert.ok(inside.passages.length > 0);
assert.equal(outside.passages.length, 0);
```

```bash tab="CLI"
opsai kb set-source "$CLAIMS_FEED" --collection claims --ocr off --json | jq -e '.collection == "claims"'

# Read the source back: the two settings changed and the name, which was not sent, is as it was.
opsai kb source "$CLAIMS_FEED" --json   | jq -e '.collection == "claims" and .parsing.ocr == "off" and .name == "Claims process feed"'

opsai kb search "$CLAIMS" "payout within days" --collection claims --json | jq -e '(.passages | length) > 0'
opsai kb search "$CLAIMS" "payout within days" --collection motor --json | jq -e '.passages == []'
```

Expected: the source shows the collection `claims` and text recognition off under its old name; the search kept to
`claims` returns the page and the search kept to `motor` returns no passage.

### 9. A pushed item keeps the address of its page

The policy system pushes a page with the address it has on the insurer's site. A passage of it carries that address,
so an answer that cites the passage links back to the page.

```python tab="Python" tab-group="language"
address = "https://insurer.example/claims/contact"
contact = "## Contact\n\nPhone the claims desk on 0800 555 0100 before a repair starts."
ops.knowledge.push(claims_feed["id"], "claims-contact.md", title="Claims contact", text=contact, url=address)

# The passage is the pushed page, and it names the address the push gave.
linked = ops.knowledge.search({"kbIds": [claims["id"]], "question": "phone the claims desk"})
assert (linked["passages"][0]["title"], linked["passages"][0]["url"]) == ("Claims contact", address)
```

```ts tab="TypeScript"
const address = 'https://insurer.example/claims/contact';
const contact = '## Contact\n\nPhone the claims desk on 0800 555 0100 before a repair starts.';
await ops.knowledge.push(claimsFeed.id, 'claims-contact.md', { title: 'Claims contact', text: contact, url: address });

// The passage is the pushed page, and it names the address the push gave.
const linked = await ops.knowledge.search({ kbIds: [claims.id], question: 'phone the claims desk' });
assert.deepEqual([linked.passages[0].title, linked.passages[0].url], ['Claims contact', address]);
```

```bash tab="CLI"
ADDRESS=https://insurer.example/claims/contact
CONTACT=$'## Contact\n\nPhone the claims desk on 0800 555 0100 before a repair starts.'
opsai kb push "$CLAIMS_FEED" --name claims-contact.md --title "Claims contact" --text "$CONTACT" --url "$ADDRESS" --json > /dev/null

# The passage is the pushed page, and it names the address the push gave.
opsai kb search "$CLAIMS" "phone the claims desk" --json \
  | jq -e --arg address "$ADDRESS" '.passages[0].title == "Claims contact" and .passages[0].url == $address'
```

Expected: the first passage is Claims contact and its `url` is the address the push gave.

### 10. A refresh says which sources it skipped

The owner pauses last year's product sheets, then refreshes the handbook. The sources that can sync do, and the paused
one is named with the reason, so nobody takes it for up to date.

```python tab="Python" tab-group="language"
old = ops.knowledge.add_source("Last year's sheets", [handbook["id"]])
ops.raw.kb.sources_pause(old["id"])

# The paused source stands beside the runs, never among them.
refreshed = ops.knowledge.refresh(handbook["id"])
assert feed["id"] in [run["sourceId"] for run in refreshed["runs"]]
reason = "Last year's sheets is paused; resume it to sync."
assert refreshed["skipped"] == [{"sourceId": old["id"], "name": "Last year's sheets", "reason": reason}]

# Reading only the failed documents again skips it too.
assert ops.knowledge.refresh(handbook["id"], failed_only=True)["skipped"] == refreshed["skipped"]
```

```ts tab="TypeScript"
const old = await ops.knowledge.addSource("Last year's sheets", [handbook.id]);
await ops.raw.kb.sources_pause({ path: { source_id: old.id } });

// The paused source stands beside the runs, never among them.
const refreshed = await ops.knowledge.refresh(handbook.id);
assert.ok(refreshed.runs.some((run) => run.sourceId === feed.id));
const reason = "Last year's sheets is paused; resume it to sync.";
assert.deepEqual(refreshed.skipped, [{ sourceId: old.id, name: "Last year's sheets", reason }]);

// Reading only the failed documents again skips it too.
assert.deepEqual((await ops.knowledge.refresh(handbook.id, { failedOnly: true })).skipped, refreshed.skipped);
```

```bash tab="CLI"
OLD=$(opsai kb add-source "Last year's sheets" --kb "$HANDBOOK" --json | jq -r .id)
# The command line has no verb to pause a source, so the SDK does it.
python3 -c "from ops_ai import OpsAI; OpsAI.from_login('builder').raw.kb.sources_pause('$OLD')"

# The runs are printed as before; each skipped source is one line on stderr.
opsai kb sync "$HANDBOOK" --json 2> skipped.txt \
  | jq -e --arg feed "$FEED" --arg old "$OLD" '[.[].sourceId] | (index($feed) != null) and (index($old) == null)'
grep -qx "skipped Last year's sheets: Last year's sheets is paused; resume it to sync." skipped.txt
```

Expected: a run for each source that can sync; the paused source is skipped, with its name and the reason.

## Gaps

No product gap is open for this page's steps: the named knowledge calls, `opsai kb create`, `add-source`, `set-source` and `push`, and the
TypeScript SDK's saved profile are in the SDKs. What still blocks the page as the test is the runner: nothing yet
extracts these tabs and runs them (`make usecase-extract`), so the registry keeps running the scripts named under Details.

## What proves it

> [!IMPORTANT]
> Step 3 fails if pushing an item the base already holds starts a sync: the second push answers `updated` and the
> run count moves. It was seen failing that way with the unchanged check removed from the route.
>
> Step 6 fails if the command's plain search view drops a passage's piece number or place: the plain output then has no
> `#<piece number> <place>` for a passage the JSON lists. Until the runner extracts these tabs, step 11 of the cli script
> of uc-986 (`kb-service/scripts/test-uc-986-cli.py`) runs the same check against a real kb-service reply, and the SDK
> test `test_kb_search_plain_view_prints_each_passages_piece_number_and_place` in `test_cli_areas.py` runs it on a
> reply made by hand. Both fail with the command's search view put back to the one that ignores passages.

> Step 7 fails if `opsai kb add-source` drops `--access`: the command makes a team source and exits 0.
>
> Step 9 fails if `opsai kb push` drops `--url`: the passage's `url` is empty.
>
> Step 10 fails if a refresh leaves a source it could not sync out of its answer, or the command prints nothing for it.
>
> Step 8 fails if `opsai kb set-source` sends a setting that was not named, or if `opsai kb search` drops
> `--collection`: the source's name changes, or the search kept to `motor` returns the claims page. Step 12 of the cli
> script of uc-957 (`kb-service/scripts/test-uc-957-cli.py`) runs the same set and read-back against a real kb-service
> reply, and was seen failing with the command made to send a `name` with every save.

## In the console

The console steps run in their own script, since a browser cannot run the code above.

| # | Step | Expected |
|---|---|---|
| 1 | Knowledge, Claims handbook, Add source, Typed text | Step 2 shows a title and a text field; Review shows no schedule |
| 2 | Create and sync | The source is created and the page is written into it, indexed |
| 3 | Documents tab | The page is listed as Uploaded, and the Sources tab counts 0 |
| 4 | Search the base for the typed text | The passage holds it |

![The Add source dialog on a typed page, 1440 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-676-add-typed-text-1440.png)
![The same dialog, 390 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-676-add-typed-text-390.png)
![The Documents tab after the sync, 1440 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-676-base-after-sync-1440.png)
![The same tab, 390 wide](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-676-base-after-sync-390.png)
![Adding a typed page and syncing it](https://opsai.chanl.ai/docs/usecases/knowledge/media/uc-676-typed-text.gif)

The pictures and the clip are made by the console script: `OPS_USECASE_MEDIA=1 make usecase-test UC=uc-676 LAYER=ui`
writes them here, and a normal run keeps them in the evidence folder. The script checks that the clip is under 15 s
and 2 MB.

## Details

| | |
|---|---|
| Services the run starts | knowledge, files and documents services; no model is called (search uses the scripted embedding) |
| Console script | `docs/usecases/kb-service/scripts/test-uc-676-ui.mjs`; it moves to `docs/usecases/knowledge/scripts/` when this page converts |
| Replaces | `test-uc-676-api.py` and `test-uc-676-sdk.py`, deleted when this page passes |
