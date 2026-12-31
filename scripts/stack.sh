#!/usr/bin/env bash
# Local stack process manager: platform service, agents service, tools service, kb service, files service and the
# console with chat on the agents service.
# Each runs in the background with its log in $OPS_LOG_DIR/<svc>.log and its pid in $OPS_RUN_DIR/<svc>.pid. Ports and
# directories come from make/env.mk; run through make, under your secrets manager.
# Usage: scripts/stack.sh up|down|restart|restart-scope <svc>|health|start <svc>|stop <svc>|logs <svc>|stop-stale|check-fresh|head-fresh|note-migrations|stop-for-reset|mono-env|mode|migration-dirs <svc>|stop-scope <svc>
set -euo pipefail
# Job control puts each background service in its own process group, so `down` stops its children (uv, node) too.
set -m
cd "$(dirname "$0")/.."

# files before kb: kb-service stores uploads in files-service and its dev seed uploads on start.
SERVICES=(platform agents runner tools files documents kb console embed apidocs)
# The workflow runner's worker serves no port; v2 runs (POST /v1/runs) and every mailbox trigger wait until it runs.
WORKERS=(worker)
# What the demos need beside the services (the mailbox demo): models-service with the fake OpenAI behind
# it (the committed demo rules, so no turn reaches a real provider) and the fake bank the levy cases look customers up
# in. Ahead of the services: tools-service trusts the fake bank's certificate, which the bank writes on its first start.
FAKES=(fakeai models fakebank fakeapps)
# `make up` starts all of it, so after a reboot it is enough for `make court-order-demo`.
# OPS_INFRA=external: the fake bank is the compose sidecar aliased as api.bank.test, not a process in this container,
# and the fake apps (SharePoint and Confluence for knowledge sources) run only where a box set them up as a service.
# OPS_FAKEAPPS=off starts no fake app anywhere and maps none of their names, so Microsoft's own are reached as usual.
if [[ "${OPS_INFRA:-}" == external ]]; then
  UP_SERVICES=(fakeai models "${SERVICES[@]}" worker)
else
  UP_SERVICES=("${FAKES[@]}" "${SERVICES[@]}" worker)
fi
# The Python services and fakes do not reload code; the console does (next dev), so only these can run code older than HEAD.
PY_SERVICES=(platform agents runner tools files documents kb models worker fakeai fakebank fakeapps)
LOG_DIR=${OPS_LOG_DIR:-.logs}
RUN_DIR=${OPS_RUN_DIR:-.run}
AGENTS_PORT=${OPS_AGENTS_PORT:-8700}
TOOLS_PORT=${OPS_TOOLS_PORT:-8720}
KB_PORT=${OPS_KB_PORT:-8740}
FILES_PORT=${OPS_FILES_PORT:-8750}
DOCUMENTS_PORT=${OPS_DOCUMENTS_PORT:-8760}
RUNNER_PORT=${OPS_RUNNER_PORT:-8770}
CONVERTER_PORT=${OPS_CONVERTER_PORT:-8780}
PLATFORM_PORT=${OPS_PLATFORM_PORT:-8710}
CONSOLE_PORT=${OPS_CONSOLE_PORT:-3016}
EMBED_PORT=${OPS_EMBED_PORT:-3020}
# A long-lived next dev grew to 7.5 GB; the heap cap makes it restart on its own limit instead of starving the machine.
OPA_PORT=${OPS_OPA_PORT:-8181}
PG_PORT=${OPS_PG_PORT:-5477}
MODELS_PORT=${OPS_MODELS_PORT:-8730}
FAKE_OPENAI_PORT=${OPS_FAKE_OPENAI_PORT:-8746}
# Every service's API reference on one page (scripts/api_docs.py).
API_DOCS_PORT=${OPS_API_DOCS_PORT:-8799}
# Fixed in services/tools-service/scripts/fake_bank, which serves on this machine's private address, not loopback.
FAKE_BANK_PORT=${OPS_FAKE_BANK_PORT:-8745}
# The fake apps (services/tools-service/scripts/fake_apps): https on the private address, control on loopback.
FAKE_APPS_PORT=${OPS_FAKE_APPS_PORT:-8747}
FAKE_APPS_CONTROL_PORT=${OPS_FAKE_APPS_CONTROL_PORT:-8748}
# A restart must start a service the way the stack is already running: the dev .env (model and provider settings) is
# loaded, and the sign-in mode defaults to the one recorded when the stack started.
if [ -f ".env" ]; then set -a; . ".env" >/dev/null 2>&1 || true; set +a; fi
if [ -f ".devcontainer/.env.local" ]; then set -a; . ".devcontainer/.env.local" >/dev/null 2>&1 || true; set +a; fi
# A stack on OPS_PORT_OFFSET reaches its own models-service, fake model and fake bank: a laptop .env names the default
# stack's, which would take its model calls and have its tools-service trust the other fake bank's certificate.
if [[ "${OPS_PORT_OFFSET:-0}" != 0 ]]; then unset OPS_MODELS_URL OPS_MODELS_FAKE_OPENAI_URL OPS_EGRESS_CA_FILE; fi
# Side containers: a laptop .env names a CA file and resolve map that are not in this filesystem.
if [[ "${OPS_INFRA:-}" == external ]]; then
  [[ -n "${OPS_EGRESS_CA_FILE:-}" && -f "${OPS_EGRESS_CA_FILE}" ]] || unset OPS_EGRESS_CA_FILE
  unset OPS_EGRESS_RESOLVE
fi
# What the stack stores lives in the main checkout (STACK_HOME, make/env.mk) like its pids and logs, whichever checkout
# runs the code: uploaded files, knowledge files, sent dev mail and the runner's Python build stay put when make review
# moves the stack to the review worktree. Plugins are code, so they are the running checkout's own plugins/ (this script
# has cd'd to it): another checkout's copies would replace the built-in ones this code ships. A value .env sets wins.
STATE_HOME=${STACK_HOME:-$PWD}
DATA_DIR=${OPS_DATA_DIR:-$STATE_HOME/.data}
export OPS_FILES_DIR=${OPS_FILES_DIR:-$DATA_DIR/files} OPS_KB_FILES_DIR=${OPS_KB_FILES_DIR:-$DATA_DIR/kb-files} \
  OPS_RUNNER_CACHE_DIR=${OPS_RUNNER_CACHE_DIR:-$DATA_DIR/runner} OPS_PLUGINS_DIR=${OPS_PLUGINS_DIR:-$PWD/plugins} \
  OPS_MAIL_FAKE_OUT_DIR=${OPS_MAIL_FAKE_OUT_DIR:-$RUN_DIR/fake-mail-out}
# Named rather than left to the setting's default: a service that reads it only when set (sign-in's local caller)
# treats an unset one as an install.
export OPS_ENVIRONMENT=${OPS_ENVIRONMENT:-dev}
AUTH=${OPS_STACK_AUTH:-$(cat ".run/stack.auth" 2>/dev/null || echo dev)}
# Dev-only exception: models-service reads a connection's key from the account's provider keys
# (Settings > Model providers) first and falls back to these settings in dev; outside dev it refuses them.
if [[ -n "${OPENAI_API_KEY:-}" && -z "${OPS_MODEL_PROVIDER_KEYS:-}" ]]; then
  OPS_MODEL_PROVIDER_KEYS=$(python3 -c 'import json,os; print(json.dumps({"openai": os.environ["OPENAI_API_KEY"]}))')
  export OPS_MODEL_PROVIDER_KEYS
fi
PLATFORM_INTERNAL_PORT=${OPS_PLATFORM_INTERNAL_PORT:-8711}
mkdir -p "$LOG_DIR" "$RUN_DIR"
RUN_ABS=$(cd "$RUN_DIR" && pwd -P)
# In the environment of every process started below, which is how one is known for this stack's (ours).
export OPS_RUN_DIR=$RUN_ABS
# One process (make up MONO=1): seven Python services and the worker run as the one process `mono`
# (services/mono), each on its own port with its own settings, so the libraries load once. A small install or a
# development machine; the default stays one process per service. A stack already running keeps its mode.
# The runner is never one of them: it executes code a team wrote and holds no key and no database login, and inside
# the one process its sandbox would share memory with every other service's. It stays a process of its own.
MONO_SERVICES=(models platform agents tools files documents kb worker)
# Which of the two this run works on is decided below, once the functions it needs are there (started_mode).
MONO_DIR=$RUN_ABS/mono
# The worker inside the one process starts once this file exists (`start worker`), as its own process starts last.
MONO_GO=$MONO_DIR/worker.go
# What holds a service's pid, auth mode and commit: the one process for each service it runs, else the service itself.
# RAW_UNITS=1 names a service's own process whatever the mode, to stop a stack left running the other way.
unit_of() { if [[ "${MONO:-0}" == 1 && "${RAW_UNITS:-0}" != 1 && " ${MONO_SERVICES[*]} " == *" $1 "* ]]; then echo mono; else echo "$1"; fi; }

port_of() { case "$1" in platform) echo "$PLATFORM_PORT" ;; agents) echo "$AGENTS_PORT" ;; tools) echo "$TOOLS_PORT" ;; kb) echo "$KB_PORT" ;; files) echo "$FILES_PORT" ;; documents) echo "$DOCUMENTS_PORT" ;; runner) echo "$RUNNER_PORT" ;; console) echo "$CONSOLE_PORT" ;; embed) echo "$EMBED_PORT" ;; models) echo "$MODELS_PORT" ;; fakeai) echo "$FAKE_OPENAI_PORT" ;; fakebank) echo "$FAKE_BANK_PORT" ;; fakeapps) echo "$FAKE_APPS_PORT" ;; apidocs) echo "$API_DOCS_PORT" ;; esac; }

