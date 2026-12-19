# Record demo videos

Status: current. The six videos of the example story were seeded, rehearsed and recorded end to end on a local stack
with `SF=real`. `SF=fake` (the fake Salesforce) has not been run.

A demo video of the console is a story file that says what each video shows, a team to film on, and an agent that has
already answered the questions the video asks. `scripts/videos` turns the story into mp4 files: it seeds the team,
builds the agent through the API and chats with it on a real model to prove it answers well, records the console in a
headless browser, scans the result for anything a viewer should not see, and deletes what the take created. The
example is [Build a wealth advisor agent](wealth-advisor-agent.md).

## Before you start

| You need | Where to get it |
|---|---|
| The stack running on your machine | `make up`; the video targets only call it and never start, stop or reset it |
| A real model on the agents' chat alias | `make demo-model MODEL=gpt-5-nano`; the stack needs your OpenAI key. The scripted model cannot answer a story's questions |
| ffmpeg | `brew install ffmpeg`; it turns the recording into an mp4 and builds the contact sheets |
| Playwright's Chromium | The browser the use-case UI scripts drive ([use cases](../usecases/README.md)) |
| Salesforce test credentials for `SF=real` | `SF_TEST_CLIENT_ID` and `SF_TEST_CLIENT_CONSUMER_SECRET` in `.env`, as in [Salesforce test sign-in](../architecture/make.md#salesforce-test-sign-in) |

## Record a story

Run the steps in order. Each one stops with a message when something is wrong, and nothing after it runs.

1. `make video-seed` creates the Wealth Advisory Desk team: an advisor who builds, a second person who publishes, a
   viewer, the Wealth Advisory Guide knowledge base, the Wealth Portfolios and Calendar and Mail tools (served by the
   fake bank, so the meetings fall on tomorrow whenever you record) and Salesforce. The team asks for a review of
   every agent publish, so the filmed approval happens. Running it again finds what exists and makes the rest.
2. `make video-rehearse STORY=client-meeting-prep` builds the story's agent twice through the API, publishes it,
   approves it as the second person and has the advisor chat with it. Every check in the story's chat script must
   pass. A clean log stamps the story file; any edit to the story, its chat script or its instructions voids the stamp.
3. `make video STORY=client-meeting-prep` records every video, or one with `N=3`. It is refused without a stamp for
   the current story. For each video it deletes what an earlier take left, scrubs the team's lists, records, and
   deletes what the take created, whether or not the take passed.
4. `make video-check STORY=client-meeting-prep` runs inside `make video`; run it alone after a recording. It fails on
   a home path, this machine's host or user name, a `[test]` row or another leftover in any caption, typed text or page
   text, and on a bug or privacy finding the story does not list as known (see [Findings](#findings)). It writes
   contact sheets (one frame per second, tiled) for you to read by eye, and prints `findings <n>-<name>: <count>` for
   each video.
5. Read the contact sheets. What a script cannot judge (wording that confuses, a screen that is hard to follow) goes in
   `<n>-<name>.review.yaml` beside the video; run `make video-check` again to fold it into the findings file.
6. `make video-publish STORY=client-meeting-prep` copies the checked files to `docs/media/<series>-<n>-<name>.mp4`.

Files go to `.run/videos/<series>/` beside the stack's other state: `<n>-<name>.mp4`, `<n>-<name>.findings.md`, the
frames and page text the check reads, `.fail.png` when a step failed, and the rehearsal log and stamp.

## Findings

Every take reports what a viewer could trip on, as `<n>-<name>.findings.md` beside the mp4: one line per finding with
the time in the video, `[kind, severity]` and what a person sees, for example
`- 0:12 [privacy, medium] a raw record id is on screen: ag_0123456789ab`. The kinds are `bug`, `UX` and `privacy`.

| Found by | What it finds | Kind |
|---|---|---|
| Browser events while filming | A page error, a console error, a request that answers 400 or more | bug |
| Page text after each filmed step | A record id (`usr_`, `ag_`, `th_` and the like) or a redaction placeholder (`[phone]`) | privacy |
| Page layout after each filmed step | Text that runs off the screen edge, a clipped line, a page that scrolls sideways | UX |
| Page colours after each filmed step | Red text that says something went wrong, an error toast or alert | bug |
| A timer on steps that wait on the app | A step over 5 s while nothing on screen shows progress (a spinner, a progress bar, "Thinking...") | UX |
| The seed's log of team writes, against the take's time window | A member, invitation or policy write while the take ran, and each 401 after it | bug |
| You, reading the contact sheets | Wording that confuses, a missing hint, anything else a viewer would trip on | any |

Each finding is reported once per take, with `(xN)` when it came up N times. `make video-check` fails on a `bug` or
`privacy` finding unless the story lists it as known; a `UX` finding is reported and never fails the check.

A write to the team's members or policies makes every token issued before it get one 401 and a red console line. The
seed logs the time of each such write in `.run/videos/team-writes.jsonl`, and each take records its own window in
`<n>-<name>.take.json`. When a write falls inside a take, the check reports it as a `bug` at its place in the video
(`a team write changed the publish review policy during the take`) and adds `(after the team write at 0:15)` to every
401 that follows, so the cause is on the line. The fix is to run `make video-seed` before the takes and nothing that
writes roles, members or policies while one runs. The seed makes all of those writes first, then has every person sign
in again.

The review file is a list in the run folder, `<n>-<name>.review.yaml`:

```yaml
- {t: 7, kind: UX, severity: medium, what: the Role box has no hint about what to write}
```

A finding the story accepts goes in `<series>.known.yaml` beside the story file, with a reason. A `video` and a `kind`
narrow it; `match` is part of the line, any case. Editing this file does not void the rehearsal stamp. An entry that
matches nothing in its video is reported, so a fixed bug does not leave its entry behind.

```yaml
- {video: 4, match: "HTTP 404 GET /v1/example", kind: bug, why: the console probes for a record that is made later in the take}
```

## Targets

| Target | What it does |
|---|---|
| `make video-seed [SF=real\|fake] [ORIGIN=<console url>]` | Creates or finds the team, people, knowledge base, tool and Salesforce sign-in |
| `make video-rehearse STORY= [TIMES=2]` | Builds the agent and chats with it on the real model; stamps a clean story |
| `make video STORY= [N=] [HEADED=1] [ORIGIN=] [BRAND=<file>]` | Records the videos and prints each one's findings count; the first line refuses an unstamped story |
| `make video-check STORY= [N=]` | Scans the files for leaks, builds contact sheets and findings files, fails on an unlisted bug or privacy finding |
| `make video-clean STORY= [CONFIRM=1]` | Lists what the story created and `[test]` rows on its team; deletes them with `CONFIRM=1` |
| `make video-scrub STORY=` | Fails when a filmed list holds a row that is neither the seed nor made by the story |
| `make video-publish STORY=` | Copies checked mp4 files to `docs/media` |

## Your own brand

`make video STORY=client-meeting-prep BRAND=my-brand.json` films in your colours, with your logo and names. Copy
`scripts/videos/brands/ops-ai.json` and change the values:

| Key | Meaning |
|---|---|
| `productName`, `companyName` | Shown under every caption as `Product · Company` |
| `primary` | The caption's background, as a hex colour; the text turns dark when the colour is pale |
| `accent` | The outline around a highlighted element and the caption's small heading, as a hex colour |
| `logo` | Optional. A `.svg`, `.png`, `.jpg`, `.webp` or `.gif` file, read from beside the brand file; drawn in the top right corner of every frame |

Without `BRAND` the recording is unchanged. The example file holds the colours the recorder uses without a brand; its
names and logo appear only when you pass it. A file that is missing or wrong stops `make video` before the team is
cleaned, with `FAIL brand <path>: <reason>`; `node scripts/videos/record.mjs --check-brand <file>` checks one on its own.
There is no title card step, so the logo stays in the corner. `make video-self-test` proves the colours, names, logo and
refusals without a stack.

## Write a story

A story is `scripts/videos/stories/<series>.yaml` with companions that share its name: `<series>.chat.yaml`
(what the rehearsal says and expects, in the vocabulary of `make chat-script`), `<series>.instructions.txt` (what the
filmed agent is told) and, when a take shows a known problem, `<series>.known.yaml` (see [Findings](#findings)).

| Key | Meaning |
|---|---|
| `team`, `as` | The team and the person (a key in `scripts/videos/teams/wealth-desk.json`) the recording signs in as |
| `agent` | The agent the rehearsal builds: name, role, instructions file, tools, knowledge |
| `workflow` | Instead of `agent`, for a story about a workflow: `file` (under `scripts/videos/workflows/`), `approver` (the person who decides its review), `mailbox`, and `runs`, each with a `name`, an `attachment` (a claim form under `scripts/videos/assets/`), a `body` and `waits` (true when the run must stop for the approver). The rehearsal saves and publishes the workflow, runs it on each form on the real model and checks which runs wait |
| `creates` | The rows the take makes, by kind and name; `clean` deletes these and conversations with them, nothing else |
| `blocks` | Named lists of steps, reused with `use:`; arguments fill `{{slots}}`, and `@agent.name` reads the agent section |
| `videos` | Each video's `film` steps and the `leaves` it hands to the next video |
| `start` | The page every video opens on |

Video N starts where video N-1 ended. The recorder runs the earlier videos' `leaves` first with captions, highlights
and pauses dropped and typing sped up, then marks the start; the mp4 begins at the mark. A video can name its own
`setup` instead.

Step kinds are in `scripts/videos/record.mjs`: `goto`, `click`, `type`, `paste`, `press`, `hover`, `wait`, `waitText`,
`waitTestId`, `waitUrl`, `remember`, `caption`, `clearCaption`, `highlight`, `pause`, `mark`, `screenshot` and
`approve`. A step finds its element by test id, role and name, label, text or CSS; a string written `/like this/`
is a pattern. A highlight frames the element's whole card or row, scrolled into view, and fails the take when the
element is wider than the window.

## Method rules

| Rule | Why |
|---|---|
| Rehearse before every take, on the same story text | A take on an agent that was never seen answering can film a wrong or empty reply |
| Steps name records by name, never by id | An id changes on every run and shows in the address bar |
| Only the seed and what the story creates are on screen | `video-scrub` fails the take before it starts when anything else sits on a filmed list |
| Clean runs after every take | The next take starts from the seed, so the lists in the video do not grow |
| Nothing writes roles, members or policies while a take runs | The write makes the take's tokens stale: one 401 and a red console line in the video, which `video-check` names as the cause |
| No VS Code, no shell step, no token in a story | A video shows the console; a story holds no secret |
| Invented clients and amounts only | The seed's Salesforce rows and portfolios are demo data |

## What it costs

The rehearsal and the filmed chats call the real model. One rehearsal has two chat turns: the first reads the calendar
and asks which meeting, the second runs its lookups in a few rounds and writes the brief. Counted from the rounds each
turn prints, that is about 6 model calls (5 to 8). Two rehearsals make about 12; the takes of videos 4, 5 and 6 add
about 2, 6 and 6, and videos 1 to 3 add none, so a full run is about 25 calls. The model's wording differs on every
run, so read the contact sheets before using a video.

## Limits

- `SF=fake` signs in through the fake Salesforce's pop-up (`sign_in_fake_salesforce.mjs`); `make demo-salesforce` must
  have run first. That path is untested.
- A conversation is hidden when deleted and the thread list keeps returning it; `video-clean` skips hidden ones.
