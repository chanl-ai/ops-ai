#!/usr/bin/env bash
# Runs inside a cloud box: the one place that decides whether the box's `make up` stack in ~/ops-ai is up, and starts it.
# scripts/sprite-lane.sh sends it on stdin: in front of box-setup.sh, which calls `box_stack_up start`, and on its own
# with `ensure` before a use-case run, which starts the stack only when it is down.
#
#   bash -s ensure <box-stack.sh   start the stack if it is not up, else leave it running
#   bash -s start  <box-stack.sh   start it whatever its state (setup, after an install or a reset)
#   bash -s side   <box-stack.sh   only start the side services a sleep or restart left stopped (box-usecases, box-walk)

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

# Sent on its own (not in front of box-setup.sh): act on the mode given.
if [ -n "${1:-}" ]; then
  cd ~/ops-ai || exit 1
  export PATH="$HOME/box/bin:/usr/lib/postgresql/18/bin:$PATH" UV_PYTHON=3.12 OPS_INFRA=external
  if [ "$1" = side ]; then box_side_up; exit $?; fi
  box_stack_up "$1"
  exit $?
fi
