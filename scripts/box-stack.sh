#!/usr/bin/env bash
# Runs inside a cloud box: the one place that decides whether the box's `make up` stack in ~/ops-ai is up, and starts it.
# scripts/sprite-lane.sh sends it on stdin: in front of box-setup.sh, which calls `box_stack_up start`, and on its own
# with `ensure` before a use-case run, which starts the stack only when it is down.
#
#   bash -s ensure <box-stack.sh   start the stack if it is not up, else leave it running
#   bash -s start  <box-stack.sh   start it whatever its state (setup, after an install or a reset)
#   bash -s side   <box-stack.sh   only start the side services a sleep or restart left stopped (box-usecases, box-walk)
#   bash -s flags  <box-stack.sh   write OPS_FLAGS and OPS_RISK_SOURCE into .env and restart the stack if they changed
#                                  (box-walk)
#   bash -s browser <folder> <box-stack.sh   install the Chromium the checkout in <folder> (relative to the box's home)
#                                            asks for; box-usecases runs it for uc. It never starts the stack.
#   BOX_LOCAL_PORT=5N00 bash -s dev <box-stack.sh   serve the console from the dev server with a polling file watcher at
#                                            the local address (a second routing proxy on that port; the Mac forwards the
#                                            port, make box-open); restarts only the console (make box-dev)
#   bash -s prod <box-stack.sh               undo dev: the production console, the public address, the second proxy
#                                            stopped; box-setup.sh (box-branch, box-reset) leaves the box in this mode too

# Up means every row of `make health` that has a port answers ok, the app answers 200, and the worker's process is
# running (its row has no port: `worker - - running`). `make health` itself also fails on a background loop whose first
# tick met a database the migrations were still building; the loops tick again within seconds, so those rows do not
# count against the stack.
box_stack_healthy() {
  BOX_HEALTH_RC=0
  make -s health >"$HOME/box/health.log" 2>&1 || BOX_HEALTH_RC=$?
  local bad
  bad=$(grep -E '^ +[a-z]+ +[0-9]+ ' "$HOME/box/health.log" | grep -vc ' ok (' || true)
  [ "$bad" = 0 ] && grep -q ' ok (200)' "$HOME/box/health.log" &&
    grep -Eq '^ +worker +- +- +running' "$HOME/box/health.log"
}

# The side services (postgres, opa, the mail and bank fakes, the proxies) are services box-setup.sh defined with
# sprite-env. `make box-stop` stops them with the stack, and `make up` (OPS_INFRA=external) never starts them, so a
# start brings back each one that is stopped and waits for the box's PostgreSQL before `make up` migrates.
box_side_up() {
  command -v sprite-env >/dev/null 2>&1 || return 0
  local s pg=0
  for s in $(sprite-env services list 2>/dev/null | grep -o '"name": *"[^"]*"' | cut -d'"' -f4); do
    [ "$s" = postgres ] && pg=1
    sprite-env services get "$s" 2>/dev/null | grep -q '"status": *"running"' && continue
    sprite-env services start "$s" >/dev/null 2>&1 || echo "box: could not start $s" >&2
  done
  [ "$pg" = 1 ] || return 0
  for _ in $(seq "${BOX_SIDE_WAIT:-40}"); do pg_isready -q -h 127.0.0.1 -p 5432 && return 0; sleep 1; done
  echo "the box's postgres did not become ready" >&2
  return 1
}

# Disk syncs on the box take 50 to 200 ms (a commit 49 ms, CREATE DATABASE 13 s, DROP DATABASE 15 s) and its database
# holds scratch data a reset rebuilds, so syncing is switched off before a use-case run (`ensure` only). It is not in
# `start`: box-base runs setup, stops the stack and checkpoints the database files, and those must stay synced. The
# setting lives in postgresql.auto.conf, which the reset at the start of box-base drops with the cluster. Each setting
# is its own -c because ALTER SYSTEM is refused inside a multi-statement string. A psql that cannot connect changes
# nothing; the stack check reports a database that is down.
box_db_unsynced() {
  pg() { PGPASSWORD=ops PGCONNECT_TIMEOUT=5 psql -h 127.0.0.1 -U ops -d postgres "$@"; }
  [ "$(pg -tAc "show fsync" 2>/dev/null)" = on ] || return 0
  pg -qc "ALTER SYSTEM SET fsync = off" -c "ALTER SYSTEM SET synchronous_commit = off" \
    -c "ALTER SYSTEM SET full_page_writes = off" -c "SELECT pg_reload_conf()" >/dev/null 2>&1 || true
}

