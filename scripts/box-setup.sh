#!/usr/bin/env bash
# Runs inside a cloud box (a Fly Sprite, no Docker): gets the checkout, installs, runs the side services as plain
# programs the box keeps running, seeds the demo data and brings the stack up behind one public address.
# Safe to run again: it wakes what is stopped and updates what is behind.
#
#   BRANCH=main            the branch to check out (a branch that is not on origin is refused)
#   SHA=<commit>           check out exactly this commit as BRANCH: the one scripts/box_gate.py found green (the branch on
#                          origin may have moved on since); empty fetches the branch's tip
#   BOX_RESET=1           wipe the database to the seeded state (make reset-db) before the stack starts
#   OPS_DATABASE_URL=...   use this database and start no local PostgreSQL (the setting that moves it outside the box)
#   OPS_PUBLIC_ORIGIN=...  the box's https address; read from the box itself when not given
#
# Called by scripts/box.sh, which copies it into the box. Progress is one line per step with its seconds.
set -euo pipefail

BRANCH=${BRANCH:-main}
SHA=${SHA:-}
REPO=${OPS_BOX_REPO:-$HOME/ops-ai}
BOX=$HOME/box
BIN=$BOX/bin
SVC=$BOX/svc
mkdir -p "$BIN" "$SVC" "$BOX/pg-run"

MAILPIT_VERSION=1.27.0
GREENMAIL_VERSION=2.1.3

step() { STEP_AT=$SECONDS; printf '[box] %s\n' "$*"; }
done_step() { printf '[box]   %ss\n' "$((SECONDS - STEP_AT))"; }
die() { printf '[box] %s\n' "$*" >&2; exit 1; }
declare -F box_stack_up >/dev/null || die "send scripts/box-stack.sh in front of this file (scripts/sprite-lane.sh does)"

export UV_PYTHON=3.12
export PATH="$BIN:/usr/lib/postgresql/18/bin:$PATH"
export CI=true

if [ -z "${OPS_PUBLIC_ORIGIN:-}" ]; then
  OPS_PUBLIC_ORIGIN=$(sprite-env info 2>/dev/null | grep -o 'https://[^ ]*' | head -1 | sed 's:/*$::')
fi
[ -n "$OPS_PUBLIC_ORIGIN" ] || die "no public address: pass OPS_PUBLIC_ORIGIN"
export OPS_PUBLIC_ORIGIN
EXTERNAL_DB=0
[ -n "${OPS_DATABASE_URL:-}" ] && EXTERNAL_DB=1

# ---- packages and the four stand-ins ---------------------------------------------------------------------------
step "system packages"
need=()
# ffmpeg: the recorded-walk use cases; tesseract with English and orientation data: document OCR and upright pages;
# pandoc: Word, HTML, ODT and RTF to Markdown for extraction (ops_documents.markdown); LibreOffice: the converter worker,
# which the box has no Docker to run as a container, so deploy/images/converter/server.py runs on it directly.
for p in postgresql postgresql-18-pgvector netcat-openbsd ffmpeg pandoc tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd libreoffice-writer libreoffice-impress libreoffice-calc fonts-liberation fonts-crosextra-carlito; do dpkg -s "$p" >/dev/null 2>&1 || need+=("$p"); done
if [ "${#need[@]}" -gt 0 ]; then
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${need[@]}" >/dev/null
  # The package starts its own cluster on 5432; the box runs its own below.
  sudo systemctl disable --now postgresql >/dev/null 2>&1 || true
  sudo pkill -x postgres >/dev/null 2>&1 || true
fi
done_step

step "side service programs"
fetch() { [ -s "$2" ] || { curl -fsSL "$1" -o "$2.part" && mv "$2.part" "$2"; }; }
fetch "https://repo1.maven.org/maven2/com/icegreen/greenmail-standalone/$GREENMAIL_VERSION/greenmail-standalone-$GREENMAIL_VERSION.jar" "$BIN/greenmail.jar"
if [ ! -x "$BIN/mailpit" ]; then
  curl -fsSL "https://github.com/axllent/mailpit/releases/download/v$MAILPIT_VERSION/mailpit-linux-amd64.tar.gz" | tar -xz -C "$BIN" mailpit
fi
done_step

# ---- the checkout ----------------------------------------------------------------------------------------------
step "checkout $BRANCH"
if [ ! -d "$REPO/.git" ]; then
  git clone -q https://github.com/chanl-ai/ops-ai.git "$REPO"
