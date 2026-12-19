# Make your own videos

Status: current for the commands, written from the code and not yet run on a fresh clone. `make video-story` and the
draft files it writes were run on the example storylines page (`scripts/videos/examples/storylines.md`), series 2 (claim intake); recording, the real model and
`SF=fake` have not been run from this page.

This page takes someone with a fresh clone and one model key to a recorded, checked mp4 of their own story. How the
tools work and what each check finds is in [Record demo videos](demo-videos.md).

## What you need

| You need | Where to get it |
|---|---|
| A clone with the Python and console dependencies | `make setup`, then `make install` |
| One OpenAI key, so the agents answer on a real model | Put it where the stack reads its keys ([make](../architecture/make.md)), then `make demo-model MODEL=gpt-5.4-nano` |
| ffmpeg | `brew install ffmpeg`; it makes the mp4 and the contact sheets |
| Playwright's Chromium | The browser the use-case UI scripts drive ([use cases](../usecases/README.md)) |
| Salesforce test sign-in, only for a story that reads Salesforce | `SF_TEST_CLIENT_ID` and `SF_TEST_CLIENT_CONSUMER_SECRET`; `make video-seed` signs in with `SF=real` unless you pass `SF=fake`, which has not been run |

## Start the stack

1. `make up` runs the migrations, starts the services, the worker and the demo fakes, and gives a new database the
   sample team.
2. `make health` shows every service and who owns its port. The video targets only call the stack; they never start,
   stop or reset it.

## Seed a team file

A team file under `scripts/videos/teams/` names the team, its people, knowledge bases, document types and tools. The
two that exist are `wealth-desk.json` and `claims-ops.json`; copy one and change it. A person's `key` is what a story's
`as:` refers to, and `builder` names the person who builds.

`make video-seed` seeds the Wealth Advisory Desk. To seed another team file, give its name (without `.json`) as
`TEAM`:

```
make video-seed TEAM=claims-ops
```

Running it again finds what exists and makes the rest.

## Write or draft a story

A story is `scripts/videos/stories/<series>.yaml` with a `<series>.chat.yaml` beside it. The reference for every key is
[Write a story](demo-videos.md#write-a-story).

To start from a storylines page, name one series in it:

```
make video-story FROM=scripts/videos/examples/storylines.md SERIES=2
```

The page holds numbered steps that each name a screen in bold, such as Agent Builder, Channels, and a whole-job line.
`SERIES` is needed when the file holds more than one series. The draft goes to `OUT` (default
`.run/videos/drafts`) as three files: the story, the chat script and a team seed stub. Nothing is written into
`scripts/videos/stories/` or `teams/`, and a file already in `OUT` is never replaced.

The tool prints a `TODO:` line for every step it cannot fill in, and writes the same line as a comment above that step:

| TODO line says | What you write |
|---|---|
| The step names no console screen | The clicks and waits; the draft holds only its caption |
| A name after the page is not a page, such as New workflow | The click and its test id |
| A bold label with no screen path, such as Runs | Which screen it is, or the click |
| Marked (check) in the storyline | Nothing yet; the rehearsal must prove the step before you film it |
| A seed item no team file can hold, such as a mailbox | Seed it in code, or make it on camera |
| The chat script has no turns | The question the agent is asked and what it must answer |

Step kinds, with test ids to copy, are in `scripts/videos/record.mjs` and the existing story. Routes come from the
area table in [console areas](../architecture/console-areas.md). When no TODO is left, copy the story and chat script
into `scripts/videos/stories/` and the seed stub into `scripts/videos/teams/`.

The rehearsal reads an `agent` section, or for a story about a workflow a `workflow` section
([Write a story](demo-videos.md#write-a-story)); `scripts/videos/rehearse.py` stops a story with neither. The draft
leaves the section as a comment for you to fill in.

## Record

1. `make video-rehearse STORY=<series>` builds the agent, chats with it on the real model and stamps a clean story.
2. `make video STORY=<series>` records every video, or one with `N=3`. It is refused without a stamp for the current
   story text.
3. `make video-check STORY=<series>` scans the files for leaks and findings, and builds contact sheets to read by eye.
   `make video` runs it; run it alone after a recording.
4. `make video-publish STORY=<series>` copies the checked files to `docs/media`.

`make video-clean STORY=<series>` lists what a take left on the team and deletes it with `CONFIRM=1`.

## When a step fails

| What you see | Fix |
|---|---|
| `no team file` from the seed | The name after `--team` must match a file in `scripts/videos/teams/` |
| `make video` is refused | Run `make video-rehearse` again after any edit to the story, its chat script or its instructions |
| `make video-check` reports a finding | Read the line, fix the story or the product, or list a known finding in `<series>.known.yaml` with a reason |
| The take fails on a step | Open the `.fail.png` beside the recording |
