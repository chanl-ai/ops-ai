# Demo videos (scripts/videos): a story file says what each video shows; these targets seed the team it films on, rehearse
# the agent against the real model, record the console, check the files and clean up. None of them starts, stops, resets
# or migrates the stack; they only call it. How it works: docs/guide/demo-videos.md.
.PHONY: video-seed video-rehearse video video-check video-clean video-scrub video-publish video-self-test

##@ Demo videos

# Where the seed, each series' rehearsal log and stamp, and the recordings go: beside the stack's other state, so a
# worktree films on the stack it shares.
VIDEO_RUN_DIR ?= $(OPS_RUN_DIR)/videos
VIDEO_PY ?= uv run --quiet python
export VIDEO_RUN_DIR VIDEO_PY

video-seed: ## Seed one team the stories film on, from scripts/videos/teams/<TEAM>.json (default wealth-desk; claims-ops for the claim stories); each team keeps its own seed: make video-seed [TEAM=wealth-desk|claims-ops] [SF=real|fake] [ORIGIN=<console url>]
	@$(VIDEO_PY) scripts/videos/demo_team.py --run-dir "$(VIDEO_RUN_DIR)" $(if $(ORIGIN),--origin "$(ORIGIN)") --team $(or $(TEAM),wealth-desk) seed --salesforce $(or $(SF),real)

video-rehearse: ## Build the story's agent through the API and chat with it on the real model, TIMES (default 2) times; a clean log stamps the story: make video-rehearse STORY=client-meeting-prep [TIMES=2]
	$(call need,STORY,STORY=client-meeting-prep)
	@$(VIDEO_PY) scripts/videos/rehearse.py run "$(STORY)" --run-dir "$(VIDEO_RUN_DIR)" --times $(or $(TIMES),2)

# The gate is the first line: a story that was not rehearsed twice since its last edit is refused before anything else
# runs. take.sh then cleans, scrubs and records each video, cleans again whatever happens, and checks the files.
video: ## Record the story's videos (N=3 for one) as mp4 under the run folder and print each one's findings count; refused until two clean rehearsals of the current story: make video STORY=client-meeting-prep [N=] [HEADED=1] [ORIGIN=<console url>] [BRAND=<brand file>] [PLAIN=1]
	@$(VIDEO_PY) scripts/videos/rehearse.py gate "$(STORY)" --run-dir "$(VIDEO_RUN_DIR)"
	@command -v ffmpeg >/dev/null || { echo "make video: ffmpeg is not installed (brew install ffmpeg); it makes the mp4" >&2; exit 1; }
	@VIDEO_HEADED="$(HEADED)" VIDEO_ORIGIN="$(ORIGIN)" VIDEO_BRAND="$(BRAND)" VIDEO_PLAIN="$(PLAIN)" bash scripts/videos/take.sh "$(STORY)" $(N)

video-check: ## Scan a recorded video's captions, frames and page text for paths, host names, user names and test leftovers, build its contact sheets and findings file, and fail on a bug or privacy finding the story does not list as known: make video-check STORY=client-meeting-prep [N=]
	$(call need,STORY,STORY=client-meeting-prep)
	@command -v ffmpeg >/dev/null || { echo "make video-check: ffmpeg is not installed (brew install ffmpeg)" >&2; exit 1; }
	@$(VIDEO_PY) scripts/videos/check_video.py "$(STORY)" --run-dir "$(VIDEO_RUN_DIR)" $(if $(N),--n $(N))

video-clean: ## List what the story made on its team (and [test] rows there), and delete it with CONFIRM=1; never touches the seed or another team: make video-clean STORY=client-meeting-prep [CONFIRM=1]
	$(call need,STORY,STORY=client-meeting-prep)
	@$(VIDEO_PY) scripts/videos/demo_team.py --run-dir "$(VIDEO_RUN_DIR)" $(if $(ORIGIN),--origin "$(ORIGIN)") clean "$(STORY)" $(if $(CONFIRM),--confirm)

video-scrub: ## Fail if the team's lists hold anything but the seed and what the story makes, so no stray row is filmed: make video-scrub STORY=client-meeting-prep
	$(call need,STORY,STORY=client-meeting-prep)
	@$(VIDEO_PY) scripts/videos/demo_team.py --run-dir "$(VIDEO_RUN_DIR)" $(if $(ORIGIN),--origin "$(ORIGIN)") scrub "$(STORY)"

video-self-test: ## Plant two outlines the recorder's overlay must refuse and its probes must report, and a control they must leave quiet (needs Chromium, no stack): make video-self-test
	@node scripts/videos/record.mjs --self-test

video-publish: ## Copy a story's checked mp4s to docs/media/<series>-<n>-<name>.mp4: make video-publish STORY=client-meeting-prep
	$(call need,STORY,STORY=client-meeting-prep)
	@$(VIDEO_PY) scripts/videos/check_video.py "$(STORY)" --run-dir "$(VIDEO_RUN_DIR)" --publish "$(ROOT)/docs/media"

.PHONY: video-story
video-story: ## Draft a story, chat script and seed from one series of a storylines page, with a TODO line for every step that names no console screen; files go in OUT (default: drafts in the run folder) and are never overwritten: make video-story FROM=<storylines.txt> [SERIES=2] [OUT=<dir>]
	$(call need,FROM,FROM=scripts/videos/examples/storylines.txt)
	@$(VIDEO_PY) scripts/videos/from_storyline.py "$(FROM)" $(if $(SERIES),--series "$(SERIES)") --out "$(or $(OUT),$(VIDEO_RUN_DIR)/drafts)"
