# Releasing

Status: current (decided 2026-12-02: release branches end). Feature pull requests merge into `develop` through the merge
queue. A release candidate is a tag `vX.Y.Z-rc.N` on a `develop` commit; staging deploys that tag; the pull request into
`main` carries exactly that commit, from the pointer branch `rc/X.Y.Z`, which is deleted once `main` is tagged `vX.Y.Z`.
There is no merge-back. A short `release/<version>` branch cut from an rc tag is allowed for fixes after develop moves (decided 2026-12-03). A hotfix is a `hotfix/<what>` branch from the newest tag into `main`, and the same fix merges into
`develop` by its own pull request the same day. What runs on which event is in [Delivery](../architecture/delivery.md).
`make release-doctor` checks the flow stays one path (`LIVE=1` also reads GitHub).

## The five steps

| Step | Who | Command | What fires |
|---|---|---|---|
| 1. Version | Maintainer | `make release-start V=X.Y.Z` (preview), then `DRY=0` | Pushes `chore/release-X-Y-Z` with one commit on develop's tip that sets `deploy/release/version`, both SDK versions and the folded changelog, and opens its pull request into `develop`, which merges through the queue like any other. Refuses while an `rc/*` or `hotfix/*` branch exists, when `vX.Y.Z` exists or is not above the newest tag, when develop's tip has no green run, or when the pull request is open already. A hotfix: `make hotfix-start V=X.Y.Z NAME=<what>` from the newest tag, into `main` |
| 2. Candidate | Maintainer | `make release-rc V=X.Y.Z` (preview), then `DRY=0`; `AT=<commit>` names another develop commit | Tags the commit `vX.Y.Z-rc.N` (a rerun on the same commit reuses its tag), starts `deploy-staging.yml` for the tag, moves `rc/X.Y.Z` to it (fast-forward only) and opens the pull request `release: X.Y.Z` into `main`, or updates the open one. Refuses a commit that is not on `develop`, whose version file is not X.Y.Z, or that has no green run. An rc tag publishes nothing |
| 3. Test | Automatic | none | The push of `rc/X.Y.Z` runs every job of `ci.yml` with `release-proof` and `release-security.yml`. The pull request into `main` starts no second run: its `release-gate` checks that the head is the commit of a `vX.Y.Z-rc.N` tag, waits for that push run (up to 150 minutes) and passes only when its `release-proof` and the tag's staging deploy both succeeded. A fix is a pull request into `develop`, then `make release-rc` again on the new commit |
| 4. Finish | Owner | Click merge on the pull request | `release-finish.yml` tags the merge commit `vX.Y.Z` (the version in `deploy/release/version` on `main`; it refuses when the branch name differs), starts `sdk-publish.yml` and `release-images.yml` on the tag and deletes `rc/X.Y.Z` |
| 5. Hotfix into develop | Maintainer | a pull request into `develop` | Only after a hotfix: the same change, through the queue, the same day. `make release-doctor LIVE=1` names a change of `main` that `develop` lacks |

While an `rc/*` or `hotfix/*` branch exists, a push to `develop` still runs its checks and the staging job is skipped with a
notice naming the branch, so the candidate on staging is not overwritten. The branch's deletion ends the freeze.

## Versions and tags

| Name | Meaning |
|---|---|
| `deploy/release/version` | The version a checkout installs; equals both SDK versions on every branch (`make release-doctor`) |
| `vX.Y.Z` | The merge commit on `main`. Starts SDK publishing and image builds. Never moved |
| `vX.Y.Z-rc.N` | A candidate: a commit on `develop`. Publishes nothing. `rc/X.Y.Z` points at the newest one |
| Publishing | A tag builds and checks the images and SDKs but pushes nothing until the variables `IMAGES_PUBLISH` and `SDK_PUBLISH` are 1 (images also need write access of the repository to the ghcr packages) |

## Plugins in the image

This section is for the maintainer who cuts a release. The release image carries the plugins pinned in the repository, and a laptop or a cloud development machine can follow the same list.

### Pin a plugin in the image

The release image can carry plugins of its own, in `/app/plugins`, which is its `OPS_PLUGINS_DIR`. It bakes in the
plugins pinned in `deploy/plugins.json`. That list is empty today, so a release image holds no plugin until
you install one or mount a folder at `OPS_PLUGINS_DIR`. Each pin names a GitHub repository, a full commit, the plugin's
folder in it and the sha256 digest of that folder:

```json
{"source": "https://github.com/chanl-ai/ops-ai-plugins", "ref": "<40-character commit>", "path": "plugins/salesforce",
 "sha256": "<64-character digest>"}
```

The image build fetches each commit as a tarball, checks the plugin folder against its digest before it installs
anything, validates the plugin as `opsai plugin install` does, and stops on any problem. A pin with no digest, or a
download whose folder differs from its digest, stops the build, so a swapped or altered archive never reaches an image.
The digest covers each file's path and bytes rather than the archive, so it does not change when GitHub recompresses a
tarball. A branch or tag is refused, so an image built twice from the same commit holds the same plugins.

To ship a newer plugin, run `make plugins-bump`, which writes the commit and the digest together. Review the plugin's
change between the two commits and rebuild the image. To bake the pinned plugins into a folder yourself, run
`uv run python deploy/images/bake_plugins.py --into ./plugins`.

### Keep every machine on one list

`deploy/plugins.json` is the one list of plugins for the image, a laptop and a cloud development machine (a box, started with `make box-up`). These commands keep the
plugins folder equal to that list:

| Command | What it does |
|---|---|
| `make plugins-sync` | Puts the pinned plugins into `OPS_PLUGINS_DIR` (by default the main checkout's `plugins/`). Plugins that are already there and were not put there by this command move to `plugins.bak-<date>/`, and are never deleted. `make box-up` runs it in a box |
| `make plugins-sync PLUGINS_DEV=../ops-ai-plugins` | Links the plugin folders of a working copy instead of the pinned commit, so an edit shows after the next restart. Run `make plugins-sync` without `PLUGINS_DEV` to go back to the pinned ones |
| `make plugins-bump` | Moves every pin to the current main of the plugins repository and prints the old and new commit for each plugin. `REF=<branch\|tag\|sha>` moves to that instead. The file always records the full commit and the plugin folder's sha256 digest at it |

Restart the tools and kb services after a sync. The staging deploy (`make stg-deploy`) checks the running app and fails
unless the plugins in its `OPS_PLUGINS_DIR` match `deploy/plugins.json` by id and version (see
[Fly staging](fly-staging.md)).

## When something is stuck

| Symptom | Command |
|---|---|
| The pull request merged but there is no tag, or `rc/X.Y.Z` still exists | `gh workflow run release-finish.yml -f branch=rc/X.Y.Z`; a rerun validates and keeps a tag that already exists, starts the publish workflows only for a tag it made, and deletes the branch whenever the tag is good |
| A label did not start a run (`ci:full`) | Labels start no run; push, or `make gha-verify BRANCH=<branch>` |
| A release pull request into `main` is blocked | The required check is `release-gate` (the maintainer adds it to the protection of `main`); `ci-ok` does not wait for the push run |
| `release-gate` says the head is not a candidate | Someone pushed to `rc/X.Y.Z`, or its tag is not on `develop`. `make release-rc V=X.Y.Z` fast-forwards it to a newer tagged develop commit; when that is refused, delete `rc/X.Y.Z` (`git push origin :rc/X.Y.Z`) and run it again |
| `release-gate` finds no staging deploy | The deploy `make release-rc` started for the tag failed or did not start: run `make release-rc V=X.Y.Z DRY=0` again (it reuses the tag), then re-run the gate |
| `main` has a hotfix `develop` lacks | Open a pull request into `develop` that merges the hotfix branch, or cherry-pick the commit `make release-doctor LIVE=1` names |
| Staging shows the wrong build | `make stg-deploy-ci REF=vX.Y.Z-rc.N`; `STAGING_HOLD` and the freeze are in [Staging](fly-staging.md) |
| `release-start` or `release-rc` refuses | The message names the reason: another branch, an existing tag, a version not above the newest tag, a version file that differs, or a red commit |
| The tag push worked but nothing published | `gh workflow run sdk-publish.yml --ref vX.Y.Z` and `release-images.yml` the same way |

## Checks

`make release-doctor` runs in `make checks`: no guide, workflow, target or agent file names a removed path (a step of the
old flows, a release branch or a merge-back); `deploy/release/version` equals both SDK versions; this page lists exactly
the release targets that exist. With `LIVE=1` (the release manager's tick) it also reads GitHub: at most one rc or hotfix
branch, matching its version file; the newest tag is on `main`; `develop` holds every change of `main`; `release-gate`
is required on `main`. Each failure prints one line and the command that fixes it.

The release package a client installs is built from the tag: [Release package](release-package.md).