url_of() {
  case "$1" in
    platform) echo "http://127.0.0.1:$PLATFORM_PORT/v1/health" ;;
    agents) echo "http://127.0.0.1:$AGENTS_PORT/health" ;;
    tools) echo "http://127.0.0.1:$TOOLS_PORT/health" ;;
    kb) echo "http://127.0.0.1:$KB_PORT/health" ;;
    files) echo "http://127.0.0.1:$FILES_PORT/health" ;;
    documents) echo "http://127.0.0.1:$DOCUMENTS_PORT/health" ;;
    runner) echo "http://127.0.0.1:$RUNNER_PORT/health" ;;
    console) echo "http://127.0.0.1:$CONSOLE_PORT/" ;;
    # The loader, which the embed app passes through to agents-service: up only when both are.
    embed) echo "http://127.0.0.1:$EMBED_PORT/embed/v1.js" ;;
    models) echo "http://127.0.0.1:$MODELS_PORT/health" ;;
    fakeai) echo "http://127.0.0.1:$FAKE_OPENAI_PORT/health" ;;
    fakeapps) echo "http://127.0.0.1:$FAKE_APPS_CONTROL_PORT/health" ;;
    apidocs) echo "http://127.0.0.1:$API_DOCS_PORT/health" ;;
    # The fake bank answers https on the private address under its own certificate; health checks that it runs.
    worker | fakebank) echo "" ;;
  esac
}

