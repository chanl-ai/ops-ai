# Risk team lab

Status: prototype, added 2026-12-07. Runs on staging only. No product code imports it.

The risk team lab shows a bank's risk team what Ops AI could do for them, using a made-up bank (Harborline) and made-up
data. It lives in `experiments/` and is served by staging at `/risk-lab`, behind its own password.

## What it serves

| Path under `/risk-lab` | What | Source |
|---|---|---|
| `/` | The home page: a Risk team section and a Documents section | `experiments/risk-team/lab/server.py` |
| `/screens/` | The risk screens: register, reviews, evidence, drafting, releases | `experiments/risk-team/pages/screens/` |
| `/prototype/` | The clickable risk assessment prototype | `experiments/risk-team/pages/prototype/` |
| `/deck/` | The deck, one slide per frame | `experiments/risk-team/pages/deck/project/` |
| `/generate` | A form that runs one of three generators on input you can edit | `experiments/risk-team/lab/jobs.py` |
| `/split-view/` | The document split-view mocks | `experiments/documents-split-view/split-view/` |
| `/reading-bake-off/` | The reading bake-off results | `experiments/documents-split-view/reading-bake-off/` |

The generators each have their own page: [proposal-spec](risk-team-lab/proposal-spec.md),
[deck-blocks](risk-team-lab/deck-blocks.md), [deck-html](risk-team-lab/deck-html.md) and
[doc-generation](risk-team-lab/doc-generation.md).

## How staging runs it

| Piece | Where | What it does |
|---|---|---|
| Process | `deploy/fly/processes.toml` `[process.risklab]` | `lab/server.py` on 127.0.0.1:8790, started before Caddy, with no ready gate |
| Route | `deploy/fly/risk-lab.caddy`, imported by `deploy/fly/Caddyfile` | `/risk-lab` and `/risk-lab/*` go to the lab with the prefix kept. `deploy/fly/env.sh` sets `OPS_PROXY_LAB_ROUTES` to this file only when both secrets are set; unset, the import matches no file, so the proxy image (compose, Kubernetes), the boxes and a Fly machine without the secrets have no route and answer the console's 404 |
| User and password | the `OPS_RISK_LAB_USER` and `OPS_RISK_LAB_KEY` secrets | Withheld from every other process. `deploy/fly/env.sh` sets each to empty when unset |
| Image | `deploy/fly/Dockerfile`, `runtime` stage | Adds LibreOffice Writer, Impress and Calc (pinned as the converter stage pins them), Chromium, and the generators' fonts; the `risklab-deps` stage installs the two node packages |

The process host has no memory cap per process. The 4 GB staging machine is shared with the services, so the lab runs
one job at a time.

## The flag

The two secrets are the lab's on and off switch. `credentials()` in `experiments/risk-team/lab/server.py` is the one
place that reads them; the lab is a standalone script, so it has no service settings class.

| State | Where | What happens |
|---|---|---|
| Either one unset (the default) | production, and any install that does not set them | Caddy has no `/risk-lab` route, so the console answers 404; the lab process still starts and would answer 503 on its loopback port |
| Both set | Fly staging only, set from `staging-risk-lab.env` (`deploy/fly/staging-risk-lab.env.example`), which the smoke also reads | The lab asks for that user and password and serves its pages |

No deploy outside `deploy/fly` runs the lab. Nothing in the product imports or calls it: the only product-side pieces
are the staging route snippet and process above. `deploy/fly/check_caddyfile.sh --self-test` proves the route is
absent while `OPS_PROXY_LAB_ROUTES` is unset and present when it is set. The console's AI Risk area is a separate feature behind its own
`risk_area` flag and does not read the lab.

## The password gate

- With no user or no password set, the lab answers 503 to every page on its own port (Caddy has no route to it then). A missing secret never opens the site.
- Every request needs HTTP basic auth with that user and password. Without it, or with a wrong one, the lab answers 401
  with `WWW-Authenticate: Basic realm="Harborline risk lab"`, so the browser asks once and resends it after that.
- The user and password are compared in constant time. The password is never logged.
- A failed try (a request that sent a wrong `Authorization` header; a browser's first request without one does not
  count) waits a fixed delay, then answers 401, and logs one line with the user name it sent and the client address.
  Behind Caddy the address is the `Fly-Client-IP` header that Fly Proxy adds; it is read only when the connection
  comes from loopback. Fly does not document that it replaces a value the caller sent, and a caller on Fly's private
  network reaches Caddy without Fly Proxy and can name any address, so the per-caller count alone does not stop a
  caller who changes address. The count over all callers below does.
- Failures are counted per caller: an IPv4 address, or an IPv6 /64 (one ordinary allocation, whose holder picks the
  low 64 bits freely). After too many from one caller within the window, that caller gets 429 with `Retry-After` for
  the lock-out time, even with the right password.