fi
cd "$REPO"
git fetch -q origin "${SHA:-$BRANCH}"
# The stack's stop reaches the console's pnpm parent but not the next-server child, which keeps serving the old build
# while the new branch's build rewrites .next under it: pages then name chunks the server no longer has ("Failed to load
# chunk" at /login). A branch change kills the console and removes its build, so the next start builds a clean one.
reset_console() {
  pkill -f 'next-server' || true
  pkill -f 'next start' || true
  rm -rf "$REPO/apps/console/.next"
}
CHECKOUT_MOVED=0
# The stack runs old code until it is stopped, so a branch change stops it first.
if [ "$(git rev-parse HEAD 2>/dev/null)" != "$(git rev-parse FETCH_HEAD)" ]; then
  CHECKOUT_MOVED=1
  if [ -x scripts/stack.sh ]; then OPS_INFRA=external make -s down KEEP_DB=1 >/dev/null 2>&1 || true; fi
fi
git checkout -q -f -B "$BRANCH" FETCH_HEAD
[ "$CHECKOUT_MOVED" = 1 ] && reset_console
git clean -fdq -e node_modules -e .venv -e .run -e .logs -e .data -e .next
done_step

step "opa"
# The version the compose project runs, so a box decides as a container does; a box that has another one replaces it.
OPA_VERSION=$(sed -n 's/.*openpolicyagent\/opa:\([0-9.]*\)$/\1/p' deploy/compose/compose.yaml)
[ -n "$OPA_VERSION" ] || die "deploy/compose/compose.yaml names no OPA version"
if [ "$({ "$BIN/opa" version 2>/dev/null || true; } | sed -n 's/^Version: //p')" != "$OPA_VERSION" ]; then
  curl -fsSL "https://github.com/open-policy-agent/opa/releases/download/v$OPA_VERSION/opa_linux_amd64_static" -o "$BIN/opa.part"
  chmod +x "$BIN/opa.part"
  mv "$BIN/opa.part" "$BIN/opa"
fi
done_step

step "caddy"
# The version the image ships, so a box routes as a deployment does; a box that has another one replaces it, with a
# release file that matches the release's own checksum list.
install_caddy() {
  CADDY_VERSION=$(sed -n 's/^FROM .*caddy:\([0-9][0-9.]*\)\(@sha256:[0-9a-f]*\)\{0,1\} AS caddy-image$/\1/p' deploy/fly/Dockerfile)
  [ -n "$CADDY_VERSION" ] || die "deploy/fly/Dockerfile names no caddy-image version"
  [ "$({ "$BIN/caddy" version 2>/dev/null || true; } | awk '{print $1}')" != "v$CADDY_VERSION" ] || return 0
  local release=https://github.com/caddyserver/caddy/releases/download/v$CADDY_VERSION
  local tar=caddy_${CADDY_VERSION}_linux_amd64.tar.gz new
  # One folder, emptied first, so a download that failed leaves no more than that behind.
  new=$BOX/caddy.new
  rm -rf "$new"
  mkdir "$new"
  curl -fsSL "$release/$tar" -o "$new/$tar"
  curl -fsSL "$release/caddy_${CADDY_VERSION}_checksums.txt" -o "$new/sums"
  if ! (cd "$new" && awk -v f="$tar" '$2 == f' sums | shasum -a 512 -c --status -); then
    rm -rf "$new"
    die "$tar does not match the release's checksum; the caddy in $BIN is left as it was"
  fi
  tar -xzf "$new/$tar" -C "$new" caddy
  mv "$new/caddy" "$BIN/caddy"
  rm -rf "$new"
}
install_caddy
done_step

step "install"
# pnpm comes from the version package.json pins; the shim goes beside the other box programs, since the box's global npm
# directory is not on a login shell's PATH.
corepack enable --install-directory "$BIN"
uv python install -q 3.12
make -s install >"$BOX/install.log" 2>&1 || { tail -15 "$BOX/install.log" >&2; die "install failed (log $BOX/install.log)"; }
done_step

step "browser"
# Chromium for the ui use cases, from box-stack.sh (sent in front of this file), the one copy of the step: box-usecases
# calls the same function for ~/uc.
box_browser "$REPO" || die "the browser step failed (above)"
done_step