# AUTH=platform: the services verify platform-service tokens; the console signs in through platform-service.
# Otherwise the fixed dev user, which a service takes only when told to: its own default is platform.
auth_env() { [[ "$AUTH" == platform ]] && echo "env OPS_AUTH_MODE=platform OPS_PLATFORM_URL=http://127.0.0.1:$PLATFORM_PORT OPS_PLATFORM_INTERNAL_PORT=$PLATFORM_INTERNAL_PORT OPS_PLATFORM_INTERNAL_URL=http://127.0.0.1:$PLATFORM_INTERNAL_PORT " || echo "env OPS_AUTH_MODE=dev "; }
# The address the browser reaches a service at: this machine's port, or <OPS_PUBLIC_ORIGIN>/api/<name> when the console
# is served through a proxy on one public address (a cloud box, deploy/fly/Caddyfile routes).
api_url() { if [[ -n "${OPS_PUBLIC_ORIGIN:-}" ]]; then echo "$OPS_PUBLIC_ORIGIN/api/$1"; else echo "http://localhost:$2"; fi; }
converter_env() { [[ "${CONVERTER:-}" == 1 ]] && echo "OPS_DOCUMENTS_CONVERTER_URL=http://127.0.0.1:$CONVERTER_PORT " || true; }
console_auth() { [[ "$AUTH" == platform ]] && echo "NEXT_PUBLIC_AUTH_PROVIDER=platform NEXT_PUBLIC_OPS_PLATFORM_API_URL=$(api_url platform "$PLATFORM_PORT") " || true; }
# The Feedback button shows only when this machine runs the ui-feedback collector at start.
ui_feedback() { curl -sf -m 1 http://127.0.0.1:4790/health >/dev/null && echo 1 || echo 0; }

# Dev mail. Team mailboxes are records connected on Channels > Email; the dev stack seeds
# two (services/agents-service/seed/mailboxes.json), levy@harborpine.example and intake@harborpine.test, both on
# GreenMail over IMAP and read by tools-service with the DEV_IMAP_PASSWORD secret. tools-service reaches GreenMail as any outside host: mail.harborpine.test is answered with this machine's
# private address (OPS_EGRESS_RESOLVE, dev only, merged into any mapping .env sets), and the host and that address are
# listed on the Egress page by whoever uses it (uc-192 does). Sent mail goes to Mailpit, and a mailbox's own reply
# sender at smtp.harborpine.test reaches Mailpit's SMTP the same way (uc-200).
GREENMAIL_IMAP=${OPS_GREENMAIL_IMAP_PORT:-3143}
MAILPIT_SMTP=${OPS_MAILPIT_SMTP_PORT:-1025}
SMTP_HOST=${OPS_SMTP_HOST:-127.0.0.1}
GREENMAIL_HOST=${OPS_GREENMAIL_HOST:-127.0.0.1}
MAILPIT_HOST=${OPS_MAILPIT_HOST:-127.0.0.1}
MAILBOX_ENV="OPS_MAILBOXES_SEED_FILE=seed/mailboxes.json"
# The services agents-service and its workflow worker both call, in one list: a worker missing one the API process has
# fails every workflow step that needs it (OPS_FILES_URL, then OPS_KB_URL, each went missing from the worker once).
# models-service is the default alias's only server; a clean clone has no .env naming it, so the dev runtime key it
# seeds is the default here.
# scripts/tests/test_stack_service_urls.py fails when the two commands' URLs differ.
# The embed app's origin is configuration: without it agents-service refuses every widget send from the console's
# Preview and the sample intranet page with 403 origin_not_allowed. JSON, no spaces, so the command's word split keeps it.
AGENTS_URLS="OPS_MODELS_URL=${OPS_MODELS_URL:-http://127.0.0.1:$MODELS_PORT} OPS_MODELS_KEY=${OPS_MODELS_KEY:-mk_dev_agents} OPS_GATEWAY_URL=http://127.0.0.1:$TOOLS_PORT OPS_KB_URL=http://127.0.0.1:$KB_PORT OPS_FILES_URL=http://127.0.0.1:$FILES_PORT OPS_DOCUMENTS_URL=http://127.0.0.1:$DOCUMENTS_PORT OPS_CONSOLE_URL=http://localhost:$CONSOLE_PORT OPS_EMBED_ORIGINS=[\"http://localhost:$EMBED_PORT\"]"
# The fake Salesforce (make demo-salesforce) runs in the background outside the stack and writes how to reach it to
# $RUN_DIR/fake-salesforce/info.json: its certificate and the address its hosts answer at. While its process lives,
# tools-service trusts and resolves it as it does the fake bank; once it has stopped, neither is passed.
FAKE_SF_DIR=$RUN_ABS/fake-salesforce
fake_salesforce_up() {
  local owner
  owner=$(python3 -c 'import json,sys; print(json.loads(open(sys.argv[1]).readline())["owner"])' "$FAKE_SF_DIR/info.json" 2>/dev/null) || return 1
  [[ -n "$owner" && -f "$FAKE_SF_DIR/ca.pem" ]] && kill -0 "$owner" 2>/dev/null
}
# The fake apps write where they listen to $RUN_DIR/fake-apps/info.json. tools-service trusts and resolves them only
# while their process lives and OPS_FAKEAPPS is not off: two of their names are Microsoft's own, which must reach
# Microsoft again as soon as the fakes are off.
FAKE_APPS_DIR=$RUN_ABS/fake-apps
fake_apps_up() {
  local owner
  [[ "${OPS_FAKEAPPS:-}" != off ]] || return 1
  owner=$(python3 -c 'import json,sys; print(json.loads(open(sys.argv[1]).read())["owner"])' "$FAKE_APPS_DIR/info.json" 2>/dev/null) || return 1
  [[ -n "$owner" && -f "$FAKE_APPS_DIR/apps.crt" ]] && kill -0 "$owner" 2>/dev/null
}
# The CA tools-service trusts: the fake bank's, plus OPS_EGRESS_EXTRA_CA (a plugin developer's own fake system, set in
# .env), the fake Salesforce's and the fake apps' while each runs, bundled into one file since tools-service reads one.
egress_ca() {
  local bank=${OPS_EGRESS_CA_FILE:-$RUN_ABS/fake-bank/bank.crt} extra=()
  [[ -n "${OPS_EGRESS_EXTRA_CA:-}" && -f "$OPS_EGRESS_EXTRA_CA" ]] && extra+=("$OPS_EGRESS_EXTRA_CA")
  fake_salesforce_up && extra+=("$FAKE_SF_DIR/ca.pem")
  fake_apps_up && extra+=("$FAKE_APPS_DIR/apps.crt")
  if ((${#extra[@]})); then
    cat "$bank" "${extra[@]}" >"$RUN_ABS/egress-ca.pem" 2>/dev/null
    echo "$RUN_ABS/egress-ca.pem"
  elif [[ -f "$bank" ]]; then
    echo "$bank"
  fi
}
# Before the fake bank's first start there is no certificate to trust, and tools-service refuses to start on a CA file
# that does not exist.
egress_ca_env() { local ca; ca=$(egress_ca); if [[ -n "$ca" ]]; then echo "OPS_EGRESS_CA_FILE=$ca"; fi; }
dev_egress_resolve() {
  local sf="" apps=""
  fake_salesforce_up && sf=$FAKE_SF_DIR/info.json
  fake_apps_up && apps=$FAKE_APPS_DIR/info.json
  SF_INFO=$sf APPS_INFO=$apps IP=$(private_address) GM_HOST=$GREENMAIL_HOST MP_HOST=$MAILPIT_HOST python3 -c 'import json,os,socket
def host_ip(name, fallback):
    if name in ("127.0.0.1", "localhost", ""):
        return fallback
    try:
        return socket.getaddrinfo(name, None, socket.AF_INET)[0][4][0]
    except OSError:
        return fallback
ip=os.environ["IP"]
m=json.loads(os.environ.get("OPS_EGRESS_RESOLVE") or "{}"); m["mail.harborpine.test"]=host_ip(os.environ.get("GM_HOST",""), ip)+":"+os.environ["GM"]; m["smtp.harborpine.test"]=host_ip(os.environ.get("MP_HOST",""), ip)+":"+os.environ["MP"]
bank=host_ip("api.bank.test", "")
m["api.bank.test"]=(bank or ip)+":"+os.environ["FB"]
if os.environ.get("SF_INFO"):
    m.update(json.loads(json.loads(open(os.environ["SF_INFO"]).readline())["settings"]["OPS_EGRESS_RESOLVE"]))
if os.environ.get("APPS_INFO"):
    apps=json.loads(open(os.environ["APPS_INFO"]).read())
    m.update(dict.fromkeys(apps["hosts"], apps["address"]+":"+str(apps["port"])))
print(json.dumps(m,separators=(",",":")))' 2>/dev/null
}
MAIL_OUT_ENV="OPS_MAIL_PROVIDER=smtp OPS_MAIL_FROM=ops@harborpine.example OPS_SMTP_HOST=$SMTP_HOST OPS_SMTP_PORT=$MAILPIT_SMTP OPS_SMTP_STARTTLS=false"


cmd_of() {
  case "$1" in
    # Dev mode seeds team_ops (Priya Shah admin, James Richardson builder, Maya Okafor approver) on start. Sign-in:
    # identity providers send people back to platform-service's public URL and on to the console; reset links
    # go out through Mailpit like every other mail the stack sends (read them at http://localhost:$OPS_MAILPIT_HTTP_PORT).
    # OPS_TOOLS_PUBLIC_URL is where a team's MCP address lives, so platform-service issues an assistant's token for it.
    platform) echo "env OPS_AGENTS_URL=http://127.0.0.1:$AGENTS_PORT OPS_KB_URL=http://127.0.0.1:$KB_PORT OPS_DOCUMENTS_URL=http://127.0.0.1:$DOCUMENTS_PORT OPS_MODELS_URL=http://127.0.0.1:$MODELS_PORT OPS_PLATFORM_PUBLIC_URL=http://localhost:$PLATFORM_PORT OPS_TOOLS_PUBLIC_URL=http://localhost:$TOOLS_PORT OPS_CONSOLE_URL=http://localhost:$CONSOLE_PORT $MAIL_OUT_ENV uv run --directory services/platform-service python -m ops_platform" ;;
    # Agents call tools through tools-service's gateway and are seeded with agents granted its operations.
    # services/agents-service/scripts/send_levy_email.py emails the levy notice to levy@ on GreenMail.
    agents) echo "$(auth_env)env $AGENTS_URLS $MAILBOX_ENV uv run --directory services/agents-service python -m ops_agents.api" ;;
    # The fake bank's certificate doubles as the CA tools-service trusts for api.bank.test.
    # A sign-in returns to the console (OPS_CONSOLE_URL); without it tools-service starts none.
    # Its own model key judges writes against a team's sending policy when the team has check before sending on.
    # Both public addresses: an assistant pasting the MCP address gets a 401 naming platform-service as its sign-in.
    tools) echo "$(auth_env)env $MAIL_OUT_ENV OPS_PLATFORM_URL=http://127.0.0.1:$PLATFORM_PORT OPS_TOOLS_PUBLIC_URL=http://localhost:$TOOLS_PORT OPS_PLATFORM_PUBLIC_URL=http://localhost:$PLATFORM_PORT OPS_CONSOLE_URL=http://localhost:$CONSOLE_PORT OPS_KB_URL=http://127.0.0.1:$KB_PORT OPS_AGENTS_URL=http://127.0.0.1:$AGENTS_PORT OPS_FILES_URL=http://127.0.0.1:$FILES_PORT OPS_DOCUMENTS_URL=http://127.0.0.1:$DOCUMENTS_PORT OPS_MODELS_URL=http://127.0.0.1:$MODELS_PORT OPS_MODELS_KEY=mk_dev_tools_check $(egress_ca_env) OPS_EGRESS_RESOLVE=$(GM=$GREENMAIL_IMAP MP=$MAILPIT_SMTP FB=$FAKE_BANK_PORT dev_egress_resolve) OPS_RUNNER_URL=http://127.0.0.1:$RUNNER_PORT uv run --directory services/tools-service python -m ops_tools" ;;
    # Code tools' functions: Python on WASM, calling back to tools-service. start fetches its Python build first.
    runner) echo "$(auth_env)env OPS_RUNNER_PORT=$RUNNER_PORT OPS_TOOLS_URL=http://127.0.0.1:$TOOLS_PORT uv run --directory services/runner-service python -m ops_runner" ;;
    # The worker also reads the workflows' mailboxes (Email received) and stores their attachments in files-service.
    worker) echo "$(auth_env)env $AGENTS_URLS $MAILBOX_ENV OPS_EMAIL_POLL_SECONDS=3 uv run --directory services/agents-service python -m ops_agents.api.worker" ;;
    # Seeds the openai-local connection at the fake on start; agents reach it with the dev runtime key it seeds.
    models) echo "$(auth_env)env OPS_MODELS_PORT=$MODELS_PORT OPS_AGENTS_URL=http://127.0.0.1:$AGENTS_PORT OPS_MODELS_FAKE_OPENAI_URL=http://127.0.0.1:$FAKE_OPENAI_PORT/v1 uv run --directory services/models-service python -m ops_models" ;;
    fakeai) echo "env FAKE_OPENAI_PORT=$FAKE_OPENAI_PORT uv run --directory services/models-service/scripts --project .. python -m fake_openai $PWD/services/models-service/seed/demo-fake-openai" ;;
    fakebank) echo "env FAKE_BANK_PORT=$FAKE_BANK_PORT uv run --directory services/tools-service/scripts --project .. python -m fake_bank $RUN_ABS/fake-bank" ;;
    fakeapps) echo "env FAKE_APPS_PORT=$FAKE_APPS_PORT FAKE_APPS_CONTROL_PORT=$FAKE_APPS_CONTROL_PORT uv run --directory services/tools-service/scripts --project .. python -m fake_apps $FAKE_APPS_DIR" ;;
    apidocs) echo "env OPS_API_DOCS_PORT=$API_DOCS_PORT OPS_PLATFORM_PORT=$PLATFORM_PORT OPS_AGENTS_PORT=$AGENTS_PORT OPS_TOOLS_PORT=$TOOLS_PORT OPS_MODELS_PORT=$MODELS_PORT OPS_KB_PORT=$KB_PORT OPS_FILES_PORT=$FILES_PORT OPS_DOCUMENTS_PORT=$DOCUMENTS_PORT python3 scripts/api_docs.py" ;;
    # Uploads go to files-service; kb-service keeps no file store of its own on the stack.
    # Plugin knowledge sources are read through tools-service's gateway, when the plugins folder holds any.
    kb) echo "$(auth_env)env OPS_KB_PORT=$KB_PORT OPS_MODELS_URL=http://127.0.0.1:$MODELS_PORT OPS_MODELS_KEY=mk_dev_kb OPS_FILES_URL=http://127.0.0.1:$FILES_PORT OPS_DOCUMENTS_URL=http://127.0.0.1:$DOCUMENTS_PORT OPS_TOOLS_URL=http://127.0.0.1:$TOOLS_PORT OPS_TOOLS__TIMEOUT_S=60 OPS_AGENTS_URL=http://127.0.0.1:$AGENTS_PORT uv run --directory services/kb-service python -m ops_kb" ;;
    # Local backend under .data/files, bytes through its proxy routes; scanning off marks files clean (dev only).
    # files-service delivers its service events (file.deleted, file.read_requested) to agents-service, and refuses to
    # start without tools-service's address, which its watched folders read apps through.
    files) echo "$(auth_env)env OPS_FILES_PORT=$FILES_PORT OPS_FILES_SCANNING=off OPS_AGENTS_URL=http://127.0.0.1:$AGENTS_PORT OPS_TOOLS_URL=http://127.0.0.1:$TOOLS_PORT uv run --directory services/files-service python -m ops_files" ;;
    # CONVERTER=1 points documents-service at the converter container (make converter-up) so Word files and decks get pages.
    # documents-service extracts on its own models-service key, whatever key the root .env hands agents.
    documents) echo "$(auth_env)env $(converter_env)OPS_DOCUMENTS_PORT=$DOCUMENTS_PORT OPS_FILES_URL=http://127.0.0.1:$FILES_PORT OPS_KB_URL=http://127.0.0.1:$KB_PORT OPS_TOOLS_URL=http://127.0.0.1:$TOOLS_PORT OPS_AGENTS_URL=http://127.0.0.1:$AGENTS_PORT OPS_MODELS_URL=http://127.0.0.1:$MODELS_PORT OPS_MODELS_KEY=mk_dev_extract uv run --directory services/documents-service python -m ops_documents" ;;
    # Every service's connections come from this one machine's memory too: each pool keeps 2 and opens 8 more under
    # load, where a process of its own keeps 5 and opens 10 (OPS_DB__SIZE and OPS_DB__OVERFLOW in .env win).
    mono) echo "env OPS_DB__SIZE=${OPS_DB__SIZE:-2} OPS_DB__OVERFLOW=${OPS_DB__OVERFLOW:-8} uv run --directory services/mono python -m ops_mono $MONO_DIR --worker-when $MONO_GO" ;;
    console)
      # OPS_CONSOLE_MODE=prod (cloud boxes) serves a production build; see scripts/console-prod.sh. Local dev keeps next dev.
      if [[ "${OPS_CONSOLE_MODE:-dev}" == prod ]]; then CONSOLE_RUN="env NEXT_PUBLIC_OPS_DEMO_SIGNIN=1 bash scripts/console-prod.sh $CONSOLE_PORT"
      # OPS_CONSOLE_POLL=1 (a cloud box's dev mode, scripts/box-stack.sh dev): a box's file system never tells the dev server
      # about a saved file, so the watcher polls for changes instead.
      else CONSOLE_RUN="env -u AI_AGENT -u CLAUDECODE -u CLAUDE_CODE_ENTRYPOINT ${OPS_CONSOLE_POLL:+WATCHPACK_POLLING=true CHOKIDAR_USEPOLLING=1 }pnpm --filter @ops-ai/console exec next dev -p $CONSOLE_PORT"; fi
      echo "env $(console_auth)NEXT_PUBLIC_UI_FEEDBACK=$(ui_feedback) NEXT_PUBLIC_OPS_CHAT_API_URL=$(api_url agents "$AGENTS_PORT") NEXT_PUBLIC_OPS_CASES_API_URL=$(api_url agents "$AGENTS_PORT") NEXT_PUBLIC_OPS_REGISTRY_API_URL=$(api_url agents "$AGENTS_PORT") NEXT_PUBLIC_OPS_TOOLS_API_URL=$(api_url tools "$TOOLS_PORT") NEXT_PUBLIC_OPS_KNOWLEDGE_API_URL=$(api_url kb "$KB_PORT") NEXT_PUBLIC_OPS_FILES_API_URL=$(api_url files "$FILES_PORT") NEXT_PUBLIC_OPS_DOCUMENTS_API_URL=$(api_url documents "$DOCUMENTS_PORT") NEXT_PUBLIC_OPS_MODELS_API_URL=$(api_url models "$MODELS_PORT") NEXT_PUBLIC_OPS_EMBED_URL=http://localhost:$EMBED_PORT NODE_OPTIONS=--max-old-space-size=${OPS_CONSOLE_HEAP_MB:-3072} ${CONSOLE_RUN}"
      ;;
    # The console's preview frame is the only page it allows to frame it besides a deployment's own sites.
    embed)
      echo "env OPS_EMBED_AGENTS_URL=http://127.0.0.1:$AGENTS_PORT OPS_CONSOLE_URL=http://localhost:$CONSOLE_PORT env -u AI_AGENT -u CLAUDECODE -u CLAUDE_CODE_ENTRYPOINT pnpm --filter @ops-ai/embed exec next dev -p $EMBED_PORT"
      ;;
  esac
}