- After too many failures from all callers together within the window, every sign-in gets 429 for the lock-out time,
  and the lab logs one warning line when that happens. This holds when the caller rotates addresses. A caller that
  signed in with the right key within the window is the exception: only its own count can refuse it, so wrong tries
  from other callers cannot lock the key holder out. A holder who has been idle for longer than the window loses that
  until the lock-out ends. While the lock holds, the key is not checked for anyone else, so rotating addresses still
  gives no way to keep guessing.
- The exemption belongs to a caller address (an IPv4 address or an IPv6 /64), not to the key or a session. Anyone who
  reaches the lab under the holder's address can borrow it: a caller behind the same NAT or in the same /64, a caller
  on Fly's private network, or a caller who sends a `Fly-Client-IP` header if Fly Proxy leaves one in place. That
  caller is still bound by the per-caller lock, and no key is exposed by it.
- Each table (counts, locks and sign-ins) holds at most 10,000 callers. When one fills, the tenth that matters least
  is dropped: the lowest counts, the locks that expire soonest, the oldest sign-ins. A count building toward a lock is
  never cleared by a flood of new callers. The tables live in the lab process and start empty on restart.
- Both limits are at most 10,000: a larger `OPS_RISK_LAB_MAX_FAILS_ALL` or `OPS_RISK_LAB_MAX_FAILS` counts as 10,000,
  so a very high value never switches a lock off, and no list of failures grows past that.
- The lab refuses to start when `OPS_RISK_LAB_MAX_FAILS`, `OPS_RISK_LAB_MAX_FAILS_ALL`, `OPS_RISK_LAB_FAIL_WINDOW_S` or
  `OPS_RISK_LAB_LOCK_S` is not a positive finite number, or `OPS_RISK_LAB_FAIL_DELAY_S` is not a finite number of 0 or
  more. Negative values, `nan`, `inf` and text are refused for all five, and 0 for the first four. It exits with a
  fixed line that names the setting and never its value. An unset or empty setting uses its default.

| Setting | Default | What it sets |
|---|---|---|
| `OPS_RISK_LAB_FAIL_DELAY_S` | 0.5 | Seconds each failed try waits before its 401 (0 or more) |
| `OPS_RISK_LAB_MAX_FAILS` | 10 | Failures from one caller that lock that caller out (at most 10,000) |
| `OPS_RISK_LAB_MAX_FAILS_ALL` | 100 | Failures from all callers together that lock every sign-in out (at most 10,000) |
| `OPS_RISK_LAB_FAIL_WINDOW_S` | 600 | Seconds over which those failures are counted, and how recently a caller must have signed in to be let past the lock over all callers |
| `OPS_RISK_LAB_LOCK_S` | 900 | Seconds a caller, or every sign-in, is refused once locked out |

Parser and library error text (YAML, JSON, LibreOffice, Chromium) and the reason an input was refused go to the
lab's log. The page gets a fixed sentence per case: the input was refused, it is too large, another job is running, a
tool is missing, the time limit passed, or check the input. `http.server`'s own error pages (an unknown method, an
address that is too long) answer with one fixed sentence too.

## What keeps the Generate form safe

| Risk | Check | Test in `experiments/risk-team/lab/tests/test_lab.py` |
|---|---|---|
| A spec reads a file outside the samples | Each `data:` path must name a file in the job's copy of `data/` | `test_spec_data_paths_stay_in_the_sample_folder` |
| A deck embeds a server file | `image` must be inside the job folder; `icon` must be a lucide name | `test_deck_image_outside_the_job_is_refused` |
| Large input | 64 KB, answered 413 | `test_input_over_64_kb_is_refused` |
| Jobs pile up | One job at a time; a second answers 429 | `test_second_job_waits_for_the_first` |
| A job runs forever | 60 seconds for the whole job, then its process group is killed | `test_job_over_the_time_limit_is_killed_with_its_children` |
| Template text runs code | The fillers look up dotted paths only (no eval, no template engine) | `test_template_text_cannot_run_code` |
| Secrets reach a job | The child gets PATH, HOME, TMPDIR, LANG and the font and Chromium paths only | reviewed in `jobs.py` `_child_env` |

Jobs also get a CPU-time limit (120 s) and a file-size limit (200 MB); their folders are removed after 30 minutes.
There is no process-count limit: `RLIMIT_NPROC` counts every process of the user, which on staging includes the
services.

`make checks` runs `test_lab.py` (the `risk-lab` check, `make/checks.mk`). Where `CHROMIUM_PATH` is unset, as in CI, the
`[proposal]` sample case is left out because it prints through Chromium.

## Run it locally

```sh
cd experiments/risk-team && npm ci --ignore-scripts && cd ../..
OPS_RISK_LAB_USER=risk OPS_RISK_LAB_KEY=pick-one CHROMIUM_PATH=/path/to/chromium uv run python -B experiments/risk-team/lab/server.py
```

Open `http://127.0.0.1:8790/risk-lab/` and sign in as `risk` with `pick-one`. Generate needs LibreOffice on the PATH, so run it in the staging
image for a full check: `docker build -f deploy/fly/Dockerfile --target runtime -t ops-ai-runtime:lab .`, then run the
image with `python -B /app/experiments/risk-team/lab/server.py` as its command and the user and password in its environment.