# Chromium for the ui use cases, as the Playwright of the checkout in <folder> asks for it; kept in ~/.cache, so the
# base checkpoint carries it. Installed only when a folder that Playwright's own dry run names is missing: a Chromium of
# an older revision in the cache does not satisfy a newer Playwright, which then fails at launch. A dry run that fails or
# names no folder is a failure, never a cache with nothing missing. box-setup.sh calls it for ~/ops-ai and box-usecases
# for ~/uc, whose branch can want another revision. Returns non-zero with its own message; the caller decides to stop.
box_browser() { # <checkout folder>
  local dir=$1 dry places place missing=
  if ! dry=$(cd "$dir" && pnpm --filter @ops-ai/usecase-runner exec playwright install --dry-run chromium 2>&1); then
    printf '%s\n' "$dry" | tail -10 >&2
    echo "box: playwright in $dir could not say where its browsers go (its dry run failed, output above)" >&2
    return 1
  fi
  places=$(printf '%s\n' "$dry" | sed -n 's/^ *Install location: *//p')
  if [ -z "$places" ]; then
    printf '%s\n' "$dry" | tail -10 >&2
    echo "box: playwright's dry run in $dir named no install location, so what it needs is unknown (output above)" >&2
    return 1
  fi
  for place in $places; do [ -d "$place" ] || missing=1; done
  if [ -z "$missing" ]; then
    echo "browser: present, as $dir's playwright asks"
    return 0
  fi
  mkdir -p "$HOME/box"
  if ! (cd "$dir" && pnpm --filter @ops-ai/usecase-runner exec playwright install --with-deps chromium) \
    >"$HOME/box/browser.log" 2>&1; then
    tail -10 "$HOME/box/browser.log" >&2
    echo "box: chromium install failed in $dir (log ~/box/browser.log)" >&2
    return 1
  fi
  echo "browser: installed what $dir's playwright asks for"
}

# start: run `make up`; ensure: only when the stack is not up. Prints "stack: up", or the end of the start's log and
# fails. Called from ~/ops-ai.
box_stack_up() {
  if [ "${1:-start}" = ensure ]; then
    if box_stack_healthy; then echo "stack: up"; return 0; fi
    echo "stack: down, starting it"
  fi
  box_side_up || return 1
  if ! make -s up AUTH=platform DEMO_MODEL=fake >"$HOME/box/up.log" 2>&1; then
    sleep "${BOX_STACK_SETTLE:-30}"
    if ! box_stack_healthy; then
      tail -25 "$HOME/box/up.log" >&2
      return 1
    fi
    # make up stops at its own health check while a loop's first tick still fails; after the settle that is gone.
    if [ "$BOX_HEALTH_RC" != 0 ]; then
      printf '[box] warning: background loops still report an error; every service answers (log %s)\n' \
        "$HOME/box/health.log" >&2
    fi
  fi
  echo "stack: up"
}

# The install flags a walk or branch asked for (OPS_FLAGS, OPS_RISK_SOURCE) into ./.env, which make/env.mk reads on
# every make run. An empty value removes the line an earlier run wrote, so each run gets the flags it asks for and a
# box keeps no flag nobody typed. Returns 0 when the file changed (the stack reads .env at start, so the caller
# restarts it then and only then), 1 when it did not, and 2 for a value make would misread (a newline, `#`, `$(`):
# the file is then left as it was.BOX_FLAGS_BEFORE=
box_env_flags() {
  local flag after
  for flag in OPS_FLAGS OPS_RISK_SOURCE; do
    case "${!flag:-}" in
      *[!A-Za-z0-9_,.:-]*)
        echo "box-stack: $flag may hold only letters, digits and _ , . : -; .env left as it was" >&2
        return 2
        ;;
    esac
  done
  touch .env
  BOX_FLAGS_BEFORE=$(grep -E '^(OPS_FLAGS|OPS_RISK_SOURCE)=' .env || true)
  sed -i '/^OPS_FLAGS=/d;/^OPS_RISK_SOURCE=/d' .env
  [ -z "${OPS_FLAGS:-}" ] || printf 'OPS_FLAGS=%s\n' "$OPS_FLAGS" >>.env
  [ -z "${OPS_RISK_SOURCE:-}" ] || printf 'OPS_RISK_SOURCE=%s\n' "$OPS_RISK_SOURCE" >>.env
  after=$(grep -E '^(OPS_FLAGS|OPS_RISK_SOURCE)=' .env || true)
  [ "$BOX_FLAGS_BEFORE" != "$after" ] || return 1
}