# The folder a service runs from when it is a process of its own.
home_of() { case "$1" in worker) echo services/agents-service ;; *) echo "services/$1-service" ;; esac; }
# Each service's environment for the one process, one file per service in $RUN_DIR/mono: the words its own command
# passes it (cmd_of), so it keeps its own key, addresses and timeouts and reads no other service's. One process has
# one working folder, so a path a service reads from its own folder (a seed file) is written whole.
mono_env() {
  local svc word key value home
  mkdir -p "$MONO_DIR"
  chmod 700 "$MONO_DIR"
  set -f # a value such as ["http://localhost:3020"] is a word, never a file pattern
  for svc in "${MONO_SERVICES[@]}"; do
    home=$PWD/$(home_of "$svc")
    (umask 077; : >"$MONO_DIR/$svc.env")
    for word in $(cmd_of "$svc"); do
      [[ "$word" == uv ]] && break
      [[ "$word" == *=* ]] || continue
      key=${word%%=*} value=${word#*=}
      if [[ "$value" != /* && "$value" == */* && -e "$home/$value" ]]; then value=$home/$value; fi
      printf '%s=%s\n' "$key" "$value"
    done >>"$MONO_DIR/$svc.env"
  done
  set +f
}

# One line when stopping or restarting a service does the same to others: under MONO=1 its process is everyone's.
scope_line() {
  if [[ "$(unit_of "$1")" == mono ]]; then echo "$1: runs in the one process (MONO=1) with ${MONO_SERVICES[*]}; $2 all of them"; fi
}
restart_scope() { scope_line "$1" "restarting it restarts"; }
stop_scope() { scope_line "$1" "stopping it stops"; }
known() { [[ " ${SERVICES[*]} ${WORKERS[*]} ${FAKES[*]} $([[ "$MONO" == 1 ]] && echo mono) " == *" ${1:-} "* ]] || { echo "unknown service '${1:-}'; one of: ${SERVICES[*]} ${WORKERS[*]} ${FAKES[*]}" >&2; exit 2; }; }
pidfile() { echo "$RUN_DIR/$(unit_of "$1").pid"; }
# Running, and the process this script started: a pid file outlives its process when that dies without `stop` (a
# crash, a killed session), and the system reuses the pid. The pid counts only while it runs the service's command
# from the checkout that started it (its .rev stamp; every checkout shares one run folder, so that may be another
# tree's), so someone else's process is never taken for the service and never signalled (stop kills the pid's whole
# group). No clock is read: a suspended cloud box leaves the time it slept out of a process's elapsed time.
alive() {
  local file pid cmd cwd root needle needles
  file=$(pidfile "$1")
  [[ -f "$file" ]] || return 1
  needles=$(cmd_needle "$(unit_of "$1")")
  [[ -n "$needles" ]] || { echo "stack.sh: no command known for '$1' (cmd_needle); add it" >&2; exit 2; }
  pid=$(cat "$file")
  kill -0 "$pid" 2>/dev/null || return 1
  cmd=$(ps -p "$pid" -o command= 2>/dev/null) || return 1
  cwd=$(real_dir "$(pid_cwd "$pid")") || return 1
  root=$PWD
  read -r root _ <"$(stampfile "$1")" 2>/dev/null || true
  root=$(real_dir "$root") || return 1
  [[ "$cwd" == "$root" || "$cwd" == "$root"/* ]] || return 1
  # The name ends at a space or the line's end: agents' `-m ops_agents.api` is a prefix of the worker's module.
  while read -r needle; do [[ "$cmd " == *"$needle "* ]] && return 0; done <<<"$needles"
  return 1
}
# What names a service in its pid's command line: its Python module, else the words its start command gives it.
cmd_needle() {
  local mod
  mod=$(module_of "$1")
  if [[ -n "$mod" ]]; then echo "$mod"; return; fi
  case "$1" in
    fakeai) echo "-m fake_openai" ;;
    apidocs) echo scripts/api_docs.py ;;
    console) printf '%s\n' @ops-ai/console scripts/console-prod.sh ;;
    embed) echo @ops-ai/embed ;;
  esac
}
# A folder with every symlink resolved, so a checkout reached through a link is the same checkout.
real_dir() { [[ -n "$1" ]] && (cd "$1" 2>/dev/null && pwd -P); }
# A pid's working folder: Linux /proc, else lsof (macOS). `uv run --directory` runs from a folder under the checkout.
pid_cwd() {
  local out
  if [[ -e "/proc/$1/cwd" ]]; then readlink "/proc/$1/cwd"; return; fi
  out=$(lsof -a -p "$1" -d cwd -Fn 2>/dev/null) || return 1
  out=${out#*$'\n'n}
  echo "${out%%$'\n'*}"
}
mtime_of() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1"; }
# The auth mode a running service was started with. A file missing from before modes were recorded means dev.
authfile() { echo "$RUN_DIR/$(unit_of "$1").auth"; }
started_auth() { cat "$(authfile "$1")" 2>/dev/null || echo dev; }
# Each reader below takes a command's whole output before it picks from it. Under pipefail a reader that stops early
# (`| head -1`, `grep -q`) leaves the writer to die of SIGPIPE, the pipe answers 141, and set -e ends the script:
# `start worker` stopped this way whenever two old workers were alive (scripts/tests/test_stack_pipes.py).
# The first process that listens on any of the ports given; with ALL=1 every one of them, a line each.
listener() {
  local out ports="$*"
  # The worker has no port, and `ss` reads an empty one as every listener of the machine.
  [[ -n "${ports// /}" ]] || return 1
  if command -v lsof >/dev/null; then
    out=$(lsof -nP -iTCP:"${ports// /,}" -sTCP:LISTEN -t 2>/dev/null) || [[ -n "$out" ]] || return
  else
    # A Linux machine may have no lsof: every port would read as free, and a process with no pid file never be found.
    out=$(ss -Hltnp "sport = :${ports// / or sport = :}" 2>/dev/null | sed -n 's/.*pid=\([0-9]*\).*/\1/p')
    [[ -n "$out" ]] || return 1
  fi
  if [[ "${ALL:-0}" == 1 ]]; then echo "$out"; else echo "${out%%$'\n'*}"; fi
}

# The one process when its pid file was lost, or names a process that died and left this one: what serves the port of
# one of its services and runs its module.
lost_mono() {
  local svc pid cmd ports=()
  if alive mono; then return 0; fi
  for svc in "${MONO_SERVICES[@]}"; do [[ "$svc" == worker ]] || ports+=("$(port_of "$svc")"); done
  for pid in $(ALL=1 listener "${ports[@]}"); do
    cmd=$(ps -p "$pid" -o command= 2>/dev/null) || continue
    # Its folder is in its command: another checkout's, or an offset's that shares a port, is not this stack's.
    if [[ "$cmd " == *"$(module_of mono) $MONO_DIR "* ]]; then echo "$pid"; return 0; fi
  done
  return 0
}

# How the stack was started: 1 the one process, 0 a process each. What runs answers first, by its pid file or by the
# ports it serves; then a pid file that outlived a crash, so a restart comes back the way it was. Only with nothing
# started does the setting (MONO= or .env) answer, so a setting changed since never makes a stop or a restart look for
# the wrong process.
started_mode() {
  local svc
  if alive mono; then echo 1; return; fi
  for svc in "${MONO_SERVICES[@]}"; do if RAW_UNITS=1 alive "$svc"; then echo 0; return; fi; done
  if [[ -n "$(lost_mono)" || -f "$RUN_DIR/mono.pid" ]]; then echo 1; return; fi
  for svc in "${MONO_SERVICES[@]}"; do if [[ -f "$RUN_DIR/$svc.pid" ]]; then echo 0; return; fi; done
  if [[ "${MONO:-}" == 1 ]]; then echo 1; else echo 0; fi
}

# Env of a pid: Linux /proc, else ps eww (macOS).
pid_env() {
  local pid=$1
  if [[ -r "/proc/$pid/environ" ]]; then
    tr '\0' '\n' <"/proc/$pid/environ"
  else
    ps eww -p "$pid" 2>/dev/null
  fi
}

# Whether this stack started a process: it was handed this run folder. A port does not tell, since another checkout or
# an offset may use the same one. Asked before anything is stopped that no pid file of ours names.
ours() {
  local seen
  seen=$(pid_env "$1" 2>/dev/null) || return 1
  [[ " $seen " == *[[:space:]]"OPS_RUN_DIR=$RUN_ABS"[[:space:]]* ]]
}

# Whether pid $2 is a child of the console or embed ($1) this stack started. next-server renames itself, and a Mac's ps
# then shows none of its environment, so `ours` cannot tell. Its process group still can: `start` runs each service in a
# group of its own (set -m), numbered by the pid in its pid file, and the group keeps that number once the launcher died.
# A pid file that outlived a reboot may hold a number that is another checkout's group by now, so the process also has to
# run from the checkout that started the app (its .rev stamp), as `alive` asks.
in_our_group() {
  local group own root cwd
  own=$(cat "$(pidfile "$1")" 2>/dev/null) || return 1
  group=$(ps -o pgid= -p "$2" 2>/dev/null) || return 1
  [[ -n "$own" && "${group//[[:space:]]/}" == "$own" ]] || return 1
  cwd=$(real_dir "$(pid_cwd "$2")") || return 1
  root=$PWD
  read -r root _ <"$(stampfile "$1")" 2>/dev/null || true
  root=$(real_dir "$root") || return 1
  [[ "$cwd" == "$root" || "$cwd" == "$root"/* ]]
}

# Pids whose command matches $1 that this stack started and whose files-service is this stack's: another stack's worker
# is left alone, and so is a use case's, which inherits the run folder from make and has a files-service of its own.
stack_cmd_pids() {
  local needle=$1 pid
  for pid in $(pgrep -f "$needle" || true); do
    ours "$pid" && [[ "$(pid_env "$pid")" == *"OPS_FILES_URL=http://127.0.0.1:$FILES_PORT"* ]] && echo "$pid"
  done
  return 0
}

# The first of this stack's workers, or nothing.
stack_worker_leftover() { local pids; pids=$(stack_cmd_pids "ops_agents.api.worker"); echo "${pids%%$'\n'*}"; }

stop_pids() {
  local pid
  for pid in "$@"; do
    [[ -n "$pid" ]] || continue
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.1; done
  done
}

# The python -m module a service runs, so a leftover on its port can be told from someone else's process.
# Matched as `-m <module>`: macOS Framework Python is `Python`, uv's is `python`.
module_of() {
  case "$1" in
    platform) echo "-m ops_platform" ;;
    agents) echo "-m ops_agents.api" ;;
    worker) echo "-m ops_agents.api.worker" ;;
    tools) echo "-m ops_tools" ;;
    kb) echo "-m ops_kb" ;;
    files) echo "-m ops_files" ;;
    documents) echo "-m ops_documents" ;;
    models) echo "-m ops_models" ;;
    runner) echo "-m ops_runner" ;;
    fakebank) echo "-m fake_bank" ;;
    fakeapps) echo "-m fake_apps" ;;
    mono) echo "-m ops_mono" ;;
  esac
}

# Pid listening on this service's port that is this stack's leftover (same module), or empty.
ours_listener() {
  local svc=$1 pid cmd mod
  # A sidecar runs the bank there, which this script neither starts nor stops.
  if [[ "$svc" == fakebank && "${OPS_INFRA:-}" == external ]]; then return 1; fi
  pid=$(listener "$(port_of "$svc")") || return 1
  [[ -n "$pid" ]] || return 1
  mod=$(module_of "$svc")
  [[ -n "$mod" ]] || return 1
  cmd=$(ps -p "$pid" -o command= 2>/dev/null || true)
  [[ "$cmd" == *"$mod"* ]] && ours "$pid" || return 1
  # The worker's module starts with the API's; a leftover worker does not listen on the API port.
  if [[ "$svc" == agents && "$cmd" == *"ops_agents.api.worker"* ]]; then
    return 1
  fi
  echo "$pid"
}

# The service folder whose migrations a service needs before it starts; the worker runs agents-service's code.
migrations_of() { case "$1" in platform | agents | tools | kb | files | documents | models) echo "services/$1-service" ;; worker) echo services/agents-service ;; esac; }

# The service folders a start of $1 migrates, one per line: the one process runs seven services' chains, not only the
# named one's. make restart notes what these ran (scripts/schema_sync.py), so the two lists are this one.
migration_dirs() {
  local each
  if [[ "$(unit_of "$1")" != mono ]]; then migrations_of "$1"; return; fi
  for each in "${MONO_SERVICES[@]}"; do [[ "$each" == worker ]] || migrations_of "$each"; done
}

# New code started on an older schema fails at its first query (a 500 on sign-in once 0024 was committed but never
# applied), so each start applies the service's own migrations first and starts nothing when they fail.
migrate() {
  local dir out
  for dir in $(migration_dirs "$1"); do
    [[ -f "$dir/alembic.ini" ]] || continue
    if ! out=$(uv run --directory "$dir" alembic upgrade head 2>&1); then
      echo "$1: migrations of $dir failed, not starting it:" >&2
      echo "$out" | tail -5 >&2
      return 1
    fi
  done
}

start() {
  local svc port pid each
  svc=$(unit_of "$1")
  if [[ "$svc" == mono ]]; then
    # `start worker` is the go-ahead for the worker inside the process; any other start of the process gives it too,
    # unless the caller holds the worker back (up --no-worker).
    if [[ "$1" == worker || "${HOLD_WORKER:-0}" != 1 ]]; then mkdir -p "$MONO_DIR" && touch "$MONO_GO"; fi
    # One start per run of this script: every service of the process asks for it.
    if [[ "${MONO_STARTED:-0}" == 1 ]]; then return; fi
    MONO_STARTED=1
  fi
  port=$(port_of "$svc")
  # A service started under the other auth mode would keep serving it while the target names this one, so a walk
  # that means to exercise platform tokens could run against dev headers.
  if alive "$svc" && [[ "$(started_auth "$svc")" != "$AUTH" ]]; then
    echo "$svc: running with auth $(started_auth "$svc"), asked for $AUTH; restarting"
    stop "$svc"
  fi
  if alive "$svc"; then echo "$svc: already running (pid $(cat "$(pidfile "$svc")"), auth $AUTH)"; return; fi
  if [[ "$svc" == fakeapps && "${OPS_FAKEAPPS:-}" == off ]]; then echo "$svc: off (OPS_FAKEAPPS=off)"; return; fi
  # A worker whose pidfile was lost is still this stack's: record it instead of starting a second one (three leftovers
  # were still claiming work and the mail listener's lease after make up).
  if [[ "$svc" == worker ]]; then
    local leftover
    leftover=$(stack_worker_leftover)
    if [[ -n "$leftover" ]]; then
      echo "$leftover" >"$(pidfile "$svc")"
      echo "$AUTH" >"$(authfile "$svc")"
      echo "$svc: already running (pid $leftover, auth $AUTH)"
      return
    fi
  fi
  # A port held by a process this script did not start belongs to someone else; it is reported, never killed.
  if [[ -n "$port" ]] && pid=$(listener "$port") && [[ -n "$pid" ]]; then echo "$port already served by pid $pid, skipping $svc"; return; fi
  if [[ "$svc" == mono ]]; then
    for each in "${MONO_SERVICES[@]}"; do
      port=$(port_of "$each")
      if [[ -n "$port" ]] && pid=$(listener "$port") && [[ -n "$pid" ]]; then echo "$port ($each) already served by pid $pid, skipping $svc"; return; fi
    done
    port=
    if [[ "${HOLD_WORKER:-0}" == 1 && "$1" != worker ]]; then rm -f "$MONO_GO"; fi
    mono_env
  fi
  migrate "$svc" || return 1
  # The runner's pinned Python build: fetched into .data/runner once, checked by SHA-256 on every start. The
  # command line is word-split, not parsed by a shell, so this runs here rather than chained in cmd_of.
  if [[ "$svc" == runner ]] && ! uv run --directory services/runner-service python -m ops_runner.fetch >/dev/null; then
    echo "runner: its Python build could not be fetched or checked, not starting it" >&2
    return 1
  fi
  # next dev serves the SDK from its built dist, which make sdk does not rebuild; a dist older than the generated sources
  # makes every console read through a renamed operation throw while no request fails.
  if [[ "$svc" == console && "${OPS_CONSOLE_MODE:-dev}" != prod ]] && ! sh scripts/ensure-sdk-ts-built.sh; then
    echo "console: the TypeScript SDK did not build, not starting it" >&2
    return 1
  fi
  nohup $(cmd_of "$svc") >"$LOG_DIR/$svc.log" 2>&1 &
  echo $! >"$(pidfile "$svc")"
  echo "$AUTH" >"$(authfile "$svc")"
  stamp "$svc"
  # The address tools-service dials for the dev mail and bank hosts is fixed when it starts (OPS_EGRESS_RESOLVE);
  # health compares it with the address now, since a network change leaves it dialling one that no longer answers.
  [[ "$svc" == tools || "$svc" == mono ]] && private_address >"$RUN_DIR/tools.pinned"
  echo "$svc: started${port:+ on :$port} (pid $!, log ${LOG_DIR#"$PWD"/}/$svc.log)"
}

# Whether a pid is a live process: one that has ended and waits to be reaped is not.
running() { kill -0 "$1" 2>/dev/null && [[ "$(ps -o stat= -p "$1" 2>/dev/null)" != Z* ]]; }
# The services a stop left running; the script then ends with status 1.
STILL_RUNNING=()

stop() {
  local svc pid= tries
  svc=$(unit_of "$1")
  if alive "$svc"; then
    pid=$(cat "$(pidfile "$svc")")
  elif [[ "$svc" == mono ]]; then
    pid=$(lost_mono)
    [[ -z "$pid" ]] || echo "mono: pid $pid still serves this stack's ports with no record of what it runs; stopping it"
  fi
  if [[ -n "$pid" ]]; then
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    # The one process ends when its slowest service has (tools-service takes about 11 s), and holds every port until
    # then: a start that follows at once would find them taken and start nothing.
    tries=50
    # A Python program has its own stop time, which lets requests in flight finish (stop_wait_s and the exit waits,
    # 19 s); the wait is longer than that, and ends as soon as the process is gone.
    if [[ " ${PY_SERVICES[*]} mono " == *" $svc "* ]]; then tries=300; fi
    for _ in $(seq 1 "$tries"); do running "$pid" || break; sleep 0.1; done
    # Still there after the wait: it ignored the signal or hangs in its shutdown. It is killed, and when even that
    # leaves it running the stop says so and keeps the pid file, so the next start and health still know whose it is.
    if running "$pid"; then
      kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
      for _ in $(seq 1 20); do running "$pid" || break; sleep 0.1; done
      if running "$pid"; then
        echo "$svc: still running (pid $pid) after SIGTERM and SIGKILL; its pid file is kept" >&2
        STILL_RUNNING+=("$svc")
        return 0
      fi
      echo "$svc: killed (pid $pid): it was still running $((tries / 10)) s after SIGTERM"
    else
      echo "$svc: stopped (pid $pid)"
    fi
  fi
  # Each service's environment file holds its keys and database login; start writes them again (mono_env).
  if [[ "$svc" == mono ]]; then rm -f "$MONO_DIR"/*.env; fi
  # Leftovers from a start that did not kill the last process: same command, this stack's run folder.
  if [[ "$svc" == worker ]]; then
    stop_pids $(stack_cmd_pids "ops_agents.api.worker")
  elif [[ "$svc" == fakebank ]]; then
    stop_pids $(pgrep -f "fake_bank $RUN_ABS/fake-bank" || true)
  elif [[ "$svc" == fakeapps ]]; then
    stop_pids $(pgrep -f "fake_apps $FAKE_APPS_DIR" || true)
  elif [[ "$svc" == console || "$svc" == embed ]]; then
    # pnpm's child (next dev or next-server) can outlive the process group kill and keep the port, so the next start
    # fails with EADDRINUSE and serves nothing; the Next process of ours that holds this app's port goes too.
    pid=$(listener "$(port_of "$svc")") || pid=
    [[ -n "$pid" && "$(ps -p "$pid" -o command= 2>/dev/null)" == *next* ]] && { ours "$pid" || in_our_group "$svc" "$pid"; } \
      && stop_pids "$pid"
  fi
  rm -f "$(pidfile "$svc")" "$(authfile "$svc")" "$(stampfile "$svc")"
}

# Seconds since a process started, from ps's etime ([[dd-]hh:]mm:ss), which macOS and Linux both print.

# What a service's process has loaded and does not reload: a Python service's own folder (code and migrations),
# packages/ and the lock; the scripted model also imports models-service's own code; for the Next apps only their package.json and config and the lock (next dev reloads sources).
code_dirs() { case "$1" in platform) echo services/platform-service packages uv.lock ;; agents | worker) echo services/agents-service packages uv.lock ;; models) echo services/models-service packages uv.lock ;; tools) echo services/tools-service packages uv.lock ;; kb) echo services/kb-service packages uv.lock ;; files) echo services/files-service packages uv.lock ;; documents) echo services/documents-service packages uv.lock ;; runner) echo services/runner-service packages uv.lock ;; fakeai) echo services/models-service/scripts/fake_openai services/models-service/seed/demo-fake-openai services/models-service/src packages uv.lock ;; fakebank) echo services/tools-service/scripts/fake_bank ;; fakeapps) echo services/tools-service/scripts/fake_apps docs/usecases/lib/fake_token_endpoint.py ;; console) if [[ "${OPS_CONSOLE_MODE:-dev}" == prod ]]; then echo apps/console packages pnpm-lock.yaml; else echo apps/console/package.json apps/console/next.config.ts pnpm-lock.yaml; fi ;; embed) echo apps/embed/package.json apps/embed/next.config.ts pnpm-lock.yaml ;; apidocs) echo scripts/api_docs.py ;; mono) echo services packages uv.lock ;; esac; }
# Every service `make up` checks before it starts the rest: the Python ones and the fakes, and the Next apps and the
# API docs page, which run from whichever checkout started them.
CHECKED=("${PY_SERVICES[@]}" console embed apidocs)
# Written at each start: the checkout the process runs from and the commit it started on.
stampfile() { echo "$RUN_DIR/$(unit_of "$1").rev"; }
stamp() { printf '%s %s\n' "$PWD" "$(git rev-parse HEAD 2>/dev/null || echo none)" >"$(stampfile "$1")"; }

# Why a running service does not run this checkout's code, or nothing when it does: it started from another checkout
# (make review moves the stack to the review worktree, make up back), on a commit whose code differs from HEAD's (a
# branch switch either way, a pull), or before the last migration landed, so its code met the tables before they
# changed (forced RLS on the run tables broke chat this way). Start times alone miss a switch to an older branch.
stale_why() {
  local root rev
  alive "$1" || return 0
  read -r root rev <"$(stampfile "$1")" 2>/dev/null || { echo "started with no record of its checkout"; return 0; }
  if [[ "$root" != "$PWD" ]]; then echo "runs from $root"; return 0; fi
  # shellcheck disable=SC2046 # code_dirs prints space-separated paths on purpose
  if ! git diff --quiet "$rev" HEAD -- $(code_dirs "$(unit_of "$1")") 2>/dev/null; then
    echo "runs ${rev:0:8}, and its code differs at $(git rev-parse --short HEAD)"
    return 0
  fi
  case "$1" in fakeai | fakebank | fakeapps | console | embed | apidocs) return 0 ;; esac # these hold no tables
  [[ -f "$RUN_DIR/migrated-at" ]] || return 0
  # Compared by the two files' times, both written by this script, not by the process's elapsed time.
  if (($(mtime_of "$(stampfile "$1")") < $(mtime_of "$RUN_DIR/migrated-at"))); then
    echo "older than the last migration (make migrate, $(date -r "$(mtime_of "$RUN_DIR/migrated-at")" +%H:%M 2>/dev/null || date -d "@$(mtime_of "$RUN_DIR/migrated-at")" +%H:%M))"
  fi
}
stale() { [[ -n "$(stale_why "$1")" ]]; }

# What process <pid> was started with for setting <name>; fails when its environment does not name it.
setting_of() { local out; out=$(pid_env "$1" | grep -o "$2=[^ ]*") || return 1; out=${out%%$'\n'*}; echo "${out#*=}"; }

# Why a running service holds other settings than this make run hands out, or nothing: a service reads them once, at
# start. Only `make up` asks (stop-stale), since `make migrate` may name another database on purpose.
settings_why() {
  local svc=$1 pid had want=${OPS_DATABASE_URL:-}
  [[ -n "$want" ]] || return 0 # not run through make: nothing to compare with
  pid=$(cat "$(pidfile "$svc")")
  if [[ -n "$(migrations_of "$svc")" ]] && had=$(setting_of "$pid" OPS_DATABASE_URL) && [[ "$had" != "$want" ]]; then
    echo "runs on database ${had##*@}, not ${want##*@}"
    return 0
  fi
  [[ "$svc" == files ]] || return 0
  had=$(setting_of "$pid" OPS_FILES_PUBLIC_URL) || had=
  [[ "$had" == "${OPS_FILES_PUBLIC_URL:-}" ]] || echo "was started with another OPS_FILES_PUBLIC_URL"
}

# Run after every migrate: each chain's recorded revision, kept in $RUN_DIR/db-heads. When any differs from the last
# record, migrations landed, and $RUN_DIR/migrated-at marks when; every process started before it is stale.
note_migrations() {
  local now was file="$RUN_DIR/db-heads"
  now=$(uv run --quiet python scripts/schema_sync.py "${OPS_DATABASE_URL:?}" --recorded 2>/dev/null) || {
    echo "note-migrations: could not read the chains' revisions; staleness by migration is not updated" >&2
    return 0
  }
  was=$(cat "$file" 2>/dev/null || true)
  if [[ -n "$was" && "$was" != "$now" ]]; then
    touch "$RUN_DIR/migrated-at"
    echo "migrations landed; every service started before now is stale and make up restarts it"
  fi
  printf '%s\n' "$now" >"$file"
}

# The dev mail and bank fakes are reached at this machine's private address, which changes with the network (a
# hotspot, another office). tools-service maps their names to the address it started with and the fake bank listens
# on it, so after a move both are stopped here and `up` starts them on the new one. The address in use is recorded.
private_address() {
  python3 -c 'import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.connect(("10.255.255.255",1)); print(s.getsockname()[0])' 2>/dev/null
}

stop_moved() {
  local now was pinned
  now=$(private_address) || return 0
  was=$(cat "$RUN_DIR/dev-address" 2>/dev/null || true)
  pinned=$(cat "$RUN_DIR/tools.pinned" 2>/dev/null || true)
  # The recorded address can match while fakebank still listens on an earlier one (the route flipped after make up
  # wrote the file; health then reports STALE). Restart whenever this address does not answer on the bank port.
  if [[ -n "$was" && "$was" != "$now" ]] || [[ -n "$pinned" && "$pinned" != "$now" ]] \
    || { ! nc -z -w 3 "$now" "$FAKE_BANK_PORT" 2>/dev/null && { alive fakebank || ours_listener fakebank >/dev/null; }; }; then
    echo "this machine's private address is $now (was ${was:-unknown}); restarting the dev fakes that bind it"
    stop fakebank
    stop fakeapps
    stop tools
  fi
  echo "$now" >"$RUN_DIR/dev-address"
}

# A stack left running the other way holds the ports this one needs: the nine processes when this one runs the one
# process, the one process when it does not. A pid file left by a crash goes too, or it would answer for this stack.
stop_other_mode() {
  local svc
  if [[ "$MONO" == 1 ]]; then
    for svc in "${MONO_SERVICES[@]}"; do if [[ -f "$RUN_DIR/$svc.pid" ]]; then RAW_UNITS=1 stop "$svc"; fi; done
  elif [[ -f "$RUN_DIR/mono.pid" ]]; then
    stop mono
  fi
  # With no pid of its own on record it holds the ports in either mode, and what code it runs is unknown.
  if [[ -n "$(lost_mono)" ]]; then stop mono; fi
  return 0
}

stop_stale() {
  local extras pid svc why
  stop_other_mode
  stop_moved
  # uv + its python child are two pids; more than that is a leftover worker still claiming work.
  extras=$(stack_cmd_pids "ops_agents.api.worker" | wc -l | tr -d ' ')
  if (( extras > 2 )); then
    echo "worker: $extras processes still running; stopping them so one worker remains"
    stop worker
  fi
  for svc in "${CHECKED[@]}"; do
    if alive "$svc"; then
      why=$(stale_why "$svc")
      [[ -n "$why" ]] || why=$(settings_why "$svc")
      [[ -n "$why" ]] || continue
      echo "$svc: $why; restarting"
      stop "$svc"
    elif pid=$(ours_listener "$svc"); then
      # Pidfile lost after a crash or a start that skipped; the process is still this stack's module on this port, and
      # what code it runs is unknown.
      echo "$svc: leftover pid $pid with no record of what it runs; stopping it"
      stop_pids "$pid"
    fi
  done
}

check_fresh() {
  local failed=0
  for svc in "${PY_SERVICES[@]}"; do
    if stale "$svc"; then
      echo "$svc (pid $(cat "$(pidfile "$svc")"), :$(port_of "$svc")) $(stale_why "$svc")" >&2
      failed=1
    fi
  done
  return "$failed"
}

# Before the database is rebuilt: every Python service of this stack stops, so none keeps a connection or runs
# against a schema it did not create. A listener this script did not start is reported and the rebuild refused.
stop_for_reset() {
  local failed=0 pid
  for svc in "${PY_SERVICES[@]}"; do stop "$svc"; done
  for svc in "${PY_SERVICES[@]}"; do
    if pid=$(listener "$(port_of "$svc")") && [[ -n "$pid" ]]; then
      echo "$svc: :$(port_of "$svc") is served by pid $pid, not started by make up; stop it before the schema is rebuilt" >&2
      failed=1
    fi
  done
  return "$failed"
}

# Waits until every service this script started answers, so `make up` ends on a health table that means something.
wait_ready() {
  local deadline=$((SECONDS + ${OPS_READY_TIMEOUT:-90}))
  for svc in "${SERVICES[@]}"; do
    alive "$svc" || continue
    [[ -n "$(url_of "$svc")" ]] || continue
    until curl -s -o /dev/null --max-time 3 "$(url_of "$svc")"; do
      if ! alive "$svc"; then echo "$svc: exited during start; see ${LOG_DIR#"$PWD"/}/$(unit_of "$svc").log" >&2; break; fi
      if ((SECONDS > deadline)); then echo "$svc: not answering after ${OPS_READY_TIMEOUT:-90}s" >&2; break; fi
      sleep 1
    done
  done
}

row() {
  local name=$1 port=$2 url=$3 state=$4 owner=$5
  printf '  %-8s %-6s %-34s %-12s %s\n' "$name" "$port" "$url" "$state" "$owner"
}

owner_of() {
  local svc=$1 port=$2 pid
  if alive "$svc"; then echo "make up (pid $(cat "$(pidfile "$svc")"), auth $(started_auth "$svc"))"; return; fi
  pid=$(listener "$port") || true
  if [[ -n "$pid" ]]; then echo "other process (pid $pid)"; else echo "-"; fi
}

# The Docker VM's disk, seen from a container of an image the stack already has: when it fills, PostgreSQL goes into
# recovery and every service with it (2026-10-19). A warning only; OPS_DOCKER_DISK_WARN sets the percentage (80).
# A wedged Docker Desktop never returns from `docker run`, so each call is cut off after OPS_DOCKER_TIMEOUT_S (60) with
# perl's alarm (stock macOS has no timeout); the container carries the harness label with this shell's pid, so a start
# that hung is removed here and a reaper (ops_service_kit.harness_containers) finds one left by a killed run.
# The same 60 s is START_TIMEOUT_S in ops_service_kit/harness_containers.py and DOCKER_TIMEOUT_MS in usecase-runner/src/harness.ts.
docker_bounded() { perl -e 'alarm shift; exec @ARGV' "${OPS_DOCKER_TIMEOUT_S:-60}" docker "$@"; }

docker_disk() {
  command -v docker >/dev/null 2>&1 || return 0
  local used out rc=0 image=${OPS_DOCKER_DISK_IMAGE:-postgres:17-alpine} label="ops.harness.owner=$$" own
  out=$(docker_bounded run --rm --label "$label" --entrypoint df "$image" -P / 2>/dev/null) || rc=$?
  if (( rc == 142 )); then
    own=$(docker_bounded ps -aq --filter "label=$label" 2>/dev/null) || own=
    [[ -z "$own" ]] || docker_bounded rm -f $own >/dev/null 2>&1 || true
    echo "  WARNING: Docker did not start a container within ${OPS_DOCKER_TIMEOUT_S:-60} s; restart Docker Desktop" >&2
    return 0
  fi
  used=$(awk 'NR==2 {gsub("%", "", $5); print $5}' <<<"$out")
  [[ -n "$used" ]] || return 0
  if (( used >= ${OPS_DOCKER_DISK_WARN:-80} )); then
    echo "  WARNING: the Docker disk is ${used}% full (warns from ${OPS_DOCKER_DISK_WARN:-80}%). make db-sweep drops finished runs' databases; docker system df shows the rest" >&2
  else
    echo "  docker disk: ${used}% used"
  fi
}

# The background processes each service reports at /health/background: one row per process, its state and how
# long since its last pass. Late or stopped fails the command, so a stuck worker or relay shows here as on Govern >
# Background; not reported (an event-run process that has had nothing to do yet) does not. OPS_HEALTH_BACKGROUND=warn
# prints the same rows and leaves them out of the verdict, which then rests on the services, the worker and the fakes:
# a cloud box that slept answers on every port while its loops are hours late, until each runs its next pass.
background_rows() {
  local svc body bad=0
  printf '  %-8s %-18s %-14s %s\n' PROCESS KEY STATE "LAST RUN"
  for svc in agents files documents tools; do
    [[ " ${SERVICES[*]} " == *" $svc "* ]] || continue
    body=$(curl -s --max-time 5 "http://127.0.0.1:$(port_of "$svc")/health/background" || true)
    python3 - "$svc" "$body" <<'PY' || bad=1
import json, sys, time
svc, body = sys.argv[1], sys.argv[2]
try:
    processes = json.loads(body)["processes"]
except (ValueError, KeyError, TypeError):
    print(f"  {svc:<8} {'-':<18} {'DOWN':<14} no /health/background answer")
    sys.exit(1)
failed = False
for p in processes:
    ago = f"{int(time.time() - p['lastRunAt'])} s ago" if p.get("lastRunAt") else "never"
    state = p["state"].replace("_", " ")
    print(f"  {svc:<8} {p['key']:<18} {state:<14} {ago}" + (f" ({p['lastError']})" if p.get("lastError") else ""))
    # document_jobs reports the worst server of the last hour, so a dead one reads stopped beside a fresh beat. That
    # row alone does not count as failed: its loop runs on the new server. Fresh is under the 20 seconds after which a
    # loop reads late (ops_store/background.py, LATE_AFTER); a single server that hung reads stopped from 50.
    beating = time.time() - (p.get("lastRunAt") or 0) < 20
    if p["key"] == "document_jobs" and state == "stopped" and beating and not p.get("lastError"):
        print("           a server that was killed shows for up to an hour, the new one is running")
        continue
    failed = failed or p["state"] in ("late", "stopped")
sys.exit(1 if failed else 0)
PY
  done
  return $bad
}

health() {
  local failed=0 only=${1:-} code state pid
  echo "  stack: from $PWD at $(git rev-parse --short HEAD 2>/dev/null), ports offset ${OPS_PORT_OFFSET:-0}"
  if [[ "$MONO" == 1 ]]; then echo "  mode: one process (MONO=1) runs ${MONO_SERVICES[*]}; restarting one restarts them all"; fi
  printf '  %-8s %-6s %-34s %-12s %s\n' SERVICE PORT URL STATE OWNER
  for svc in "${SERVICES[@]}"; do
    [[ -n "$only" && "$only" != "$svc" ]] && continue
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$(url_of "$svc")" || true)
    if [[ "$code" == 2* ]]; then
      row "$svc" "$(port_of "$svc")" "$(url_of "$svc")" "ok ($code)" "$(owner_of "$svc" "$(port_of "$svc")")"
    else
      row "$svc" "$(port_of "$svc")" "$(url_of "$svc")" "DOWN" "$(owner_of "$svc" "$(port_of "$svc")")"
      failed=1
    fi
  done
  if alive worker && [[ "$(unit_of worker)" == mono && ! -f "$MONO_GO" ]]; then
    # The process is up and the worker inside it still waits for its go-ahead (`start worker`).
    row worker - - "held" "$(owner_of worker "")"
    failed=1
  elif alive worker; then
    row worker - - "running" "$(owner_of worker "")"
    if [[ -z "$only" ]]; then
      local extras
      extras=$(stack_cmd_pids "ops_agents.api.worker" | wc -l | tr -d ' ')
      if (( extras > 2 )); then
        row worker - - STALE "$((extras / 2)) processes still claiming work; make restart SVC=worker"
        failed=1
      fi
    fi
  elif [[ -z "$only" ]]; then row worker - - DOWN -; failed=1; fi
  [[ -z "$only" ]] && { background_rows || [[ "${OPS_HEALTH_BACKGROUND:-}" == warn ]] || failed=1; }
  if [[ -z "$only" ]]; then
    for svc in "${FAKES[@]}"; do
      # A CI runner has no bank sidecar and no use case there calls the bank: OPS_FAKEBANK=off leaves it out of the check.
      if [[ "$svc" == fakebank && "${OPS_FAKEBANK:-}" == off ]]; then
        row "$svc" "$(port_of "$svc")" - "off" "OPS_FAKEBANK=off"
      elif [[ "$svc" == fakeapps && "${OPS_FAKEAPPS:-}" == off ]]; then
        row "$svc" "$(port_of "$svc")" - "off" "OPS_FAKEAPPS=off"
      elif [[ "$svc" == fakeapps && "${OPS_INFRA:-}" == external ]] && ! fake_apps_up; then
        # Side containers start no fake app; a box that set one up as its own service has it running.
        row "$svc" "$(port_of "$svc")" - "off" "not set up on this machine"
      elif [[ -n "$(url_of "$svc")" ]]; then
        code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$(url_of "$svc")" || true)
        if [[ "$code" == 2* ]]; then state="ok ($code)"; else state=DOWN; failed=1; fi
        row "$svc" "$(port_of "$svc")" "$(url_of "$svc")" "$state" "$(owner_of "$svc" "$(port_of "$svc")")"
      elif [[ "${OPS_INFRA:-}" == external && "$svc" == fakebank ]]; then
        # Sidecar aliased as api.bank.test; it does not listen on this container's address.
        local bank="https://api.bank.test:$FAKE_BANK_PORT/openapi.json"
        code=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 5 "$bank" || true)
        if [[ "$code" == 2* ]]; then
          row "$svc" "$(port_of "$svc")" "https://api.bank.test:$FAKE_BANK_PORT" "ok ($code)" "compose sidecar"
        else
          row "$svc" "$(port_of "$svc")" "https://api.bank.test:$FAKE_BANK_PORT" DOWN "compose sidecar"
          failed=1
        fi
      elif nc -z -w 3 "$(private_address)" "$(port_of "$svc")" 2>/dev/null; then
        row "$svc" "$(port_of "$svc")" "https (private address)" "ok (tcp)" "$(owner_of "$svc" "$(port_of "$svc")")"
      elif pid=$(listener "$(port_of "$svc")") && [[ -n "$pid" ]]; then
        # Listening, but not at this machine's address now: started before the network changed.
        row "$svc" "$(port_of "$svc")" "https (private address)" "STALE" "pid $pid listens on an old address"
        failed=1
      else
        row "$svc" "$(port_of "$svc")" "https (private address)" DOWN -; failed=1
      fi
    done
  fi
  if [[ -z "$only" || "$only" == tools ]] && alive tools && [[ -f "$RUN_DIR/tools.pinned" ]]; then
    local pinned now
    pinned=$(cat "$RUN_DIR/tools.pinned") now=$(private_address)
    if [[ "$pinned" == "$now" ]]; then
      row mailpin - "dev mail and bank at $now" ok -
    else
      row mailpin - "dev mail and bank at $pinned" STALE "this machine is now $now: make restart SVC=tools"
      failed=1
    fi
  fi
  if [[ -z "$only" ]]; then
    if [[ "${OPS_INFRA:-}" == external ]]; then
      opa_health="${OPS_OPA_URL:-http://opa:8181}/health"
      opa_port=8181
      # The database the services use (a CI job's service container is localhost:5477, a devcontainer's is postgres:5432).
      pg_host=postgres
      pg_port=5432
      if [[ -n "${OPS_DATABASE_URL:-}" ]]; then
        read -r pg_host pg_port < <(python3 -c 'import sys; from urllib.parse import urlsplit as u; x=u(sys.argv[1]); print(x.hostname or "postgres", x.port or 5432)' "$OPS_DATABASE_URL")
      fi
    else
      opa_health="http://127.0.0.1:$OPA_PORT/health"
      opa_port=$OPA_PORT
      pg_host=127.0.0.1
      pg_port=$PG_PORT
    fi
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$opa_health" || true)
    if [[ "$code" == 2* ]]; then row opa "$opa_port" "$opa_health" "ok ($code)" compose; else row opa "$opa_port" "$opa_health" DOWN compose; failed=1; fi
    if nc -z "$pg_host" "$pg_port" 2>/dev/null; then row postgres "$pg_port" "tcp://$pg_host:$pg_port" "ok (tcp)" compose; else row postgres "$pg_port" "tcp://$pg_host:$pg_port" DOWN compose; failed=1; fi
  fi
  [[ -z "$only" ]] && docker_disk
  rev_warnings "$only"
  return "$failed"
}

# Each running service whose recorded start is not this checkout at HEAD, one "<svc> <why>" line each. Any commit
# counts, docs and tests included: a service two commits behind its neighbour answered 500 on routes the neighbour had
# changed, and a use case run against it proves code the branch no longer has.
off_head() {
  local svc root rev head seen=" "
  head=$(git rev-parse HEAD 2>/dev/null) || return 0
  for svc in "${CHECKED[@]}"; do
    [[ -n "${1:-}" && "$1" != "$svc" ]] && continue
    # The one process is reported once, under its own name, not once per service it runs.
    if [[ -z "${1:-}" ]]; then svc=$(unit_of "$svc"); fi
    [[ "$seen" == *" $svc "* ]] && continue
    seen+="$svc "
    alive "$svc" || continue
    if ! read -r root rev <"$(stampfile "$svc")" 2>/dev/null; then echo "$svc started with no record of its commit"; continue; fi
    # OPS_STACK_TREE: a box runs use cases in ~/uc against the stack started from ~/ops-ai; sprite-lane.sh names that one tree.
    if [[ "$root" != "$PWD" && "$root" != "${OPS_STACK_TREE:-}" ]]; then echo "$svc runs from $root"; continue; fi
    [[ "$rev" == "$head" ]] || echo "$svc runs ${rev:0:8}, HEAD is ${head:0:8}"
  done
}

# Informational only; the exit status of health stays what the probes decide.
rev_warnings() {
  local svc why
  while read -r svc why; do
    echo "  WARNING: $svc ${why/HEAD is/tree is at}; restart with make restart SVC=$svc"
  done < <(off_head "${1:-}")
  return 0
}

# Before a use case or walk runs against the stack `make up` started: one line a hand-back can quote, FRESH=1 with the
# commit served, or FRESH=0 per service off HEAD. Warns by default, since most use cases start their own stack;
# OPS_REQUIRE_FRESH=1 refuses; a stack started from another tree is refused always. Quiet when nothing of the stack runs.
head_fresh() {
  local lines line any=0 svc
  lines=$(off_head)
  if [[ -n "$lines" ]]; then
    while read -r line; do echo "FRESH=0 $line; make up restarts it"; done <<<"$lines"
    # A stack another tree started answers in this tree's name: the run would prove that tree's code. Always refused.
    if grep -q " runs from " <<<"$lines"; then
      echo "refused: the stack answering was started from another tree, not this one ($PWD). Start this tree's own: make up OPS_INFRA=shared OPS_PORT_OFFSET=<N> (an offset no other stack uses), then run the use cases with the same OPS_PORT_OFFSET" >&2
      return 1
    fi
    if [[ "${OPS_REQUIRE_FRESH:-0}" == 1 ]]; then
      echo "refused: the running stack is not this checkout at HEAD (OPS_REQUIRE_FRESH=1)" >&2
      return 1
    fi
    return 0
  fi
  for svc in "${CHECKED[@]}"; do alive "$svc" && any=1 && break; done
  ((any)) && echo "FRESH=1 stack serves $(git rev-parse --short=9 HEAD)"
  return 0
}

# Which of the two `down` is about to stop; nothing when neither runs.
down_says() {
  local svc
  if alive mono || [[ -n "$(lost_mono)" ]]; then echo "down: stopping the one process (MONO=1) and what runs beside it"; return; fi
  for svc in "${MONO_SERVICES[@]}"; do
    if RAW_UNITS=1 alive "$svc"; then echo "down: stopping a process for each service (MONO=0)"; return; fi
  done
  return 0
}

# The name a service's log lines carry (service.name), which picks its lines out of the one process's log.
log_name() { case "$1" in worker) echo agents-worker ;; *) echo "$1-service" ;; esac; }

logs() {
  known "${1:-}"
  local unit file name out
  unit=$(unit_of "$1")
  file=$LOG_DIR/$unit.log
  [[ -f "$file" ]] || { echo "no log yet: ${LOG_DIR#"$PWD"/}/$unit.log (start it with make up)" >&2; exit 1; }
  if [[ "$unit" == mono && "$1" != mono ]]; then
    # One log for the process; every line names the service that wrote it. SVC=mono shows them all.
    name="\"service.name\":\"$(log_name "$1")\""
    if [[ "${OPS_LOGS_FOLLOW:-1}" == 1 ]]; then
      tail -n +1 -f "$file" | grep --line-buffered -F "$name"
    else
      out=$(grep -F "$name" "$file" || true)
      tail -n "${OPS_LOGS_LINES:-50}" <<<"$out"
    fi
    return
  fi
  if [[ "${OPS_LOGS_FOLLOW:-1}" == 1 ]]; then tail -n 50 -f "$file"; else tail -n "${OPS_LOGS_LINES:-50}" "$file"; fi
}

MONO=${OPS_STACK_MONO:-$(started_mode)}
# The one process starts at its first service, models, and its tools-service trusts the certificates that are there
# then: the fake bank and the fake apps go first, and `up` waits for them as it does before tools-service of its own.
if [[ "$MONO" == 1 && "${OPS_INFRA:-}" != external ]]; then UP_SERVICES=(fakeai fakebank fakeapps models "${SERVICES[@]}" worker); fi

case "${1:-}" in
  up)
    # --no-worker leaves the worker to the caller: make up seeds the mailboxes' secrets and egress hosts first.
    if [[ "${2:-}" == --no-worker ]]; then HOLD_WORKER=1; fi
    for svc in "${UP_SERVICES[@]}"; do
      [[ "${2:-}" == --no-worker && "$svc" == worker ]] && continue
      start "$svc"
      # tools-service loads the fake bank's certificate when it starts, and the bank writes it on its first start.
      if [[ "$svc" == fakebank ]]; then
        for _ in $(seq 1 60); do [[ -s "$RUN_ABS/fake-bank/bank.crt" ]] && listener "$FAKE_BANK_PORT" >/dev/null && break; sleep 0.5; done
      fi
      # The same for the fake apps: their names and certificate reach tools-service only once they listen.
      if [[ "$svc" == fakeapps && "${OPS_FAKEAPPS:-}" != off ]]; then
        for _ in $(seq 1 60); do fake_apps_up && listener "$FAKE_APPS_PORT" >/dev/null && break; sleep 0.5; done
      fi
    done
    wait_ready
    ;;
  down)
    down_says
    for svc in "${SERVICES[@]}" "${WORKERS[@]}" "${FAKES[@]}"; do stop "$svc"; done
    # Whichever way the stack was started: the one process, and a service left running as a process of its own.
    MONO=1
    stop mono
    for svc in "${MONO_SERVICES[@]}"; do RAW_UNITS=1 stop "$svc"; done
    rm -f "$MONO_GO"
    ;;
  restart-scope) known "${2:-}"; restart_scope "$2" ;;
  stop-scope) known "${2:-}"; stop_scope "$2" ;;
  # 1 when this run works on the one process, else 0; make holds a restart to it while the pid files are gone.
  mode) echo "$MONO" ;;
  migration-dirs) known "${2:-}"; migration_dirs "$2" ;;
  restart)
    if [[ -n "${2:-}" ]]; then known "$2"; restart_scope "$2"; stop "$2"; start "$2"; else for svc in "${SERVICES[@]}"; do stop "$svc"; done; for svc in "${SERVICES[@]}"; do start "$svc"; done; fi
    wait_ready
    ;;
  start) known "${2:-}"; start "$2"; wait_ready ;;
  stop) known "${2:-}"; stop "$2" ;;
  health) [[ -n "${2:-}" ]] && known "$2"; health "${2:-}" ;;
  logs) logs "${2:-}" ;;
  # The command a service starts with, for checks such as scripts/tests/test_stack_service_urls.py.
  cmd) known "${2:-}"; cmd_of "$2" ;;
  stop-stale) stop_stale ;;
  note-migrations) note_migrations ;;
  check-fresh) check_fresh ;;
  head-fresh) head_fresh ;;
  stop-for-reset) stop_for_reset ;;
  # Writes each service's environment file for the one process without starting it.
  mono-env) mono_env ;;
  *) echo "usage: scripts/stack.sh up [--no-worker]|down|restart [svc]|health [svc]|start <svc>|stop <svc>|logs <svc>" >&2; exit 2 ;;
esac
if ((${#STILL_RUNNING[@]})); then exit 1; fi
