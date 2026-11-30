# Releasing

Status: current. One flow, git flow: feature pull requests merge into `develop` through the merge queue; a release is a
`release/X.Y.Z` branch cut from `develop`, tested on staging, merged into `main` by one pull request, tagged `vX.Y.Z`
and merged back into `develop`. A hotfix is the same from the newest tag as `hotfix/<what>`. What runs on which event is
in [Delivery](../architecture/delivery.md); this page is the release. `make release-doctor` checks the flow stays one
path (`LIVE=1` also reads GitHub).

## The five steps

| Step | Who | Command | What fires |
|---|---|---|---|
| 1. Start | Maintainer | `make release-start V=X.Y.Z` (preview), then `DRY=0` | Pushes `release/X.Y.Z` from develop's tip with one commit that sets `deploy/release/version`, both SDK versions and the folded changelog, and opens the pull request `release: X.Y.Z` into `main`. Refuses while another `release/*` or `hotfix/*` exists, when `vX.Y.Z` exists or is not above the newest tag, or when develop's tip has no green run. A hotfix: `make hotfix-start V=X.Y.Z NAME=<what>` from the newest tag |
| 2. Test | Automatic | none | The push runs every job of `ci.yml`, `release-security.yml`, `codeql.yml` and the staging deploy with its click walk. The pull request into `main` starts no second run: its `release-gate` waits for the push run (up to 150 minutes) and passes only when that run's `release-proof` and staging deploy both succeeded. A fix is a pull request into the release branch: it runs the changed-files plan like one into `develop`, and its merge push runs every job again |
| 3. Candidate | Maintainer | `make release-rc` (preview), then `DRY=0` | Tags the branch tip `vX.Y.Z-rc.N` once its staging deploy and walk passed and prints the staging address. An rc tag publishes nothing |
| 4. Finish | Owner | Click merge on the pull request | `release-finish.yml` tags the merge commit `vX.Y.Z` (the version in `deploy/release/version` on `main`; it refuses when the branch name differs), starts `sdk-publish.yml` and `release-images.yml` on the tag, opens the merge-back pull request into `develop` and arms auto-merge so it enters the queue by itself, and deletes the release branch |
| 5. Merge-back | Automatic | none | A merge-back that changes no file against `develop` runs no CodeQL, no leak scan and no test job (`scripts/ci_trivial.py` reads the diff, not the branch name); one that carries any change runs its normal checks |

While a `release/*` or `hotfix/*` branch exists, a push to `develop` still runs its checks and the staging job is skipped
with a notice naming the branch, so the candidate on staging is not overwritten. The branch's deletion ends the freeze.

## Versions and tags

| Name | Meaning |
|---|---|
| `deploy/release/version` | The version a checkout installs; equals both SDK versions on every branch (`make release-doctor`) |
| `vX.Y.Z` | The merge commit on `main`. Starts SDK publishing and image builds. Never moved |
| `vX.Y.Z-rc.N` | A candidate on the release branch. Publishes nothing |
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
| The pull request merged but there is no tag, merge-back or deleted branch | `gh workflow run release-finish.yml -f branch=release/X.Y.Z`; a rerun validates and keeps a tag that already exists, starts the publish workflows only for a tag it made, continues a merge-back branch that exists, and deletes the release branch whenever the tag is good |
| A label did not start a run (`ci:full`) | Labels start no run; push, or `make gha-verify BRANCH=<branch>` |
| A release pull request into `main` is blocked | The required check is `release-gate` (the maintainer adds it to the protection of `main`); `ci-ok` does not wait for the push run |
| The merge-back pull request exists but is not armed | `gh pr merge --auto --merge <number>` |
| The merge-back conflicts (label `needs-merge`) | Merge `origin/develop` into `merge-back/<branch>` by hand and push, never a rebase |
| `main` has a release `develop` lacks | `gh workflow run release-finish.yml -f branch=<the merged branch>` opens the merge-back |
| Staging shows the wrong build | `make stg-deploy-ci REF=release/X.Y.Z`; `STAGING_HOLD` and the freeze are in [Staging](fly-staging.md) |
| `release-start` refuses | The message names the reason: another branch, an existing tag, a version not above the newest tag, or a red develop tip |
| The tag push worked but nothing published | `gh workflow run sdk-publish.yml --ref vX.Y.Z` and `release-images.yml` the same way |
| A hotfix must also reach the open release | Merge `origin/main` into the release branch with a pull request into it |

## Checks

`make release-doctor` runs in `make checks`: no guide, workflow, target or agent file names a removed path (a step of the
old flows); `deploy/release/version` equals both SDK versions; this page
lists exactly the release targets that exist. With `LIVE=1` (the release manager's tick) it also reads GitHub: at most
one release or hotfix branch, matching its version file; the newest tag is on `main`; `develop` holds `main`; no
merge-back pull request is unarmed. Each failure prints one line and the command that fixes it.

The release package a client installs is built from the tag: [Release package](release-package.md).