# The lines of .env that decide how the console is served, rewritten without sed -i (GNU and BSD sed disagree on it).
box_env_drop() { # <extended regex of the lines to drop>
  local tmp=.env.$$
  sed -E "/$1/d" .env >"$tmp" && mv -f "$tmp" .env
}

# The second routing proxy of dev mode: the box's own Caddyfile (deploy/fly/Caddyfile) on the local port, beside the
# public one on 8082. The page's API calls go to OPS_PUBLIC_ORIGIN/api/<service>, which in dev mode is
# http://localhost:<port>, the Mac's end of the forwarded port. A box without sprite-env (the tests) has no services.
BOX_DEV_PROXY=0
box_dev_proxy() { # up <port> | down
  command -v sprite-env >/dev/null 2>&1 || return 0
  local file=$HOME/box/svc/dev-proxy.sh
  if [ "$1" = down ]; then
    sprite-env services stop dev-proxy >/dev/null 2>&1 || true
    return 0
  fi
  mkdir -p "$HOME/box/svc"
  printf '#!/usr/bin/env bash\nset -e\nexport PATH="%s"\nexport OPS_PUBLIC_PORT=%s\nexec caddy run --config %s/ops-ai/deploy/fly/Caddyfile --adapter caddyfile\n' \
    "$PATH" "$2" "$HOME" >"$file"
  chmod +x "$file"
  if sprite-env services get dev-proxy >/dev/null 2>&1; then
    sprite-env services restart dev-proxy >/dev/null 2>&1 || sprite-env services start dev-proxy >/dev/null 2>&1 || true
  else
    sprite-env services create dev-proxy --cmd bash --args "$file" --no-stream >/dev/null 2>&1 || return 1
  fi
  BOX_DEV_PROXY=1
}

# dev: the dev console with a polling watcher (a Sprite's file system does not tell next dev about a saved file) behind
# the local address; prod: what box-setup.sh leaves, the production build behind the public one. The public address a
# dev run replaced is kept in ~/box/public-origin, so prod finds it again without being told. Called from ~/ops-ai.
box_console_mode() { # dev|prod
  local mode=$1 port=${BOX_LOCAL_PORT:-} old origin
  if [ "$mode" = dev ]; then
    case "$port" in
      '' | *[!0-9]*)
        echo "box-stack: dev needs BOX_LOCAL_PORT, the port the Mac forwards (5N00)" >&2
        return 2
        ;;
    esac
  fi
  touch .env
  mkdir -p "$HOME/box"
  if [ "$mode" = dev ]; then
    old=$(sed -n 's/^OPS_PUBLIC_ORIGIN=//p' .env | tail -1)
    case "$old" in '' | http://localhost:*) ;; *) printf '%s\n' "$old" >"$HOME/box/public-origin" ;; esac
  fi
  box_env_drop '^(OPS_CONSOLE_MODE|OPS_CONSOLE_POLL|OPS_PUBLIC_ORIGIN)='
  if [ "$mode" = dev ]; then
    # Compiling each page on its first visit takes 10 to 20 seconds on a box; a build costs that time once, up front.
    if [ "${BOX_DEV_BUILT:-}" = 1 ]; then printf 'OPS_CONSOLE_MODE=prod\n' >>.env
    else printf 'OPS_CONSOLE_MODE=dev\nOPS_CONSOLE_POLL=1\n' >>.env; fi
    printf 'OPS_PUBLIC_ORIGIN=http://localhost:%s\n' "$port" >>.env
    box_dev_proxy up "$port" || { echo "box-stack: could not define the second routing proxy" >&2; return 1; }
  else
    origin=${OPS_PUBLIC_ORIGIN:-$(cat "$HOME/box/public-origin" 2>/dev/null || true)}
    printf 'OPS_CONSOLE_MODE=prod\n' >>.env
    [ -z "$origin" ] || printf 'OPS_PUBLIC_ORIGIN=%s\n' "$origin" >>.env
    box_dev_proxy down
  fi
  # The services keep running; only the console is served the other way, so its start reads the lines above.
  box_stack_up ensure >/dev/null || return 1
  make -s restart SVC=console >"$HOME/box/console-mode.log" 2>&1 || { tail -15 "$HOME/box/console-mode.log" >&2; return 1; }
  # next dev compiles a page when it is first asked for; the first answer of the local address is the proof it serves.
  if [ "$mode" = dev ] && [ "$BOX_DEV_PROXY" = 1 ]; then
    for _ in $(seq "${BOX_DEV_WAIT:-240}"); do
      curl -fs -o /dev/null "http://127.0.0.1:$port/login" && { echo "console: $([ "${BOX_DEV_BUILT:-}" = 1 ] && echo "built pages" || echo "dev mode") at http://localhost:$port"; return 0; }
      sleep 1
    done
    echo "box-stack: the local address did not answer within ${BOX_DEV_WAIT:-240}s (log $HOME/box/console-mode.log)" >&2
    return 1
  fi
  echo "console: $mode mode"
}