# Some use cases call the plugins repository, which they look for beside the checkout.
[ -d "$HOME/ops-ai-plugins/.git" ] || git clone -q https://github.com/chanl-ai/ops-ai-plugins.git "$HOME/ops-ai-plugins"

step "plugins"
# The plugins deploy/plugins.json pins, as the image bakes them; stack.sh reads them from the checkout's plugins/.
make -s plugins-sync >"$BOX/plugins.log" 2>&1 || { tail -15 "$BOX/plugins.log" >&2; die "plugins-sync failed (log $BOX/plugins.log)"; }
done_step

# ---- side services, kept by the box so they come back after a sleep -------------------------------------------
# The side services' host names are written by scripts/box-standin-address.sh, which sprite-lane.sh runs before this and
# the box runs itself at each start (the standin-address service below).
BOX_IP=$(hostname -I | awk '{print $1}')
[ -n "$BOX_IP" ] || die "the box has no address"

# A service is a small script the box runs and restarts: sprite-env keeps it across a sleep.
SERVICES_CHANGED=0
define_service() { # name, script body
  local name=$1 file=$SVC/$1.sh next
  next=$(mktemp)
  printf '#!/usr/bin/env bash\nset -e\nexport PATH="%s"\n%s\n' "$PATH" "$2" >"$next"
  chmod +x "$next"
  if sprite-env services get "$name" 2>/dev/null | grep -q '"status":"running"' && cmp -s "$next" "$file"; then
    rm -f "$next"
    return 0
  fi
  mv "$next" "$file"
  # A restarted side service drops the stack's open connections to it, so the stack starts again below.
  SERVICES_CHANGED=1
  if sprite-env services get "$name" >/dev/null 2>&1; then
    sprite-env services restart "$name" >/dev/null 2>&1 || sprite-env services start "$name" >/dev/null 2>&1 || true
  else
    sprite-env services create "$name" --cmd bash --args "$file" --no-stream ${SERVICE_ARGS:-} >/dev/null 2>&1
  fi
}
wait_port() { # host port seconds
  local i
  for ((i = 0; i < $3; i++)); do (exec 3<>"/dev/tcp/$1/$2") 2>/dev/null && return 0; sleep 1; done
  die "$1:$2 did not answer within $3s"
}

step "side services"
# A restart writes a fresh /etc/hosts and drops the second address. The service stays up once it has run, so it is not
# started again for having ended; before the checkout is there it fails and is tried again.
define_service standin-address "bash $REPO/scripts/box-standin-address.sh
exec sleep infinity"
if [ "$EXTERNAL_DB" = 0 ]; then
  # A reset starts a new cluster: the service roles outlive a dropped database, and a role left by an earlier
  # generation keeps its old grants, so the services run into "permission denied" on the new tables.
  if [ "${BOX_RESET:-}" = 1 ] && [ -f "$BOX/pg/PG_VERSION" ]; then
    (cd "$REPO" 2>/dev/null && OPS_INFRA=external make -s down KEEP_DB=1 >/dev/null 2>&1) || true
    sprite-env services stop postgres >/dev/null 2>&1 || true
    pg_ctl -D "$BOX/pg" -m fast -w stop >/dev/null 2>&1 || true
    rm -rf "$BOX/pg"
  fi
  if [ ! -f "$BOX/pg/PG_VERSION" ]; then
    printf 'ops' >"$BOX/pg.pw"
    initdb -D "$BOX/pg" -U ops --pwfile="$BOX/pg.pw" --auth=scram-sha-256 >/dev/null
  fi
  # A box that went cold or restarted leaves postmaster.pid and the socket lock behind; the pid they name is then
  # another process (opa or mailpit, seen on two boxes), so postgres refuses to start and sprite-env restarts it in a
  # loop. The service clears them itself on each start, because a restart starts it again without this script.
  define_service postgres "pgrep -x postgres >/dev/null || rm -f $BOX/pg/postmaster.pid $BOX/pg-run/.s.PGSQL.5432.lock $BOX/pg-run/.s.PGSQL.5432
