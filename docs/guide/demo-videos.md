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
   viewer, the Wealth Advisory Guide knowledge base, a portfolio tool and Salesforce. The team asks for a review of
   every agent publish, so the filmed approval happens. Running it again finds what exists and makes the rest.
2. `make video-rehearse STORY=client-meeting-prep` builds the story's agent twice through the API, publishes it,
   approves it as the second person and has the advisor chat with it. Every check in the story's chat script must
   pass. A clean log stamps the story file; any edit to the story, its chat script or its instructions voids the stamp.
3. `make video STORY=client-meeting-prep` records every video, or one with `N=3`. It is refused without a stamp for
   the current story. For each video it deletes what an earlier take left, scrubs the team's lists, records, and
   deletes what the take created, whether or not the take passed.
4. `make video-check STORY=client-meeting-prep` runs inside `make video`; run it alone after a recording. It fails on
   a home path, this machine's host or user name, a `[test]` row or another leftover in any caption, typed text or page
   text, and writes contact sheets (one frame per second, tiled) for you to read by eye.
5. `make video-publish STORY=client-meeting-prep` copies the checked files to `docs/media/<series>-<n>-<name>.mp4`.

Files go to `.run/videos/<series>/` beside the stack's other state: `<n>-<name>.mp4`, the frames and page text the
check reads, `.fail.png` when a step failed, and the rehearsal log and stamp.

## Targets

| Target | What it does |
|---|---|
| `make video-seed [SF=real\|fake] [ORIGIN=<console url>]` | Creates or finds the team, people, knowledge base, tool and Salesforce sign-in |
| `make video-rehearse STORY= [TIMES=2]` | Builds the agent and chats with it on the real model; stamps a clean story |
| `make video STORY= [N=] [HEADED=1] [ORIGIN=]` | Records the videos; the first line refuses an unstamped story |
| `make video-check STORY= [N=]` | Scans the files for leaks and builds contact sheets |
| `make video-clean STORY= [CONFIRM=1]` | Lists what the story created and `[test]` rows on its team; deletes them with `CONFIRM=1` |
| `make video-scrub STORY=` | Fails when a filmed list holds a row that is neither the seed nor made by the story |
| `make video-publish STORY=` | Copies checked mp4 files to `docs/media` |

## Write a story

A story is `scripts/videos/stories/<series>.yaml` with three companions that share its name: `<series>.chat.yaml`
(what the rehearsal says and expects, in the vocabulary of `make chat-script`) and `<series>.instructions.txt` (what the
filmed agent is told).

| Key | Meaning |
|---|---|
| `team`, `as` | The team and the person (a key in `scripts/videos/teams/wealth-desk.json`) the recording signs in as |
| `agent` | The agent the rehearsal builds: name, role, instructions file, tools, knowledge |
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
| No VS Code, no shell step, no token in a story | A video shows the console; a story holds no secret |
| Invented clients and amounts only | The seed's Salesforce rows and portfolios are demo data |

## What it costs

The rehearsal and the filmed chats call the real model. One rehearsal has two chat turns and makes about 3 to 6 model
calls; two rehearsals and a take of video 5 or 6 make about 6 to 15 calls in all. Videos 1 and 2 make none. The model's wording differs on every run, so read the contact sheets before
using a video.

## Limits

- `SF=fake` signs in through the fake Salesforce's pop-up (`sign_in_fake_salesforce.mjs`); `make demo-salesforce` must
  have run first. That path is untested.
- The example guide, [Build a wealth advisor agent](wealth-advisor-agent.md), describes an agent with three more tools
  (calendar and mail) than the example story builds. The story's videos show five tools, so the guide's step 4 and its
  videos differ until one of them is changed.
- A conversation is hidden when deleted and the thread list keeps returning it; `video-clean` skips hidden ones.