# Sent on its own (not in front of box-setup.sh): act on the mode given.
if [ -n "${1:-}" ]; then
  # A box that slept comes back with its background loops hours late; health then only warns on them.
  export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 OPS_INFRA=external OPS_HEALTH_BACKGROUND=warn
  case "$1" in
    browser)
      cd ~ && cd "${2:?usage: bash -s browser <folder> <box-stack.sh}" || exit 1
      export CI=true
      box_browser "$PWD"
      exit $?
      ;;
    ensure | start | side | flags | dev | prod) ;;
    # An unknown word would otherwise reach box_stack_up and start the stack.
    *) echo "box-stack.sh: unknown mode '$1' (ensure, start, side, flags, dev, prod or browser)" >&2; exit 2 ;;
  esac
  cd ~/ops-ai || exit 1
  # A caller that names the flags (even empty) wants them in .env before the stack is checked: ensure becomes flags,
  # which checks the stack too.
  if [ "$1" = ensure ] && [ -n "${OPS_FLAGS+x}${OPS_RISK_SOURCE+x}" ]; then set -- flags; fi
  if [ "$1" = side ]; then box_side_up; exit $?; fi
  if [ "$1" = flags ]; then
    rc=0
    box_env_flags || rc=$?
    [ "$rc" != 2 ] || exit 2
    # Unchanged flags still need a running stack: an earlier walk may have left it down.
    if [ "$rc" = 1 ]; then box_stack_up ensure; exit $?; fi
    echo "stack: install flags changed, restarting it"
    make -s down KEEP_DB=1 >/dev/null 2>&1 || true
    if box_stack_up start; then exit 0; fi
    # The flags stay written: putting the old ones back left .env and the running stack disagreeing (a console that is
    # slow to build with the new flags fails make up's check while the stack comes up behind it). Wait for the stack
    # as box-dev waits for its console.
    for _ in $(seq "${BOX_DEV_WAIT:-240}"); do
      if box_stack_healthy; then echo "stack: up with the new install flags"; exit 0; fi
      sleep 1
    done
    echo "stack: not healthy ${BOX_DEV_WAIT:-240}s after starting with the install flags; the flags stay in .env (health: $HOME/box/health.log, start: $HOME/box/up.log)" >&2
    exit 1
  fi
  if [ "$1" = prod ]; then box_console_mode prod; exit $?; fi
  if [ "$1" = dev ]; then
    rc=0
    box_console_mode dev || rc=$?
    [ "$rc" = 0 ] && exit 0
    # A dev run that failed after it rewrote .env would leave the box serving a console that never came up, and the next
    # run's preview with it: the production lines go back (the console build behind them is the box's usual start).
    echo "box-stack: dev mode failed (exit $rc); putting the production console back" >&2
    box_console_mode prod >&2 || echo "box-stack: the production console did not come back; run make box-prod" >&2
    exit "$rc"
  fi
  [ "$1" != ensure ] || box_db_unsynced
  box_stack_up "$1"
  exit $?
fi