exec postgres -D $BOX/pg -k $BOX/pg-run -c listen_addresses=127.0.0.1 -c port=5432 -c max_connections=300"
  # A box restored from a checkpoint replays postgres's log before it accepts connections, which outlasted the 40 s this
  # wait used to allow (a branch reset failed twice on it). A postgres that stays down still fails the step, after 300 s.
  for _ in $(seq 300); do pg_isready -q -h 127.0.0.1 -p 5432 && break; sleep 1; done
  pg_isready -q -h 127.0.0.1 -p 5432 || die "postgres did not become ready"
  PGPASSWORD=ops psql -h 127.0.0.1 -U ops -d postgres -tAc "select 1 from pg_database where datname='ops_runtime'" | grep -q 1 \
    || PGPASSWORD=ops createdb -h 127.0.0.1 -U ops ops_runtime
fi
# The version line makes a changed program restart the service; define_service compares only the script.
define_service opa "# opa $OPA_VERSION
exec opa run --server --watch --addr 0.0.0.0:8181 --log-level error $REPO/services/tools-service/policy"
define_service mailpit "export MP_SMTP_AUTH_ACCEPT_ANY=1 MP_SMTP_AUTH_ALLOW_INSECURE=1
exec mailpit"
define_service greenmail "exec java -Dgreenmail.setup.test.smtp -Dgreenmail.setup.test.imap -Dgreenmail.hostname=0.0.0.0 -Dgreenmail.auth.disabled -jar $BIN/greenmail.jar"
# The fake bank runs from the repo's Python (the box's own lacks uvicorn) and writes the certificate tools-service trusts.
mkdir -p "$REPO/.run/fake-bank"
# The certificate lasts 30 days and .run/fake-bank outlives resets. A bank serving an expired one is refused by
# tools-service ("api.bank.test could not be reached (ConnectError)") and the sample team gets no bank module.
# define_service leaves a running service alone, so with under 7 days left (604800 s) the bank is stopped here; it
# starts again below and makes a new certificate, and SERVICES_CHANGED restarts the stack, which reads the CA file only
# at boot. This is the only place that renews ahead of the end: fake_bank replaces just an expired certificate, because
# a bank started alone leaves the running tools-service trusting the old one. The files go only once the bank is no
# longer running: one that kept running serves the old certificate from memory, and define_service would then skip it.
renew_bank_certificate() {
  local cert=$REPO/.run/fake-bank/bank.crt
  [ -f "$cert" ] || return 0
  openssl x509 -noout -checkend 604800 -in "$cert" >/dev/null 2>&1 && return 0
  sprite-env services stop fakebank >/dev/null 2>&1 || true
  if sprite-env services get fakebank 2>/dev/null | grep -q '"status": *"running"'; then
    die "the fake bank is still running after a stop, so its certificate (under 7 days left) was kept"
  fi
  rm -f "$cert" "$REPO/.run/fake-bank/bank.key"
}
renew_bank_certificate
define_service fakebank "cd $REPO/services/tools-service/scripts
export FAKE_BANK_BIND=0.0.0.0 FAKE_BANK_PORT=8745 FAKE_BANK_KEY=dev-bank-key FAKE_BANK_WEBHOOK_SECRET=dev-webhook-secret
exec $REPO/.venv/bin/python -m fake_bank $REPO/.run/fake-bank"
# The routing Caddy (deploy/fly/Caddyfile) listens on 8082. The box's public address is open to anyone with the link, and
# Fly's own sign-in would replace the app's Authorization header on every call, so a second Caddy on 8081 (--http-port)
# is the gate: it admits only browsers holding the ops_box cookie, which /__box?key= sets. The key stays in $BOX/key.
define_service console-proxy "# caddy $CADDY_VERSION
export OPS_PUBLIC_PORT=8082
exec caddy run --config $REPO/deploy/fly/Caddyfile --adapter caddyfile"
cat >"$BOX/Caddyfile" <<'GATE'
{
	admin off
	auto_https off
	servers {
		trusted_proxies static private_ranges
	}
}

:8081 {
	@enter {
		path /__box
		query key={env.BOX_KEY}
	}
	handle @enter {
		header Set-Cookie "ops_box={env.BOX_KEY}; Path=/; Max-Age=2592000; HttpOnly; Secure; SameSite=Lax"
		redir * /login 302
	}
	@member header Cookie *ops_box={env.BOX_KEY}*
	handle @member {
		reverse_proxy 127.0.0.1:8082 {
			flush_interval -1
		}
	}
	handle {
		respond "Open this box from its link" 403
	}
}
GATE
# The key is made once per box and kept; `make box-url` prints the link that carries it.
if [ ! -s "$BOX/key" ]; then (umask 077; openssl rand -hex 24 >"$BOX/key"); fi
chmod 600 "$BOX/key"
SERVICE_ARGS="--http-port 8081" # The checksum line makes a changed gate file restart the service; define_service compares only the script.
define_service proxy "# caddy $CADDY_VERSION
# $(cksum <"$BOX/Caddyfile")
export BOX_KEY=\$(cat $BOX/key)
exec caddy run --config $BOX/Caddyfile --adapter caddyfile"
for p in 8181 1025 3025 8745 8082 8081; do wait_port 127.0.0.1 "$p" 60 || wait_port "$BOX_IP" "$p" 5; done
done_step

# ---- the stack -------------------------------------------------------------------------------------------------
step "stack${BOX_RESET:+ (database reset)}"
export OPS_INFRA=external
# The console runs from a production build: the dev server's HMR websocket fails behind the box's proxy and the page
# reloads in a loop. The build runs on first start of a checkout (scripts/console-prod.sh); a reset forces a new one.
export OPS_CONSOLE_MODE=prod OPS_READY_TIMEOUT=900
cd "$REPO"
# make/env.mk includes .env on every make run, so a later `make restart`, `make up` or health check on the box uses the
# production console too. Only these lines are managed (the public address is baked into the console build); anything else in the file stays.
touch .env
# A box left in dev mode (make box-dev) serves the dev console at the local address through a second routing proxy; both go,
# so the next run's preview is the production one.
DEV_WAS_ON=0
grep -q '^OPS_CONSOLE_MODE=dev' .env && DEV_WAS_ON=1
box_dev_proxy down
sed -i '/^OPS_CONSOLE_MODE=/d;/^OPS_CONSOLE_POLL=/d;/^OPS_READY_TIMEOUT=/d;/^OPS_PUBLIC_ORIGIN=/d;/^OPS_PG_PORT=/d' .env
printf 'OPS_CONSOLE_MODE=prod\nOPS_READY_TIMEOUT=900\nOPS_PUBLIC_ORIGIN=%s\n' "$OPS_PUBLIC_ORIGIN" >>.env
# The box's PostgreSQL listens on 5432, not the laptop's compose port; use cases make their own databases there.
printf 'OPS_PG_PORT=5432\n' >>.env
# The install flags the branch asked for (box-stack.sh's box_env_flags); a change needs the stack started again.
FLAGS_CHANGED=0
FLAGS_RC=0
box_env_flags || FLAGS_RC=$?
[ "$FLAGS_RC" != 2 ] || die "the install flags were refused"
[ "$FLAGS_RC" != 0 ] || FLAGS_CHANGED=1
[ "${BOX_RESET:-}" = 1 ] && rm -f apps/console/.next/.ops-built
# The box runs the production console. Route types left in .next/dev by an earlier dev-mode run name pages that a
# later branch moved, and `next build` type-checks them and fails.
rm -rf apps/console/.next/dev
if [ "${BOX_RESET:-}" = 1 ] || [ "$SERVICES_CHANGED" = 1 ] || [ "$FLAGS_CHANGED" = 1 ] || [ "$DEV_WAS_ON" = 1 ]; then
  make -s down KEEP_DB=1 >/dev/null 2>&1 || true
fi
if [ "${BOX_RESET:-}" = 1 ]; then
  make -s reset-db CONFIRM=yes >"$BOX/reset.log" 2>&1 || { tail -10 "$BOX/reset.log" >&2; die "reset-db failed"; }
fi
# What counts as up, and the start itself, live in scripts/box-stack.sh, which sprite-lane.sh sends in front of this file.
box_stack_up start >/dev/null || die "make up failed (log $BOX/up.log)"
done_step

step "demo data"
# The first run right after a start can meet a token issued before the install's roles settled (401 permissions_changed);
# a second run finds what the first made and finishes.
make -s sample-team DEMO_MODEL=fake >"$BOX/sample-team.log" 2>&1 \
  || { sleep 3; make -s sample-team DEMO_MODEL=fake >"$BOX/sample-team.log" 2>&1; } \
  || { tail -10 "$BOX/sample-team.log" >&2; die "sample-team failed"; }
done_step

make -s health 2>&1 | tail -20 || true
printf '[box] ready %s on %s\n' "$OPS_PUBLIC_ORIGIN" "$(git rev-parse --abbrev-ref HEAD)@$(git rev-parse --short HEAD)"
