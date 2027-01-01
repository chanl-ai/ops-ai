"""What every Python use case script shares: checks that print PASS or FAIL, and services started on the scripted
model on the use-case ports.

The runner (packages/usecase-runner) puts this folder on PYTHONPATH and reads the output: one `PASS <name>` or
`FAIL <name>: <detail>` line per check. A script that prints no check line fails, so a script that silently skips
its assertions cannot pass. Services are started fresh per script and stopped when it ends; a port already in use is
refused rather than reused, so a script never reads another session's state.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from deployed_guard import MODEL_ROUTE, STAGING_HOST_VAR, host_refusal, script_refusal

from ops_service_kit.opa_server import opa_server
from ops_signin.fake_idp import self_signed

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from own_upload import own_upload_url  # noqa: E402


def _exit_on(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


# Python ends on SIGTERM or SIGHUP without unwinding, so a killed script left every service it started running. Raised
# as SystemExit, each context manager's finally stops what it started.
signal.signal(signal.SIGTERM, _exit_on)
signal.signal(signal.SIGHUP, _exit_on)


def _start(
    argv: list[str], *, cwd: Path, env: dict[str, str], stdin: Any = None, stdout: Any = None, stderr: Any = None
) -> subprocess.Popen[bytes]:
    """A process in its own group, so stopping it reaches what its wrapper (uv) started."""
    # A service signs callers in unless told otherwise, so a run that names no sign-in gets the fixed dev user; and one
    # given platform-service's internal port is given its address, as every service here runs on this machine.
    env = {"OPS_AUTH_MODE": "dev", **env}
    # Whatever address the shell exported is the shared stack's, so the run's own port decides.
    if internal_port := env.get("OPS_PLATFORM_INTERNAL_PORT"):
        env["OPS_PLATFORM_INTERNAL_URL"] = f"http://127.0.0.1:{internal_port}"
    # Every service, worker and fake starts here, so this one refusal covers those with no name check of their own.
    if BASE_URL:
        _deployed_guard()
        raise SystemExit(
            f"FAIL refused by the deployed-host guard: {argv[-1]} would start a local process on this machine; "
            "a run against a deployed host starts none"
        )
    return subprocess.Popen(argv, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr, start_new_session=True)


def _stop(proc: subprocess.Popen[bytes], grace: float = 10) -> None:
    """SIGTERM to the process's group, then SIGKILL to whatever outlived `grace` seconds. macOS answers EPERM rather
    than ESRCH for a group whose members have all exited and wait to be reaped, so either error means it is gone."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        proc.poll()  # reaps the leader, which would otherwise keep its group alive as a zombie
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        end = time.monotonic() + grace
        while time.monotonic() < end:
            proc.poll()
            try:
                os.killpg(proc.pid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.2)


ROOT = Path(__file__).resolve().parents[3]
# A deployed host to run the same scripts against (`OPS_USECASE_BASE_URL=https://<host>`): its one origin answers for
# every service, its database is migrated by its own deploy, and nothing here starts a process or makes a database.
BASE_URL = os.environ.get("OPS_USECASE_BASE_URL", "").rstrip("/")
# `local` (the default): a stack this run starts, dev headers and the seeded dev people. `staging`: the deployed host in
# OPS_USECASE_BASE_URL, signed in as the staging role accounts; dev headers are never sent there.
OPS_ENV = os.environ.get("OPS_ENV") or ("staging" if BASE_URL else "local")
if OPS_ENV not in ("local", "staging") or (OPS_ENV == "staging") != bool(BASE_URL):
    raise SystemExit("FAIL OPS_ENV=staging goes with OPS_USECASE_BASE_URL (make usecase-test ENV=staging sets both)")
# The services the deployed origin routes at /api/<service>/ (deploy/fly/Caddyfile); any other is not reachable there.
ROUTED = frozenset({"platform", "agents", "tools", "kb", "files", "documents"})
USECASES = Path(__file__).resolve().parents[1]
# The services a deployed host runs; a fake provider, a proxy or a sign-in server stays on this machine.
DEPLOYED = frozenset({"agents", "tools", "models", "kb", "files", "documents", "platform", "runner"})
# The plugins checkout every use case loads plugins from; nightly and worktree runs point it elsewhere.
PLUGINS_REPO = Path(os.environ.get("OPS_PLUGINS_REPO") or ROOT.parent / "ops-ai-plugins")
AGENTS_DIR = ROOT / "services" / "agents-service"
AGENTS_PORT = int(os.environ.get("OPS_USECASE_AGENTS_PORT", "8790"))
TOOLS_PORT = int(os.environ.get("OPS_USECASE_TOOLS_PORT", "8791"))
MODELS_PORT = int(os.environ.get("OPS_USECASE_MODELS_PORT", "8792"))
KB_PORT = int(os.environ.get("OPS_USECASE_KB_PORT", "8793"))
RUNNER_PORT = int(os.environ.get("OPS_USECASE_RUNNER_PORT", "8795"))
# The runner does not assign this one yet; unset, a free port, so two runs never share it.
FILES_PORT = int(os.environ.get("OPS_USECASE_FILES_PORT", "0"))
# The runner hands each run its own documents port; a free port picked here can be one the runner gave another service.
DOCUMENTS_PORT = int(os.environ.get("OPS_USECASE_DOCUMENTS_PORT", "0"))
# The committed fake-OpenAI rules (the levy's and the banker demo's), for fake_openai(DEMO_RULES).
DEMO_RULES = ROOT / "services" / "models-service" / "seed" / "demo-fake-openai"
CONSOLE_PORT = int(os.environ.get("OPS_USECASE_CONSOLE_PORT", "3018"))
PLATFORM_PORT = int(os.environ.get("OPS_USECASE_PLATFORM_PORT", "8810"))
PLATFORM_INTERNAL_PORT = int(os.environ.get("OPS_USECASE_PLATFORM_INTERNAL_PORT", "8811"))
IDP_PORT = int(os.environ.get("OPS_USECASE_IDP_PORT", "8797"))
DB = os.environ.get("OPS_USECASE_DB", "ops_usecase")


def evidence_dir(name: str, *parts: str) -> Path:
    """The one place a use case writes anything (not created here): OPS_EVIDENCE_DIR, else .logs/usecases/, ignored by
    git. `name` is the case's id; a leading `uc-` is dropped so `uc-224` and `224` are one folder, as in the Node
    harness's evidenceDir(). scripts/check_usecase_outputs.py fails a use-case script that writes anywhere else."""
    root = Path(os.environ.get("OPS_EVIDENCE_DIR", ROOT / ".logs" / "usecases"))
    return root.joinpath(name.removeprefix("uc-"), *parts)


def _case_id() -> str:
    """The running script's case: `uc-NNN` in its file name, else the file name without its test- or evidence- prefix."""
    stem = Path(sys.argv[0]).stem
    found = re.search(r"uc-(\d+)", stem)
    return found.group(1) if found else re.sub(r"^(test|evidence)-", "", stem) or "run"


# The services' logs for this script; a script that reads a service's log reads it here.
LOG_DIR = evidence_dir(_case_id(), "logs")
# The dev user's own team, where the dev seeds put the fixture knowledge; a thread runs in the team it was made in.
TEAM = {"X-Team-Id": "team_ops"}


def dev_user(name: str, *, team: str | None = None) -> dict[str, str]:
    """The dev-auth headers for a seeded person (and the team they act in): the one place a script gets them. Refused on
    a deployed host, which runs outside dev mode and never takes them."""
    if OPS_ENV != "local":
        raise SystemExit("FAIL dev headers are local only; sign in with as_role(api, role) to run on staging")
    return {"X-Dev-User": name} | in_team(team)


def approver(team: str = "team_ops") -> dict[str, str]:
    """The dev headers of the person who decides what someone else asked for: the seed's approver (Maya Okafor),
    acting in `team`. A held write is refused to the person who asked for it (403 `own_request`, the gateway's
    `OwnRequests.refusal` in services/tools-service/src/ops_tools/modules/policy.py); `Access.can` lets the role-less
    dev caller decide its own request, so the refusal a script meets is the gateway's. A script decides as this person."""
    return dev_user("m.okafor@harborpine.example", team=team)


def in_team(team: str | None) -> dict[str, str]:
    """The header that names the team a call acts in, beside a session token or dev headers."""
    return {"X-Team-Id": team} if team else {}


def local_url(port: int) -> str:
    """The address of a service this run started, on its port."""
    return f"http://127.0.0.1:{port}"


def _external_host() -> str:
    """host:port of the side-container database. OPS_INFRA=external is set in the devcontainer (host `postgres`) and
    in CI, whose runner reaches the service container on localhost; OPS_DATABASE_URL names whichever applies."""
    netloc = urlsplit(os.environ.get("OPS_DATABASE_URL", "")).netloc.rpartition("@")[2]
    return netloc or "postgres:5432"


def pg_url(db: str = DB, driver: str = "postgresql+asyncpg") -> str:
    """The URL of database `db` by make/env.mk's rule: the devcontainer's side container (OPS_INFRA=external,
    `postgres:5432`), or this machine's compose PostgreSQL on OPS_PG_PORT."""
    if os.environ.get("OPS_INFRA") == "external":
        return f"{driver}://ops:ops@{_external_host()}/{db}"
    # `infra_port`: 5477 plus OPS_PORT_OFFSET, and the base on OPS_INFRA=shared (an offset stack reuses that database).
    offset = 0 if os.environ.get("OPS_INFRA") == "shared" else int(os.environ.get("OPS_PORT_OFFSET") or 0)
    return f"{driver}://ops:ops@localhost:{os.environ.get('OPS_PG_PORT') or 5477 + offset}/{db}"


# Counts of this run's checks, read by finish().
_tally = {"checked": 0, "failed": 0}


def check(name: str, ok: bool, detail: Any = "") -> bool:
    _tally["checked"] += 1
    if ok:
        print(f"PASS {name}", flush=True)
    else:
        _tally["failed"] += 1
        print(f"FAIL {name}: {detail}", flush=True)
    return ok


def house_check(name: str, ok: bool, detail: Any = "") -> bool:
    """A check the harness makes for itself (what the run made is deleted, what earlier runs left is swept). A pass prints
    HOUSE, which the runner does not count as one of the script's checks and finish() does not count either, so a script
    whose own checks never ran cannot pass on the harness's. A failure prints FAIL and fails the run."""
    if ok:
        print(f"HOUSE {name}", flush=True)
    else:
        _tally["failed"] += 1
        print(f"FAIL {name}: {detail}", flush=True)
    return ok


def service_headers(
    audience: str,
    *,
    tenant: str = "local",
    service: str = "agents",
    scopes: list[str] | None = None,
    team: str | None = None,
) -> dict[str, str]:
    """A calling service's Ed25519 token for `audience` (the dev key, dev only), naming the tenant it acts for and,
    when given, the `area:action` scopes and team it claims; the callee caps the scopes by `service`."""
    from ops_identity import dev_service_signer, mint_service_token

    token = mint_service_token(
        dev_service_signer(),
        service=service,
        audience=audience,
        tenant_id=tenant,
        ttl_s=600,
        scopes=scopes,
        team_id=team,
    )
    return {"Authorization": f"Bearer {token}"}


def finish() -> None:
    if _tally["checked"] == 0:
        print("FAIL no checks ran", flush=True)
        sys.exit(1)
    sys.exit(1 if _tally["failed"] else 0)


def sse(raw: str) -> list[dict[str, Any]]:
    """Splits a stream the way apps/console/src/lib/api/chat-http.ts does: blank-line frames, data lines."""
    out: list[dict[str, Any]] = []
    for frame in raw.split("\n\n"):
        data = "".join(line[5:].strip() for line in frame.split("\n") if line.startswith("data:"))
        if data:
            out.append(json.loads(data))
    return out


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def _wait(url: str, proc: subprocess.Popen[bytes], log: Path, timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SystemExit(f"FAIL service exited before it was healthy; log: {log}\n{log.read_text()[-2000:]}")
        try:
            if httpx.get(url, timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    proc.terminate()
    raise SystemExit(f"FAIL {url} not healthy after {timeout}s; log: {log}")


_EMPTY_PLUGINS = tempfile.mkdtemp(prefix="usecase-plugins-")
# The process of each service this run started and has not stopped, by its port.
_SERVED: dict[int, subprocess.Popen[bytes]] = {}


def _env() -> dict[str, str]:
    # The root .env, exported by make, routes the shared stack through models-service, and make exports the stack's
    # platform-service URL; a use case stack builds its own routes (or none), so the shared values never reach its
    # services. An inherited OPS_PLATFORM_URL made a stack without platform-service build policy readers that fail
    # closed: every publish waited for a review. The shared stack's fake bank CA and name map are its own too (a use
    # case's bank passes its own): in the devcontainer the .env CA is a host path, and tools-service failed at start.
    dropped = (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPS_MODELS_URL",
        "OPS_MODELS_KEY",
        "OPS_MODELS_FAKE_OPENAI_URL",
        "OPS_PLATFORM_URL",
        "OPS_EGRESS_CA_FILE",
        "OPS_EGRESS_RESOLVE",
        # The shell's model endpoint: models-service would move openai-local off the run's fake to it.
        "OPENAI_API_TYPE",
        "OPENAI_API_BASE",
        "OPENAI_BASE_URL",
        "OPENAI_API_VERSION",
        "OPENAI_API_REGION",
    )
    env = {k: v for k, v in os.environ.items() if k not in dropped}
    env.pop("VIRTUAL_ENV", None)
    # A run loads only the plugins its use case names (OPS_PLUGIN_PATHS); the repo's plugins/ folder holds whatever was
    # installed there last, and a plugin in both places loads from neither.
    env.setdefault("OPS_PLUGINS_DIR", _EMPTY_PLUGINS)
    # Where the run's platform-service keeps its internal port, for every process a use case starts with sign-in on:
    # the address make exports is the shared stack's.
    env["OPS_PLATFORM_INTERNAL_URL"] = f"http://127.0.0.1:{PLATFORM_INTERNAL_PORT}"
    # A service signs callers in unless told otherwise; a run that names no sign-in gets the fixed dev user.
    env.setdefault("OPS_AUTH_MODE", "dev")
    # Named for the same reason: sign-in leaves a local caller uncounted only where dev is set, not defaulted.
    env.setdefault("OPS_ENVIRONMENT", "dev")
    return env


_GUARDED = False


def _deployed_guard() -> None:
    """Every use of a deployed host passes here first: its host is the one in OPS_USECASE_STAGING_HOST and not named
    for production, and the script that is running is an api script the registry marks safe for a deployed host."""
    global _GUARDED
    if not BASE_URL or _GUARDED:
        return
    main = getattr(sys.modules.get("__main__"), "__file__", None)
    reason = host_refusal(BASE_URL, os.environ.get(STAGING_HOST_VAR)) or script_refusal(
        main, (USECASES / "README.md").read_text()
    )
    if reason:
        raise SystemExit(f"FAIL refused by the deployed-host guard: {reason}")
    _GUARDED = True


def _prepare(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes] | None:
    """A migration or seed a run does before it starts a service. A deployed host (OPS_USECASE_BASE_URL) had its
    own at deploy, and a script must not write to its database."""
    if BASE_URL:
        _deployed_guard()
        return None
    done = subprocess.run(argv, **{**kwargs, "check": False})
    if kwargs.get("check") and done.returncode:
        # A captured migrate would otherwise fail with only its exit status, hiding why.
        for out in (done.stdout, done.stderr):
            if out:
                sys.stderr.write(out.decode(errors="replace") if isinstance(out, bytes) else str(out))
        raise subprocess.CalledProcessError(done.returncode, argv, done.stdout, done.stderr)
    return done


@contextmanager
def _serve(
    name: str, argv: list[str], port: int, env: dict[str, str], *, health: str = "/health", cwd: Path = AGENTS_DIR
) -> Generator[str]:
    if BASE_URL and name in DEPLOYED:
        _deployed_guard()
        # The service is already up behind the origin: it must answer its health route, and it is never stopped here.
        if name not in ROUTED:
            raise SystemExit(f"FAIL {name} is not routed on the deployed origin (deploy/fly/Caddyfile)")
        url = f"{BASE_URL}/api/{name}"
        if httpx.get(f"{url}{health}", timeout=15).status_code != 200:
            raise SystemExit(f"FAIL {url}{health} is not healthy")
        yield url
        return
    if BASE_URL:
        _deployed_guard()
        raise SystemExit(
            f"FAIL refused by the deployed-host guard: {name} would start a local service on this machine; "
            "a run against a deployed host starts none"
        )
    if not _port_free(port):
        raise SystemExit(f"FAIL port {port} is already in use; stop that process or set OPS_USECASE_*_PORT")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = LOG_DIR / f"{name}-{port}.log"
    with log.open("ab") as fh:
        proc = _start(argv, cwd=cwd, env=env, stdout=fh, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        _wait(f"{base}{health}", proc, log)
        _SERVED[port] = proc
        yield base
    finally:
        _SERVED.pop(port, None)
        _stop(proc)


@contextmanager
def silent(port: int) -> Generator[None]:
    """The service this run started on `port` accepts connections and answers nothing until the block ends. No other
    program is ever paused: a port this run serves nothing on fails."""
    proc = _SERVED.get(port)
    if proc is None:
        raise SystemExit(f"FAIL setup: this run started no service on port {port}")
    os.killpg(proc.pid, signal.SIGSTOP)
    try:
        yield
    finally:
        os.killpg(proc.pid, signal.SIGCONT)


# How each running service of this run that sends or takes acting-for tokens signs callers in, by its name.
_SIGN_IN: dict[str, str] = {}


@contextmanager
def same_sign_in(name: str, mode: str) -> Generator[None]:
    """tools-service refuses every approved write whose sender signs callers in another way than it does, so a run
    that mixes the two stops here. A run without tools-service may mix them."""
    _SIGN_IN[name] = mode
    try:
        if "tools-service" in _SIGN_IN and len(set(_SIGN_IN.values())) > 1:
            raise SystemExit(f"FAIL tools-service runs in another sign-in mode than its callers: {_SIGN_IN}")
        yield
    finally:
        _SIGN_IN.pop(name, None)


@contextmanager
def agents(
    *,
    cors: list[str] | None = None,
    gateway_url: str | None = None,
    models_url: str | None = None,
    models_key: str | None = None,
    model_alias: str | None = None,
    kb_url: str | None = None,
    env: dict[str, str] | None = None,
    timer_poll_seconds: float | None = None,
) -> Generator[httpx.Client]:
    """The agents service on the scripted model, with its own migrated database. With `models_url` it asks that
    models-service which model aliases an agent may name; with `models_key` too, its turns run there, on the scripted
    provider, spending from that key. `model_alias` is the runtime's alias for agents that name none."""
    argv = ["uv", "run", "python", "scripts/scripted_server.py", "--port", str(AGENTS_PORT), "--db", DB]
    for origin in cors or []:
        argv += ["--cors", origin]
    if gateway_url:
        argv += ["--gateway-url", gateway_url]
    if timer_poll_seconds is not None:
        # The timer poller, the one scheduler; off unless a use case waits on a timer (no HTTP route fires one).
        argv += ["--timer-poll-seconds", str(timer_poll_seconds)]
    extra = env or {}
    env = _env()
    # `env` adds OPS_* values a use case needs, e.g. OPS_AGENTS_SEED_FILE for the demo's agents.
    env.update(extra)
    if models_url:
        env["OPS_MODELS_URL"] = models_url
    if models_key:
        env["OPS_MODELS_KEY"] = models_key
    if model_alias:
        env["OPS_MODEL_ALIAS"] = model_alias
    if kb_url:
        env["OPS_KB_URL"] = kb_url
    # Tool module reviews decided in Reviews are applied in tools-service, with or without a gateway.
    env.setdefault("OPS_TOOLS_URL", f"http://127.0.0.1:{TOOLS_PORT}")
    with ExitStack() as stack:
        if kb_url is None:
            # Every agents stack has a knowledge service: without one, agents that hold knowledge bases are refused.
            files = stack.enter_context(tempfile.TemporaryDirectory(prefix="usecase-kb-"))
            kb_client = stack.enter_context(kb(Path(files)))
            seed_fixture_knowledge(str(kb_client.base_url), kb_client.files_url)
            env["OPS_KB_URL"] = str(kb_client.base_url).rstrip("/")
        stack.enter_context(same_sign_in("agents-service", env["OPS_AUTH_MODE"]))
        base = stack.enter_context(_serve("agents", argv, AGENTS_PORT, env))
        yield stack.enter_context(httpx.Client(base_url=base, timeout=60))


@contextmanager
def engine_worker(name: str, env: dict[str, str] | None = None) -> Generator[subprocess.Popen[bytes]]:
    """The workflow worker on the use case database, polling every 0.2 s, logging to `worker-<name>.log` in LOG_DIR.
    `env` adds the services a use case's steps call (OPS_GATEWAY_URL, OPS_MODELS_URL, ...)."""
    full = _env() | {"OPS_DATABASE_URL": pg_url(), "OPS_ENGINE_POLL_SECONDS": "0.2"} | (env or {})
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with same_sign_in(f"worker {name}", full["OPS_AUTH_MODE"]):
        with (LOG_DIR / f"worker-{name}.log").open("ab") as fh:
            proc = _start(
                ["uv", "run", "python", "-m", "ops_agents.api.worker"], cwd=AGENTS_DIR, env=full, stdout=fh, stderr=fh
            )
        try:
            yield proc
        finally:
            _stop(proc, grace=15)


def until(
    what: Callable[[], Any],
    timeout: float = 60,
    *,
    clock: Callable[[], float] = time.monotonic,
    pause: Callable[[float], None] = time.sleep,
) -> Any:
    """What `what` returns once it is truthy; None after `timeout` seconds. `clock` and `pause` are injectable so a
    wait that must give up can be tested without waiting."""
    deadline = clock() + timeout
    while clock() < deadline:
        if found := what():
            return found
        pause(0.3)
    return None


@contextmanager
def models(settings: dict[str, str] | None = None) -> Generator[str]:
    """models-service on the use-case database, seeded with its scripted aliases (bank-standard, bank-reasoning,
    bank-embed). `settings` adds OPS_* values, e.g. OPS_MODELS_FAKE_OPENAI_URL. Yields its base URL."""
    migrate = ["uv", "run", "python", "scripts/scripted_server.py", "--port", "0", "--db", DB, "--migrate-only"]
    _prepare(migrate, cwd=AGENTS_DIR, env=_env(), check=True, capture_output=True)
    env = _env()
    env["OPS_DATABASE_URL"] = pg_url()
    env["OPS_MODELS_PORT"] = str(MODELS_PORT)
    env.update(settings or {})
    _prepare(
        ["uv", "run", "alembic", "upgrade", "head"],
        cwd=ROOT / "services" / "models-service",
        env=env,
        check=True,
        capture_output=True,
    )
    with _serve("models", ["uv", "run", "python", "-m", "ops_models"], MODELS_PORT, env) as base:
        yield base


class Kb(httpx.Client):
    """A client of the run's kb-service, with the files-service it reads its files from and, when started, the
    documents-service that reads what is in them."""

    files_url: str = ""
    documents_url: str = ""


@contextmanager
def kb(
    files_dir: Path,
    *,
    models_url: str | None = None,
    platform_url: str | None = None,
    document_types: bool = False,
    agents_url: str | None = None,
    documents_env: dict[str, str] | None = None,
    env: dict[str, str] | None = None,
) -> Generator[Kb]:
    """kb-service on the use-case database, its own migration chain applied, reading its files from a files-service
    (dev auth, scanning off) keeping objects under `files_dir`. Yields a client; its base URL is what agents() takes as
    `kb_url`, and `files_url` is where a seed puts the files it adds to a source. With `models_url` or `document_types`
    a documents-service starts beside them, its extractions calling the model at `models_url` and reading the
    workspace floor at `platform_url`; `document_types` seeds the demo's document types the levy workflows name. With
    `agents_url` files-service delivers its service events (file.deleted) there. documents-service always starts, since
    kb-service indexes each file from its reading there; `documents_env` adds settings to it (e.g. platform sign-in),
    for a use case that calls it beside an agents stack: agents() starts kb() and its files-service, so a files-service
    of the use case's own takes the same port."""
    # The agents chain creates the run's database; files-service and kb-service migrate into it after.
    migrate = ["uv", "run", "python", "scripts/scripted_server.py", "--port", "0", "--db", DB, "--migrate-only"]
    _prepare(migrate, cwd=AGENTS_DIR, env=_env(), check=True, capture_output=True)
    with ExitStack() as stack:
        store = stack.enter_context(files(files_dir, scanning="off", platform_auth=False, agents_url=agents_url))
        files_url = str(store.base_url).rstrip("/")
        # A finished reading reaches this kb-service, which indexes the items waiting on it.
        reading_env = {"OPS_KB_URL": f"http://127.0.0.1:{KB_PORT}", **(documents_env or {})}
        reader = stack.enter_context(
            documents(
                files_url, models_url=models_url, platform_url=platform_url, agents_url=agents_url, env=reading_env
            )
        )
        documents_url = str(reader.base_url).rstrip("/")
        if document_types:
            # The demo's document types (levy_notice v1 and its samples), which the seeded levy workflows name.
            _prepare(
                [
                    "uv", "run", "python", "scripts/seed_document_types.py",
                    "--documents", documents_url, "--files", files_url, "--dev",
                ],
                cwd=ROOT / "services" / "documents-service",
                env=_env(),
                check=True,
                capture_output=True,
            )  # fmt: skip
        given = env or {}
        env = _env()
        env["OPS_DATABASE_URL"] = pg_url()
        env["OPS_KB_PORT"] = str(KB_PORT)
        env["OPS_FILES_URL"] = files_url
        env["OPS_DOCUMENTS_URL"] = documents_url
        # A knowledge base's "used by" comes from agents-service, on this run's port rather than the
        # shared stack's.
        env["OPS_AGENTS_URL"] = f"http://127.0.0.1:{AGENTS_PORT}"
        # `env` adds OPS_* values a use case needs: the tools-service to read plugin sources through, the
        # models-service and key that embed and write questions, the plugins it may read.
        env.update(given)
        kb_dir = ROOT / "services" / "kb-service"
        _prepare(
            ["uv", "run", "alembic", "upgrade", "head"], cwd=kb_dir, env=env, check=True, capture_output=True
        )
        argv = ["uv", "run", "python", "-m", "ops_kb"]
        with _serve("kb", argv, KB_PORT, env, cwd=kb_dir) as base, Kb(base_url=base, timeout=60) as c:
            c.files_url = files_url
            c.documents_url = documents_url
            yield c


@contextmanager
def files(
    files_dir: Path,
    *,
    scanning: str = "hook",
    platform_auth: bool = True,
    agents_url: str | None = None,
    port: int | None = None,
) -> Generator[httpx.Client]:
    """files-service on the use-case database, its own chain applied, objects under `files_dir` on the local backend.
    With `platform_auth` it verifies platform-service tokens (start `platform()` first); `scanning` "hook" leaves files
    pending until a scanner posts a verdict. `port` sets one beside the run's own, for a page whose agents stack starts
    kb() and its files-service on the run's port."""
    port = port or FILES_PORT or free_port()
    env = _env()
    env["OPS_DATABASE_URL"] = pg_url()
    env["OPS_FILES_PORT"] = str(port)
    env["OPS_FILES_DIR"] = str(files_dir)
    env["OPS_FILES_SCANNING"] = scanning
    # files-service exits at start without an agents address: the run's agents-service, or its port when the run
    # starts none, where the events wait in the outbox as nothing answers.
    env["OPS_AGENTS_URL"] = agents_url or f"http://127.0.0.1:{AGENTS_PORT}"
    # A watched folder's check reads its app through tools-service, and files-service exits at start without its
    # address: this run's port, set here so an address the shell exports for the shared stack never reaches it.
    env["OPS_TOOLS_URL"] = f"http://127.0.0.1:{TOOLS_PORT}"
    if platform_auth:
        env["OPS_AUTH_MODE"] = "platform"
        env["OPS_PLATFORM_URL"] = f"http://127.0.0.1:{PLATFORM_PORT}"
        env["OPS_PLATFORM_INTERNAL_PORT"] = str(PLATFORM_INTERNAL_PORT)
    else:
        # _env() drops OPS_PLATFORM_URL but keeps an inherited OPS_AUTH_MODE, so a use case that signs its other
        # services in through platform-service would start this one in platform mode with no URL, and it exits.
        env["OPS_AUTH_MODE"] = "dev"
    files_dir_svc = ROOT / "services" / "files-service"
    _prepare(
        ["uv", "run", "alembic", "upgrade", "head"], cwd=files_dir_svc, env=env, check=True, capture_output=True
    )
    argv = ["uv", "run", "python", "-m", "ops_files"]
    with _serve("files", argv, port, env, cwd=files_dir_svc) as base, httpx.Client(base_url=base, timeout=30) as c:
        yield c


@contextmanager
def documents(
    files_url: str,
    *,
    models_url: str | None = None,
    platform_url: str | None = None,
    agents_url: str | None = None,
    env: dict[str, str] | None = None,
    port: int | None = None,
) -> Generator[httpx.Client]:
    """documents-service on the use-case database, its own chain applied after files', reading bytes from
    `files_url` (dev auth). With `models_url` its extractions call that models-service with its own dev key, and with
    `platform_url` they read the workspace floor there."""
    port = port or DOCUMENTS_PORT or free_port()
    extra = env or {}
    env = _env()
    env["OPS_DATABASE_URL"] = pg_url()
    env["OPS_DOCUMENTS_PORT"] = str(port)
    env["OPS_FILES_URL"] = files_url
    if models_url:
        env["OPS_MODELS_URL"] = models_url
        env["OPS_MODELS_KEY"] = "mk_dev_extract"
    if platform_url:
        env["OPS_PLATFORM_URL"] = platform_url
    # Its service events (extraction.corrected) are delivered there, and a type's delete asks it which workflows read
    # the type: this run's agents-service, never the shared stack's.
    env["OPS_AGENTS_URL"] = agents_url or f"http://127.0.0.1:{AGENTS_PORT}"
    # Dev auth unless `env` names platform sign-in: an inherited OPS_AUTH_MODE comes without its URL (see files()).
    env["OPS_AUTH_MODE"] = "dev"
    # `env` adds OPS_* values a use case needs, e.g. platform sign-in (OPS_AUTH_MODE) beside agents and tools.
    env.update(extra)
    svc = ROOT / "services" / "documents-service"
    _prepare(["uv", "run", "alembic", "upgrade", "head"], cwd=svc, env=env, check=True, capture_output=True)
    argv = ["uv", "run", "python", "-m", "ops_documents"]
    with _serve("documents", argv, port, env, cwd=svc) as base, httpx.Client(base_url=base, timeout=30) as c:
        yield c


def sync_now(kb: httpx.Client, source_id: str, *, timeout: float = 600, **request: Any) -> dict[str, Any]:
    """Sync now, then the run once it has ended. kb-service answers 200 when it ended within its wait and 202 with the
    run still queued otherwise; a try that may pass is queued again after a wait, so the timeout covers the retries."""
    asked = kb.post(f"/v1/sources/{source_id}/sync", **request)
    if asked.status_code not in (200, 202):
        raise RuntimeError(f"sync of {source_id} answered {asked.status_code} {asked.text[:300]}")
    run_id, headers = data(asked)["id"], request.get("headers")

    def ended() -> dict[str, Any] | None:
        run = data(kb.get(f"/v1/sync-runs/{run_id}", headers=headers))
        return run if run and run["status"] not in ("queued", "running") else None

    run = until(ended, timeout)
    if run is None:
        raise RuntimeError(f"sync of {source_id}: run {run_id} has not ended after {timeout:.0f}s")
    return run


def put_in_files(
    files: str | httpx.Client, name: str, body: bytes, *, mime: str = "application/pdf", headers: Any = None, purpose: str = "knowledge_source"
) -> str:
    """The console's upload to files-service (a ticket, the bytes, complete); returns the file id, which a knowledge
    source then adds. `files` is the service URL (sent as the dev user unless `headers` say otherwise) or a
    `client("files", ..)`, whose run then deletes the file: it is tracked as soon as the ticket exists, so a failed
    upload still deletes what was made. Files keeps one copy per team: the same bytes uploaded again come back as the
    file already held."""
    own = isinstance(files, str)
    f = httpx.Client(base_url=files, headers=headers or {}, timeout=60) if own else files
    try:
        meta = {"name": name, "size": len(body), "mime": mime, "purpose": purpose}
        ticket = data(f.post("/v1/files/uploads", json={**meta, "digest": hashlib.sha256(body).hexdigest()}))
        run = getattr(f, "run", None)
        if run is not None:
            run.track(f, f"/v1/files/{ticket['fileId']}")
        put = f.put(own_upload_url(ticket["uploadUrl"]), headers={"Content-Type": mime, **(ticket.get("headers") or {})}, content=body)
        if put.status_code >= 300:
            raise SystemExit(f"FAIL put {name} in Files: {put.status_code} {put.text[:300]}")
        return str(data(f.post(f"/v1/files/uploads/{ticket['fileId']}/complete"))["file"]["id"])
    finally:
        if own:
            f.close()


def seed_fixture_knowledge(kb_url: str, files_url: str, platform_url: str | None = None) -> None:
    """The agents fixtures' knowledge bases and passages, put into kb-service through its API
    (seed_fixture_knowledge.py)."""
    script = str(Path(__file__).with_name("seed_fixture_knowledge.py"))
    argv = ["uv", "run", "python", script, "--kb", kb_url, "--files", files_url]
    argv += ["--platform", platform_url] if platform_url else []
    _prepare(argv, cwd=ROOT, env=_env(), check=True, capture_output=True)


def free_port() -> int:
    """A free port. Under scripts/at-most.py the slot's own thousand ports (from 20000), so runs side by side never
    pick the same one between choosing and binding it; as isolation.ts does."""
    slot = os.environ.get("OPS_SLOT_INDEX", "")
    if slot.isdigit() and int(slot) < 10:
        for _ in range(100):
            port = 20000 + int(slot) * 1000 + random.randrange(1000)
            with socket.socket() as s:
                try:
                    s.bind(("127.0.0.1", port))
                except OSError:
                    continue
                return port
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def fake_openai(folder: Path) -> Generator[str]:
    """The fake OpenAI chat API (services/models-service/scripts/fake_openai) on a free port, reading
    `<folder>/script.json`. Yields its `/v1` base URL, the value OPS_MODELS_FAKE_OPENAI_URL takes."""
    port = free_port()
    env = _env()
    env["FAKE_OPENAI_PORT"] = str(port)
    argv = ["uv", "run", "--project", "..", "python", "-m", "fake_openai", str(folder)]
    cwd = ROOT / "services" / "models-service" / "scripts"
    with _serve("fake-openai", argv, port, env, cwd=cwd) as base:
        yield f"{base}/v1"


@contextmanager
def runner() -> Generator[str]:
    """runner-service: code tools' Python on WASM, calling back to the use case's tools-service. Pass its URL
    to tools() as OPS_RUNNER_URL. Fetches the pinned Python build into .data/runner first. Yields its base URL."""
    env = _env()
    env["OPS_RUNNER_PORT"] = str(RUNNER_PORT)
    env["OPS_TOOLS_URL"] = f"http://127.0.0.1:{TOOLS_PORT}"
    runner_dir = ROOT / "services" / "runner-service"
    subprocess.run(["uv", "run", "python", "-m", "ops_runner.fetch"], cwd=runner_dir, env=env, check=True)
    with _serve("runner", ["uv", "run", "python", "-m", "ops_runner"], RUNNER_PORT, env, cwd=runner_dir) as base:
        yield base


@contextmanager
def tools(settings: dict[str, str] | None = None, *, approval_rules: bool = False) -> Generator[httpx.Client]:
    """The tools service (tool gateway) on the use-case database, deciding with an OPA of its own: the compose OPA's
    key and policy are rewritten by every other tools-service that starts."""
    migrate = ["uv", "run", "python", "scripts/scripted_server.py", "--port", "0", "--db", DB, "--migrate-only"]
    _prepare(migrate, cwd=AGENTS_DIR, env=_env(), check=True, capture_output=True)
    env = _env()
    env["OPS_DATABASE_URL"] = pg_url()
    env["OPS_GATEWAY_PORT"] = str(TOOLS_PORT)
    # A tool module review opens in agents-service's Reviews; a stack that publishes modules runs agents too.
    env.setdefault("OPS_AGENTS_URL", f"http://127.0.0.1:{AGENTS_PORT}")
    # An app's resources join the copies documents-service keeps, and the file tools read through it and
    # files-service: on this run's ports, or on a port nothing answers when the run starts neither.
    env.setdefault("OPS_DOCUMENTS_URL", f"http://127.0.0.1:{DOCUMENTS_PORT or free_port()}")
    env.setdefault("OPS_FILES_URL", f"http://127.0.0.1:{FILES_PORT or free_port()}")
    # and the knowledge sources the team made from a plugin, from this run's kb-service.
    env.setdefault("OPS_KB_URL", f"http://127.0.0.1:{KB_PORT}")
    # send_reply sends through the provider settings pick and fails with none: the dev fake writes each mail
    # to a folder of this run's.
    env.setdefault("OPS_MAIL_PROVIDER", "fake")
    env.setdefault("OPS_MAIL_FROM", "ops@harborpine.example")
    env.setdefault("OPS_MAIL_FAKE_OUT_DIR", tempfile.mkdtemp(prefix="usecase-mail-out-"))
    # `settings` adds OPS_* values a use case needs, e.g. a CA file and dev name overrides for a local fake upstream.
    env.update(settings or {})
    # tools-service's own chain: the registry's tables, which its dev seed fills at start.
    tools_dir = ROOT / "services" / "tools-service"
    _prepare(["uv", "run", "alembic", "upgrade", "head"], cwd=tools_dir, env=env, check=True, capture_output=True)
    argv = ["uv", "run", "python", "-m", "ops_tools"]
    with ExitStack() as stack:
        # Every write is decided by the team's approval rules in platform-service, and without them tools-service
        # refuses it (503 approval_rules_unavailable): `approval_rules` starts the run's own when the caller names
        # none. Off by default: platform-service also feeds the new-host, publish and check-before-send readers, and
        # use cases that make no writes are pinned to their answers without it.
        if approval_rules and "OPS_PLATFORM_URL" not in env:
            if not _PLATFORM_UP:
                stack.enter_context(platform())
            env["OPS_PLATFORM_URL"] = f"http://127.0.0.1:{PLATFORM_PORT}"
        env["OPS_OPA_URL"] = stack.enter_context(opa_server())
        stack.enter_context(same_sign_in("tools-service", env["OPS_AUTH_MODE"]))
        base = stack.enter_context(_serve("tools", argv, TOOLS_PORT, env))
        yield stack.enter_context(httpx.Client(base_url=base, timeout=30))


# Set while this run's platform-service is up, so tools() points at it instead of starting a second one.
_PLATFORM_UP = False


@contextmanager
def platform(
    *, token_ttl_s: int | None = None, env: dict[str, str] | None = None
) -> Generator[tuple[httpx.Client, httpx.Client]]:
    """platform-service on the use-case database, in dev: its own migration chain, the dev seed (team_ops with Priya
    Shah admin, James Richardson builder, Maya Okafor approver; password `northfield-demo`), the public app and the
    internal one. Yields a client for each; the internal one answers only service tokens. `env` adds settings."""
    migrate = ["uv", "run", "python", "scripts/scripted_server.py", "--port", "0", "--db", DB, "--migrate-only"]
    _prepare(migrate, cwd=AGENTS_DIR, env=_env(), check=True, capture_output=True)
    settings = _env()
    settings["OPS_DATABASE_URL"] = pg_url()
    settings["OPS_PLATFORM_PORT"] = str(PLATFORM_PORT)
    settings["OPS_PLATFORM_INTERNAL_PORT"] = str(PLATFORM_INTERNAL_PORT)
    # The seed's own roles, as the install ships them (OPS_SEED_EVERYONE_ADMIN off by default): use cases check
    # what a builder or viewer may not do, so nobody is made Admin everywhere.
    if token_ttl_s is not None:
        settings["OPS_PLATFORM_TOKEN_TTL_SECONDS"] = str(token_ttl_s)
    # Its events (a removed member's accounts) go to the run's own tools-service, never the shared stack's
    # that make exports; the relay keeps an event until that service answers.
    settings["OPS_TOOLS_URL"] = f"http://127.0.0.1:{TOOLS_PORT}"
    # What a team still runs is asked of the run's own agents-service before the team is deleted.
    settings["OPS_AGENTS_URL"] = f"http://127.0.0.1:{AGENTS_PORT}"
    # The jobs list asks the run's own kb-service; a run that starts none has it named as not reached.
    settings["OPS_KB_URL"] = f"http://127.0.0.1:{KB_PORT}"
    settings["OPS_DOCUMENTS_URL"] = f"http://127.0.0.1:{DOCUMENTS_PORT or free_port()}"  # the same, for its jobs
    settings |= env or {}
    platform_dir = ROOT / "services" / "platform-service"
    _prepare(
        ["uv", "run", "alembic", "upgrade", "head"], cwd=platform_dir, env=settings, check=True, capture_output=True
    )
    argv = ["uv", "run", "python", "-m", "ops_platform"]
    internal = f"http://127.0.0.1:{PLATFORM_INTERNAL_PORT}"
    global _PLATFORM_UP
    with (
        _serve("platform", argv, PLATFORM_PORT, settings, health="/v1/health", cwd=platform_dir) as base,
        httpx.Client(base_url=base, timeout=30) as public,
        httpx.Client(base_url=internal, timeout=30) as inner,
    ):
        _PLATFORM_UP = True
        try:
            yield public, inner
        finally:
            _PLATFORM_UP = False


PROXY_PORT = int(os.environ.get("OPS_USECASE_PROXY_PORT", "8890"))
CADDY_IMAGE = "caddy:2.11.9"


@contextmanager
def proxy() -> Generator[str]:
    """The install's one public origin, as compose, k8s and Fly serve it: the real deploy/fly/Caddyfile in Caddy's
    image on the use-case proxy port, each route to this run's own port for that area. Yields the origin; a service's
    public URL is `<origin>/api/<service>`, so a script sets those before starting the services (Caddy waits for an
    upstream that is not up yet). Needs docker.

    The services listen on 127.0.0.1 only. Docker on a Mac carries host.docker.internal there from its own
    network; Docker Engine on Linux gives that name the bridge's address, where nothing listens, so there the container
    joins the machine's network instead and is told to listen on 127.0.0.1 too."""
    from ops_service_kit import harness_containers

    # A container is a local process too; _start's refusal does not see it, because docker starts it.
    if BASE_URL:
        _deployed_guard()
        raise SystemExit(
            "FAIL refused by the deployed-host guard: proxy() would start a local process (a Caddy container) on "
            "this machine; a run against a deployed host starts none"
        )
    if not _port_free(PROXY_PORT):
        raise SystemExit(f"FAIL port {PROXY_PORT} is already in use; stop that process or set OPS_USECASE_PROXY_PORT")
    if not shutil.which("docker"):
        raise SystemExit(f"FAIL the proxy runs {CADDY_IMAGE} in docker, and there is no docker on PATH")
    _pull_caddy()
    with tempfile.TemporaryDirectory(prefix="uc-proxy-") as folder:
        yield from _caddy(harness_containers.run, Path(folder))


def _pull_caddy() -> None:
    """Fetches the proxy's image when this machine does not have it: `docker run` would fetch it inside the limit on the
    container's start, and once. Three tries end within 7 minutes; the shortest limit a use case run has is 10
    (scripts/usecase_batch.py)."""
    from ops_service_kit import harness_containers

    limit = harness_containers.START_TIMEOUT_S
    try:
        held = subprocess.run(["docker", "image", "inspect", CADDY_IMAGE], capture_output=True, timeout=limit, check=False)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"FAIL docker did not answer within {limit} s; restart it") from None
    if held.returncode == 0:
        return
    retry = [str(ROOT / "scripts" / "retry-network.sh"), "-n", "3", "-s", "10", "-t", "120", "-l", "caddy pull", "--"]
    if subprocess.run([*retry, "docker", "pull", CADDY_IMAGE], check=False).returncode != 0:
        raise SystemExit(f"FAIL docker could not pull {CADDY_IMAGE} for the proxy")


def _caddy(run: Callable[[list[str]], subprocess.CompletedProcess[str]], folder: Path) -> Generator[str]:
    caddyfile = ROOT / "deploy" / "fly" / "Caddyfile"
    routes = caddyfile.read_text()
    # Every area gets its use-case port, or port 1 when it has none, so no route falls back to the Caddyfile's default,
    # the usual stack's port. The route of an area this run did not start fails while nothing else listens on that port.
    ports = {
        "PLATFORM": PLATFORM_PORT, "AGENTS": AGENTS_PORT, "TOOLS": TOOLS_PORT, "KB": KB_PORT, "FILES": FILES_PORT,
        "DOCUMENTS": DOCUMENTS_PORT, "MODELS": MODELS_PORT, "CONSOLE": CONSOLE_PORT,
    }  # fmt: skip
    if unknown := set(re.findall(r"\{\$OPS_UPSTREAM_(\w+)", routes)) - set(ports):
        raise SystemExit(f"FAIL {caddyfile} routes {sorted(unknown)}, and proxy() has no port of this run for it")
    if sys.platform == "linux":
        host, network = "127.0.0.1", ["--network", "host", "-e", f"OPS_PUBLIC_PORT={PROXY_PORT}"]
        options = "\n{\n"
        if routes.count(options) != 1:
            raise SystemExit(f"FAIL {caddyfile} has no single block of global options to set default_bind in")
        caddyfile = folder / "Caddyfile"
        caddyfile.write_text(routes.replace(options, f"{options}\tdefault_bind {host}\n"))
    else:
        host = "host.docker.internal"
        network = ["-p", f"127.0.0.1:{PROXY_PORT}:8080", "--add-host", f"{host}:host-gateway"]
    started = run(
        [
            *network,
            *("-v", f"{caddyfile}:/etc/caddy/Caddyfile:ro"),
            *(arg for area, port in ports.items() for arg in ("-e", f"OPS_UPSTREAM_{area}={host}:{port or 1}")),
            *(CADDY_IMAGE, "caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"),
        ]
    )
    if started.returncode != 0:
        raise SystemExit(f"FAIL the proxy did not start: {started.stderr.strip()[:300]}")
    cid = started.stdout.strip()
    try:
        yield f"http://127.0.0.1:{PROXY_PORT}"
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True, check=False)


@contextmanager
def fake_idp() -> Generator[str]:
    """The local OIDC and SAML identity provider (`packages/ops_signin`, `python -m ops_signin.fake_idp`) on the
    use-case IdP port, with its fake DNS on the same port over UDP. Yields its base URL; providers are named in the
    path (`/oidc/<name>`, `/saml/<name>`)."""
    port = str(IDP_PORT)
    argv = ["uv", "run", "python", "-m", "ops_signin.fake_idp", "--port", port, "--dns-port", port]
    argv += ["--base", f"http://127.0.0.1:{port}"]
    with _serve("fake-idp", argv, IDP_PORT, _env(), health="/health", cwd=ROOT) as base:
        yield base


# The OIDC client secret name the sign-in use cases configure, and its value on their platform-service.
SIGNIN_SECRET = "uc-oidc"
# The SAML service provider key pair the sign-in stack's platform-service holds; a script gives the certificate
# to the fake identity provider so it can check signed requests and encrypt assertions.
SAML_SP_KEY, SAML_SP_CERT = self_signed("uc-sp")


@contextmanager
def signin_stack() -> Generator[tuple[httpx.Client, httpx.Client, Path]]:
    """platform-service ready for sign-in providers: its public and console URLs, one OIDC client secret named
    `uc-oidc` saved as the workspace's, reset mail written to a folder; and the fake identity provider beside it. Yields the platform client,
    a client for the identity provider and the mail folder."""
    mail = Path(tempfile.mkdtemp(prefix="uc-mail-"))
    env = {
        "OPS_PLATFORM_PUBLIC_URL": f"http://127.0.0.1:{PLATFORM_PORT}",
        "OPS_CONSOLE_URL": f"http://localhost:{CONSOLE_PORT}",
        # Assistants connect to a team's MCP address under this origin.
        "OPS_TOOLS_PUBLIC_URL": f"http://127.0.0.1:{TOOLS_PORT}",
        # Domains are proven against the fake identity provider's DNS.
        "OPS_SIGNIN_DNS_SERVERS": json.dumps([f"127.0.0.1:{IDP_PORT}"]),
        "OPS_SAML_SP_KEY": SAML_SP_KEY,
        "OPS_SAML_SP_CERTIFICATE": SAML_SP_CERT,
        # The fake identity provider listens on loopback over http, which the provider-fetch guard refuses.
        "OPS_SIGNIN_FETCH_LOCAL": "true",
        "OPS_MAIL_PROVIDER": "fake",
        "OPS_MAIL_FROM": "ops@harborpine.example",
        "OPS_MAIL_FAKE_OUT_DIR": str(mail),
    }
    with fake_idp() as idp_base, platform(env=env) as (api, _), httpx.Client(base_url=idp_base, timeout=30) as idp:
        # The workspace's own client secret, saved by the seed's Security admin.
        sam = bearer(signed_in(api, "s.adeyemi@harborpine.example"), "team_security")
        r = api.put(f"/v1/settings/sign-in/secrets/{SIGNIN_SECRET}", json={"value": "uc-oidc-secret"}, headers=sam)
        check(f"the Security admin saves the {SIGNIN_SECRET} sign-in secret (200)", r.status_code == 200, r.text[:200])
        yield api, idp, mail


def set_provider(
    api: httpx.Client, idp: httpx.Client, provider_id: str, body: dict[str, Any], headers: dict[str, str]
) -> httpx.Response:
    """Saves a sign-in provider and proves each of its new domains as a bank would: publishes the claim's TXT
    record at the fake DNS and asks platform-service to verify it, checking each step. Returns the save's response."""
    r = api.put(f"/v1/settings/sign-in/providers/{provider_id}", json=body, headers=headers)
    for c in data(r).get("verification", []) if r.status_code == 200 else []:
        if c["verifiedAt"] is None:
            idp.put(f"/dns/txt/{c['domain']}", json={"values": [c["record"]["value"]]}).raise_for_status()
            v = api.post(f"/v1/settings/sign-in/domains/{c['domain']}/verify", headers=headers)
            check(f"{c['domain']} is verified by its TXT record (200)", v.status_code == 200, v.text[:200])
    return r


def signed_in(api: httpx.Client, email: str, password: str = "northfield-demo") -> dict[str, Any]:
    """Signs a seeded person in and returns the session (token, refresh token, principal); checks the status."""
    r = api.post("/v1/auth/sign-in", json={"email": email, "password": password})
    check(f"{email} signs in (200)", r.status_code == 200, r.text[:200])
    return data(r) if r.status_code == 200 else {}


def bearer(session: dict[str, Any], team: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {session.get('token', '')}"}
    return headers | ({"X-Team-Id": team} if team else {})


REDIRECT = "https://claude.example/callback"


def assistant_sign_in(
    api: httpx.Client,
    email: str,
    resource: str,
    *,
    client_name: str = "use case assistant",
    person: dict[str, Any] | None = None,
) -> dict[str, str]:
    """The company sign-in an outside assistant does for `resource` (a team's MCP address): registers a client, sends
    the person through consent with a PKCE challenge, and exchanges the code. Returns client_id, access_token,
    refresh_token and the person's console token ("none" for a token the step failed to get, with a FAIL line).
    `person` is the console session of someone who has no password (an SSO sign-in); left out, `email` signs in with the
    seeded password."""
    import base64
    import secrets
    from urllib.parse import parse_qs

    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    reg = api.post(
        "/oauth/register",
        json={
            "client_name": client_name,
            "redirect_uris": [REDIRECT],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
    )
    check("2 the client registers (201)", reg.status_code == 201, reg.text[:200])
    client_id = reg.json().get("client_id", "")
    person = person or signed_in(api, email)
    params = {
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": resource,
        "state": "s1",
    }
    allowed = api.post("/v1/oauth/consent", json={**params, "decision": "allow"}, headers=bearer(person))
    check(f"2 {email} allows the assistant (200)", allowed.status_code == 200, allowed.text[:200])
    code = parse_qs(urlsplit(data(allowed)["redirectTo"]).query)["code"][0] if allowed.status_code == 200 else ""
    got = api.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "code_verifier": verifier,
            "resource": resource,
        },
    )
    check("2 the code is exchanged for a token (200)", got.status_code == 200, got.text[:200])
    return {
        "client_id": client_id,
        "access_token": got.json().get("access_token") or "none",
        "refresh_token": got.json().get("refresh_token") or "none",
        "person_token": str(person.get("token") or ""),
    }


def _local_email(role: str) -> str | None:
    """The role's seeded dev person: the one dev-roles.json names, else the first person who holds only that role
    (role_accounts.dev_account), so a role the seed adds, such as chat_user, needs no entry here."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from api_as import roles  # scripts/ is on the path only from here

    named = roles().get(role)
    if named:
        return named
    who = role_accounts().dev_account(role, 1)
    return who.email if who else None


def as_role(api: httpx.Client, role: str, team: str | None = None, *, roles_team: int = 1) -> dict[str, str]:
    """A standard dev user's headers: the role's seeded person (services/platform-service/seed/dev-roles.json:
    admin, builder, approver, viewer, security, platform) signed in through the password sign-in, acting in the team the
    sign-in names unless `team` is given. The same map and rule `make api AS=<role>` uses (scripts/api_as.py).
    `roles_team=2` signs in the role's person of the second roles team's local stand-in (people.json). On staging only
    roles team 1 signs in: the deployed-host guard refuses teams 2 and 3 and the security role before any request."""
    if OPS_ENV == "staging":
        return _staging_role(api, role, team, roles_team)
    if roles_team != 1:
        who = role_accounts().dev_account(role, roles_team)
        if who is None:
            raise SystemExit(f"FAIL the dev seed has no {role} in the second roles team's stand-in (people.json)")
        return bearer(signed_in(api, who.email), team or who.team)
    sys.path.insert(0, str(ROOT / "scripts"))
    from api_as import team_of  # scripts/ is on the path only from here

    email = _local_email(role)
    if email is None:
        raise SystemExit(f"FAIL no dev person for the {role} role (services/platform-service/seed)")
    session = signed_in(api, email)
    return bearer(session, team or team_of(session.get("principal", {})))


def _staging_team_one(roles_team: int, role: str = "") -> None:
    """The run-time half of check_usecases OTHER_TEAM: on a deployed host a use case signs in and acts only in roles
    team 1. Teams 2 and 3 and the security role belong to people outside the run; this refuses before any request."""
    if role == "security":
        raise SystemExit("FAIL deployed-host guard: the security role signs in to the Security team; run it locally")
    if roles_team != 1:
        raise SystemExit(f"FAIL deployed-host guard: roles team {roles_team} is outside roles team 1; run it locally")


# By (roles team, role): each roles team has its own account per role.
_STAGING_SESSIONS: dict[tuple[int, str], dict[str, Any]] = {}


def sign_in_again(role: str, roles_team: int = 1) -> None:
    """Forgets the role's staging sign-in, so the next client of that role signs in anew. A policy change moves the team's
    permission version, which makes the token a run signed in with before it stale (401 permissions_changed)."""
    _STAGING_SESSIONS.pop((roles_team, role), None)


def _staging_role(api: httpx.Client, role: str, team: str | None, roles_team: int = 1) -> dict[str, str]:
    """The role's staging account (STG_ROLE_<ROLE>_* in staging-roles.env, by deploy/fly/role_accounts.py) signed in
    once per run; its session token is the only credential sent. A role with no account is a FAIL, never a fallback
    to dev headers. The address and password are never printed."""
    _deployed_guard()
    _staging_team_one(roles_team, role)
    key = (roles_team, role)
    named = role if roles_team == 1 else f"{role} (roles team {roles_team})"
    if key not in _STAGING_SESSIONS:
        accounts = role_accounts()
        who = accounts.deployed_account(accounts.read_env(accounts.roles_file()), role, roles_team)
        if who is None:
            raise SystemExit(f"FAIL no staging account for {named} in {accounts.roles_file()}; fix: {accounts.SEED_FIX}")
        r = api.post("/v1/auth/sign-in", json={"email": who.email, "password": who.password})
        check(f"the {named} staging account signs in (200)", r.status_code == 200, r.status_code)
        if r.status_code != 200:
            raise SystemExit(f"FAIL the {named} staging account cannot sign in; fix: {accounts.SEED_FIX}")
        _STAGING_SESSIONS[key] = {**data(r), "team": who.team}
    session = _STAGING_SESSIONS[key]
    return bearer(session, team or session["team"])


# The password every person a use case invites sets when accepting.
INVITED_PASSWORD = "an invited person's password"


def invited(api: httpx.Client, admin: dict[str, str], email: str, role: str, *, name: str = "") -> dict[str, Any]:
    """A person made the way a bank makes one: `admin` (headers acting in the team) invites `email` with
    `role`, the person accepts the link with a name and a password, and the session that accept opens is returned.
    Each step is checked."""
    r = api.post("/v1/settings/members/invite", json={"emails": [email], "role": role}, headers=admin)
    invites = data(r).get("invites", []) if r.status_code == 200 else []
    check(f"{email} is invited as {role}", bool(invites and invites[0].get("token")), r.text[:200])
    token = invites[0]["token"] if invites else "inv_missing0"
    r = api.post(
        f"/v1/invites/{token}/accept",
        json={"name": name or email.split("@", maxsplit=1)[0].replace(".", " ").title(), "password": INVITED_PASSWORD},
    )
    check(f"{email} accepts the invitation with a password", r.status_code == 200, r.text[:200])
    return data(r) if r.status_code == 200 else {}


@contextmanager
def people_stack(*, agents_env: dict[str, str] | None = None) -> Generator[tuple[httpx.Client, httpx.Client]]:
    """platform-service with the dev seed's own roles, and agents-service verifying its tokens, as the console runs
    them. Yields the platform client and the agents client; every agents call carries a person's token."""
    auth = {
        "OPS_AUTH_MODE": "platform",
        "OPS_PLATFORM_URL": f"http://127.0.0.1:{PLATFORM_PORT}",
        "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
    }
    with platform() as (api, _), agents(env=auth | (agents_env or {})) as agents_client:
        yield api, agents_client


def security_admin_on_ops(api: httpx.Client) -> dict[str, str]:
    """Sam Adeyemi, the dev seed's Security admin, made an admin of team_ops too (Priya invites him, he accepts as
    himself), so a sign-in provider he sets may send new people there. Returns his headers acting in team_security."""
    sam_email, priya_email = "s.adeyemi@harborpine.example", "p.shah@harborpine.example"
    priya = signed_in(api, priya_email)
    sam = signed_in(api, sam_email)
    r = api.post(
        "/v1/settings/members/invite", json={"emails": [sam_email], "role": "admin"}, headers=bearer(priya, "team_ops")
    )
    invites = data(r)["invites"] if r.status_code == 200 else []
    check("Priya invites Sam to team_ops as admin", bool(invites and invites[0].get("token")), r.text[:200])
    token = invites[0]["token"] if invites else "inv_missing0"
    r = api.post(f"/v1/invites/{token}/accept", json={"name": "Sam Adeyemi"}, headers=bearer(sam))
    check("Sam accepts the invitation as himself", r.status_code == 200, r.text[:200])
    sam = signed_in(api, sam_email)
    return bearer(sam, "team_security")


def sso_round_trip(
    api: httpx.Client,
    idp: httpx.Client,
    email: str,
    *,
    user: str | None = None,
    stale: bool = False,
    groups: tuple[str, ...] = (),
    idp_params: dict[str, str] | None = None,
) -> dict[str, Any]:
    """A browser's SSO sign-in, without the browser: start for `email`, log `user` (default `email`) in at the identity
    provider, hand its answer to platform-service, and complete with the flow key when it sent back a code. Returns
    `location` (the console URL platform-service redirected to), `query`, `flowKey` and `completed` (the response)."""
    start = api.post("/v1/auth/sso/start", json={"email": email})
    if start.status_code != 200:
        return {"start": start, "location": "", "query": {}, "flowKey": "", "completed": None}
    started = data(start)
    url = httpx.URL(started["redirectUrl"])
    params = dict(url.params) | {"user": user or email} | ({"stale": "1"} if stale else {})
    if groups:
        # The groups the fake identity provider says the person is in.
        params["groups"] = ",".join(groups)
    # Anything else the fake identity provider takes, e.g. {"overage": "1"} for Entra's groups.link claim.
    params |= idp_params or {}
    at_idp = idp.get(url.path, params=params)
    if at_idp.status_code == 302:
        back = httpx.URL(at_idp.headers["location"])
        answered = api.get(back.path, params=dict(back.params))
    else:
        answered = post_saml_form(api, at_idp.text)
    location = answered.headers.get("location", "")
    query = dict(httpx.URL(location).params) if location else {}
    completed = None
    if "code" in query:
        completed = api.post("/v1/auth/sso/complete", json={"code": query["code"], "flowKey": started["flowKey"]})
    return {"start": start, "location": location, "query": query, "flowKey": started["flowKey"], "completed": completed}


def post_saml_form(api: httpx.Client, page: str) -> httpx.Response:
    """Posts an identity provider's auto-submit SAML form to platform-service at the consumer URL the form names, as a
    browser would: each provider saved since providers had their own addresses has its own."""
    form = {k: html.unescape(v) for k, v in re.findall(r'name="(\w+)" value="([^"]*)"', page)}
    action = re.search(r'action="([^"]*)"', page)
    path = httpx.URL(html.unescape(action.group(1))).path if action else "/v1/auth/saml/acs"
    return api.post(
        path, content=str(httpx.QueryParams(form)), headers={"Content-Type": "application/x-www-form-urlencoded"}
    )


def first(found: Any, missing: str) -> Any:
    """The first of `found`. With none, a plain error naming what was missing: a bare next() inside a stack's context
    manager ends as "generator raised StopIteration", which names nothing."""
    for one in found:
        return one
    raise RuntimeError(f"setup: {missing}")


def approve_tool_review(gw: httpx.Client, module_id: str, headers: dict[str, str]) -> dict[str, Any]:
    """Approves the module's open review in agents-service's Reviews as `headers` (a Security approver), as Human Tasks
    would; Reviews applies it in tools-service. The module is read as `gw` (its own team): the approver acts in
    Security, which does not read another team's modules. Returns the module's detail afterwards."""
    module = data(gw.get(f"/v1/tool-modules/{module_id}"))
    states = [v["status"] for v in module["versions"]]
    waiting = first((v for v in module["versions"] if v["status"] == "in_review"), f"tool module {module_id} has no version in review, only {states}")
    with httpx.Client(base_url=f"http://127.0.0.1:{AGENTS_PORT}", timeout=30) as reviews:
        decided = reviews.post(
            f"/v1/publish-requests/{waiting['reviewId']}/decision", json={"decision": "approved"}, headers=headers
        )
    check(f"the review of {module_id} is approved (200)", decided.status_code == 200, decided.text[:300])
    return data(gw.get(f"/v1/tool-modules/{module_id}"))


def data(res: httpx.Response) -> Any:
    body = res.json()
    return body.get("data") if isinstance(body, dict) else None


def require_risk_stack(api: httpx.Client) -> None:
    """The AI Risk api scripts need a stack started with OPS_FLAGS=risk_area and OPS_RISK_SOURCE=stored. With the area
    off every risk route answers 404 and with sample data every save answers 409, which would read as a failure of the
    first step; this names the missing setting and ends the run instead."""
    route = api.get("/v1/risk/portfolio")
    if route.status_code == 404:
        reason = "risk_area flag off: start the stack with OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored"
    else:
        source = data(route).get("source") if route.status_code == 200 and isinstance(data(route), dict) else None
        reason = (
            f"risk source is {source}, not stored: start the stack with OPS_RISK_SOURCE=stored"
            if source not in (None, "stored")
            else ""
        )
    if reason:
        check("0 the stack has AI Risk on with saved data", False, f"{reason} (GET /v1/risk/portfolio {route.status_code})")
        finish()


# The brief editor's headings, in the order the prompt reads them, as the spec's section kinds and headings.
_BRIEF_HEADINGS = (
    ("purpose", "purpose", "Purpose"),
    ("goal", "goal", "Goal"),
    ("howToAnswer", "how_to_answer", "How to answer"),
    ("handOff", "hand_off", "Hand off"),
    ("examples", "examples", "Examples"),
    ("never", "never", "Never"),
    ("success", "success", "Success checks"),
)


def _with_prompt(spec: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """`spec` with `fields` written in, where the prompt keys take the agent page's draft shape: a `brief` of the
    editor's headings becomes the spec's sections and replaces plain instructions, and `instructions` replaces a
    brief (apps/console/src/lib/agent-spec-fields.ts does the same for the page)."""
    out = {**spec, **{k: v for k, v in fields.items() if k not in ("brief", "instructions")}}
    if "instructions" in fields:
        out["instructions"] = fields["instructions"]
        out.pop("brief", None)
        if out.get("promptMode") == "brief":
            out.pop("promptMode")
    if (brief := fields.get("brief")) is not None:
        sections: list[dict[str, str]] = []
        for field, kind, heading in _BRIEF_HEADINGS:
            value = brief.get(field)
            text = "\n".join(str(v) for v in value) if isinstance(value, list) else str(value or "")
            if text.strip():
                sections.append({"kind": kind, "heading": heading, "text": text})
        for added in brief.get("sections") or []:
            kind = str(added.get("kind") or "custom")
            sections.append({"kind": kind, "heading": str(added.get("name") or kind), "text": str(added.get("text") or "")})
        out["brief"] = {"sections": sections}
        out.pop("instructions", None)
        out["promptMode"] = fields.get("promptMode", "brief")
    return out
def new_agent(name: str, role: str, **more: Any) -> dict[str, Any]:
    """The `POST /v1/agents` body for the smallest spec with `name` and `role`; `more` adds spec keys such as model."""
    return {"spec": {"apiVersion": "ops.ai/v2", "name": name, "role": role, **more}}


def save_agent(
    client: httpx.Client, agent_id: Any, fields: dict[str, Any], *, headers: Any = None, read_headers: Any = None
) -> httpx.Response:
    """Save spec keys on an agent as `headers`, the way every agent tab does: the spec is read as `read_headers`
    (default `headers`), each key of `fields` replaces its part (a `brief` in the editor's shape, see `_with_prompt`),
    and the document goes back by PUT naming the copy it read (baseVersion, baseDigest). A caller who may not read the
    agent still reaches the refusal under test. A `note` goes with the save. A refused PUT is returned as it came; a
    saved one is followed by a read of the agent, returned in its place, as the console's save does."""
    path = f"/v1/agents/{agent_id}/spec"
    seen: dict[str, Any] = data(client.get(path, headers=read_headers if read_headers is not None else headers)) or {}
    rest = {k: v for k, v in fields.items() if k != "note"}
    body: dict[str, Any] = {
        "spec": _with_prompt(seen.get("spec") or {}, rest), "baseVersion": seen.get("version"), "baseDigest": seen.get("digest"),
    }  # fmt: skip
    if "note" in fields:
        body["note"] = fields["note"]
    saved = client.put(path, json=body, headers=headers)
    if saved.status_code != 200:
        return saved
    return client.get(f"/v1/agents/{agent_id}", headers=headers)


def every_page(client: httpx.Client, path: str, *, headers: Any = None, **params: Any) -> list[dict[str, Any]]:
    """Every row of a list on the shared list contract, page by page until `pagination.hasNext` is false; a page
    holds at most the install's maximum, so one read is not the whole list."""
    rows: list[dict[str, Any]] = []
    page = 1
    while True:
        body: dict[str, Any] = data(client.get(path, params={**params, "page": page}, headers=headers)) or {}
        rows += body.get("data") or []
        paging: dict[str, Any] = body.get("pagination") or {}
        if not paging.get("hasNext"):
            return rows
        page += 1


# The four thread calls (POST /v1/threads, POST .../runs/stream, GET .../state, GET /v1/threads).
SEED = AGENTS_DIR / "tests" / "fixtures" / "seed"
EMAILS: list[dict[str, Any]] = json.loads((SEED / "dispute_emails.json").read_text())


def new_thread(api: httpx.Client, graph: str) -> str:
    res = api.post("/v1/threads", json={"graph": graph, "metadata": {"usecase": True}}, headers=TEAM)
    check(f"{graph} thread created (201)", res.status_code == 201, res.text[:200])
    return str(data(res)["threadId"])


def run(api: httpx.Client, tid: str, body: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    res = api.post(f"/v1/threads/{tid}/runs/stream", json=body, headers=TEAM)
    return res.status_code, sse(res.text) if res.status_code == 200 else []


def state(api: httpx.Client, tid: str) -> dict[str, Any]:
    return data(api.get(f"/v1/threads/{tid}/state", headers=TEAM))


def nodes(events: list[dict[str, Any]]) -> list[str]:
    return [e["node"] for e in events if e.get("event") == "node_start"]


# ── The banker demo's stack, as withUiStack's `demo` option builds it, under dev auth ──

DEMO_JAMES, DEMO_NADIA, DEMO_MAYA = (
    "j.richardson@harborpine.example",
    "n.petrov@harborpine.example",
    "m.okafor@harborpine.example",
)


@contextmanager
def core_bank() -> Generator[dict[str, Any]]:
    """The core-banking fake (services/tools-service/scripts/fake_bank: customers, accounts, holds, notes) on https
    as api.bank.test, through fake_bank_serve.py: what tools-service needs to reach it, and the range to list."""
    env = _env()
    env["OPS_FAKE_BANK_APP"] = "core"
    env["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).parent), env.get("PYTHONPATH", "")])
    argv = ["uv", "run", "--quiet", "python", str(Path(__file__).with_name("fake_bank_serve.py"))]
    proc = _start(argv, cwd=AGENTS_DIR, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        if not line:
            raise SystemExit("FAIL the core bank did not start")
        yield json.loads(line)
    finally:
        if proc.stdin:
            proc.stdin.close()
        _stop(proc)


def discovered_operations(gw: httpx.Client, discovery_id: str) -> list[dict[str, Any]]:
    """Every operation of a stored discovery, a page at a time (GET /v1/tool-modules/discoveries/{id}/operations)."""
    ops: list[dict[str, Any]] = []
    page = 1
    while True:
        listed = data(
            gw.get(f"/v1/tool-modules/discoveries/{discovery_id}/operations", params={"page": page, "pageSize": 50})
        )
        ops += listed["data"]
        if not listed["pagination"]["hasNext"]:
            return ops
        page += 1


def discovered(gw: httpx.Client, source: dict[str, Any]) -> dict[str, Any]:
    """POST /v1/tool-modules/discover, with the stored discovery's operations read back as `operations`."""
    found: dict[str, Any] = data(gw.post("/v1/tool-modules/discover", json=source))
    return {**found, "operations": discovered_operations(gw, found["id"])}


def picks(found: dict[str, Any]) -> list[dict[str, str]]:
    """Every discovered operation picked by name, a read for GET and a write otherwise, as an import body takes them."""
    return [
        {"name": o["name"], "access": "read" if (o.get("method") or "GET").upper() == "GET" else "write"}
        for o in found["operations"]
    ]


def publish_bank_module(gw: httpx.Client, host: str) -> str:
    """The core bank's document imported as a published module, decided under dev auth: every operation, reads from
    GET, place_hold approved by one person of team_ops. Its own policy asks that person for a step-up, which
    reimport_bank_module.py leaves off, so a use case on this module approves a tool that asks."""
    security = {"X-Dev-User": "Nadia Petrov", "X-Team-Id": "team_security"}
    source = {"kind": "openapi", "specUrl": f"https://{host}/openapi.json"}
    found = discovered(gw, source)
    ops = picks(found)
    made = data(
        gw.post(
            "/v1/tool-modules",
            json={
                "name": "northfield-core-banking",
                "displayName": "Harbor & Pine Core Banking",
                "system": found["system"],
                "type": "openapi",
                "endpoint": found["endpoint"],
                "operations": ops,
                "source": source,
            },
        )
    )
    hold = first((o for o in made["operations"] if o["name"] == "place_hold"), f"the bank module holds no place_hold, only {[o['name'] for o in made['operations']]}")
    policy = {"approvers": 1, "stepUp": True, "approvalMode": "reviewer"}
    data(gw.patch(f"/v1/tool-modules/{made['id']}/operations/{hold['id']}", json=policy))
    # The levy demo's webhook runs at once, as reimport_bank_module.py sets it.
    if hook := next((o for o in made["operations"] if o["name"] == "notify_webhook"), None):
        data(gw.patch(f"/v1/tool-modules/{made['id']}/operations/{hook['id']}", json={"requiresApproval": False}))
    data(gw.post(f"/v1/tool-modules/{made['id']}/reviews", json={"note": "demo stack"}))
    approve_tool_review(gw, made["id"], security)
    return str(made["id"])


def seed_demo_knowledge(kb_url: str, files_url: str, *, agents_url: str | None = None, fees: str = "v1") -> str:
    """services/kb-service/scripts/seed_demo_knowledge.py under dev auth: the two bases (reused on a second run), the
    K12 scores it prints, and with `agents_url` the demo agents wired to their bases and reads."""
    if BASE_URL:
        # The seed writes through the API, and a deployed host was seeded by its own deploy.
        _deployed_guard()
        raise SystemExit("FAIL refused by the deployed-host guard: a deployed host is not seeded from a use case")
    argv = ["uv", "run", "python", "scripts/seed_demo_knowledge.py", "--kb", kb_url, "--files", files_url, "--dev"]
    argv += ["--fees", fees]
    # The run's own tools-service: with --agents the seed sets the bank module up there before saving the agents.
    argv += ["--agents", agents_url, "--tools", f"http://127.0.0.1:{TOOLS_PORT}"] if agents_url else []
    done = subprocess.run(
        argv, cwd=ROOT / "services" / "kb-service", env=_env(), capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise SystemExit(f"FAIL seed_demo_knowledge: {done.stdout[-800:]} {done.stderr[-800:]}")
    return done.stdout


class Demo:
    def __init__(
        self,
        api: httpx.Client,
        gw: httpx.Client,
        kb_url: str,
        files_url: str,
        agents_url: str,
        *,
        stop_provider: Callable[[], None],
        restart_agents: Callable[[], None],
    ) -> None:
        self.api, self.gw, self.kb_url, self.files_url, self.agents_url = api, gw, kb_url, files_url, agents_url
        # Stops the fake OpenAI behind models-service, so every model call fails as in a provider outage.
        self.stop_provider = stop_provider
        # Stops the agents service as a deploy does, whatever it is doing, and starts a new process on the same address
        # and database; `api` goes on answering.
        self.restart_agents = restart_agents


@contextmanager
def demo() -> Generator[Demo]:
    """The banker demo on the run's own stack, as withUiStack's `demo` option builds it (dev auth here): turns run
    through models-service on the fake OpenAI with the committed demo rules, agents call the core bank through
    tools-service, and kb-service holds the demo knowledge with ag_advisor and ag_policy wired to it."""
    migrate = ["uv", "run", "python", "scripts/scripted_server.py", "--port", "0", "--db", DB, "--migrate-only"]
    _prepare(migrate, cwd=AGENTS_DIR, env=_env(), check=True, capture_output=True)
    with ExitStack() as stack:
        provider = ExitStack()
        stack.callback(provider.close)
        fake = provider.enter_context(fake_openai(DEMO_RULES))
        models_url = stack.enter_context(models({"OPS_MODELS_FAKE_OPENAI_URL": fake}))
        bank = stack.enter_context(core_bank())
        agents_url = f"http://127.0.0.1:{AGENTS_PORT}"
        gw = stack.enter_context(tools({**bank["settings"], "OPS_AGENTS_URL": agents_url}, approval_rules=True))
        files = stack.enter_context(tempfile.TemporaryDirectory(prefix="usecase-kb-"))
        kb_client = stack.enter_context(kb(Path(files)))
        kb_url = str(kb_client.base_url).rstrip("/")
        seed_fixture_knowledge(kb_url, kb_client.files_url)
        process = ExitStack()
        stack.callback(lambda: process.close())

        def start_agents() -> httpx.Client:
            return process.enter_context(
                agents(
                    gateway_url=f"http://127.0.0.1:{TOOLS_PORT}",
                    models_url=models_url,
                    models_key="mk_dev_agents",
                    kb_url=kb_url,
                    env={"OPS_AGENTS_SEED_FILE": "seed/chat_agents.json"},
                )
            )

        def restart_agents() -> None:
            nonlocal process
            process.close()
            process = ExitStack()
            start_agents()

        start_agents()
        # Its own client, so it outlives the process it was first answered by.
        api = stack.enter_context(httpx.Client(base_url=agents_url, timeout=60))
        gw.post("/v1/egress/hosts", json={"value": bank["host"], "note": "demo stack"})
        gw.post("/v1/egress/ranges", json={"value": bank["range"], "note": "demo stack"})
        gw.post("/v1/secrets", json={"name": "BANK_API_KEY", "value": "dev-bank-key"})
        publish_bank_module(gw, bank["host"])
        seed_demo_knowledge(kb_url, kb_client.files_url, agents_url=agents_url)
        yield Demo(
            api,
            gw,
            kb_url,
            kb_client.files_url,
            agents_url,
            stop_provider=provider.close,
            restart_agents=restart_agents,
        )


def chat(
    api: httpx.Client, agent_id: str, question: str, *, thread: str | None = None
) -> tuple[str, list[dict[str, Any]]]:
    """One turn with `agent_id` (a new conversation unless `thread` is given): the thread id and the stream's events."""
    team = {"X-Team-Id": "team_ops", "X-Dev-User": DEMO_MAYA}
    tid = thread or data(api.post("/chat/threads", json={"agentId": agent_id, "kbIds": []}, headers=team))["id"]
    res = api.post(
        f"/chat/threads/{tid}/messages",
        json={"content": question},
        headers={**team, "Accept": "text/event-stream"},
        timeout=120,
    )
    if res.status_code != 200:
        raise SystemExit(f"FAIL chat {agent_id}: {res.status_code} {res.text[:300]}")
    return tid, sse(res.text)


def turn_text(events: list[dict[str, Any]]) -> str:
    return "".join(str(e.get("delta", "")) for e in events if e.get("type") == "text")


def turn_parts(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e["part"] for e in events if e.get("type") == "part"]


def turn_citations(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for e in events if e.get("type") == "citations" for c in e.get("citations") or []]


# ---- the runner owns the target ------------------------------------------------------------------------------------
# A migrated use case starts nothing and writes no URL or header: `client(service, role, run)` is the one way to reach
# the target the runner chose (OPS_ENV), and `scratch()` is the one way to make data on it. `make usecase-test
# ENV=local` runs against the stack `make up` started; ENV=staging against the staging app, as the role accounts.

_LOCAL_TEAM = "team_ops"
_USED_MODEL_CALLS = {"count": 0}


def target_team(roles_team: int = 1) -> str:
    """A team a use case acts in: roles team 1 (STG_ROLES_TEAM on staging, the sample team locally), 2
    (STG_ROLES_TEAM_2, its dev-seed stand-in locally) or 3 (the Security team, STG_ROLES_TEAM_3, typed by a person,
    with an Admin and a Builder account only; no local stand-in has them). A use case writes nowhere else, and on
    staging client() refuses any team but 1 before this is read."""
    accounts = role_accounts()
    keys = accounts.TEAMS[roles_team]
    if OPS_ENV == "local":
        return _LOCAL_TEAM if roles_team == 1 else keys.local
    team = accounts.read_env(accounts.roles_file()).get(keys.key, "")
    if not team:
        raise SystemExit(f"FAIL {keys.key} is not set in {accounts.roles_file()}; fix: {accounts.SEED_FIX}")
    return team


def _role_headers(role: str, roles_team: int = 1) -> dict[str, str]:
    # The stack `make up` started signs people in through platform-service; locally that is the dev people's password
    # sign-in, on staging the role accounts' (as_role picks by OPS_ENV).
    with httpx.Client(base_url=service_url("platform"), timeout=30) as platform_api:
        return as_role(platform_api, role, None, roles_team=roles_team)


# The mail side services a use case reaches, each with its port variable and base port (make/env.mk).
SIDE_PORTS = {
    "greenmail-smtp": ("OPS_GREENMAIL_SMTP_PORT", 3025),
    "greenmail-imap": ("OPS_GREENMAIL_IMAP_PORT", 3143),
    "mailpit-smtp": ("OPS_MAILPIT_SMTP_PORT", 1025),
    "mailpit-http": ("OPS_MAILPIT_HTTP_PORT", 8025),
}


def side_port(name: str) -> int:
    """The port of a mail side service by make/env.mk's `mail_port` rule: its variable when set; the base port on
    OPS_INFRA=shared, where an offset stack reuses the default stack's containers; else the base plus a tenth of
    OPS_PORT_OFFSET. A script asks here instead of repeating a port."""
    if name not in SIDE_PORTS:
        raise SystemExit(f"FAIL side service '{name}' is not one of {', '.join(SIDE_PORTS)}")
    var, base = SIDE_PORTS[name]
    if os.environ.get(var):
        return int(os.environ[var])
    if os.environ.get("OPS_INFRA") == "shared":
        return base
    return base + int(os.environ.get("OPS_PORT_OFFSET") or 0) // 10


def converter_url() -> str:
    """Where the converter worker answers: OPS_DOCUMENTS_CONVERTER_URL when a run names one, else this machine on
    OPS_CONVERTER_PORT (make/env.mk: 8780 plus OPS_PORT_OFFSET), where `make converter-up` serves it."""
    given = os.environ.get("OPS_DOCUMENTS_CONVERTER_URL")
    port = os.environ.get("OPS_CONVERTER_PORT") or 8780 + int(os.environ.get("OPS_PORT_OFFSET") or 0)
    return given or f"http://127.0.0.1:{port}"


def service_url(service: str) -> str:
    """Where `service` answers on the target: the local stack's port, or the staging origin's /api/<service>."""
    if OPS_ENV == "staging":
        _deployed_guard()
        if service not in ROUTED:
            raise SystemExit(f"FAIL {service} is not routed on the deployed origin (deploy/fly/Caddyfile)")
        return f"{BASE_URL}/api/{service}"
    sys.path.insert(0, str(ROOT / "scripts"))
    from api_as import addresses

    return addresses("local")[service]


def role_accounts() -> Any:
    """deploy/fly/role_accounts.py: the staging role names, their accounts and the roles team, read in one place."""
    if "role_accounts" not in sys.modules:
        import importlib.util

        spec = importlib.util.spec_from_file_location("role_accounts", ROOT / "deploy" / "fly" / "role_accounts.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # its dataclass looks its own module up by name
        spec.loader.exec_module(module)
    return sys.modules["role_accounts"]


# What a run's names start with on a deployed host. The sweep deletes by this prefix, so it refuses anything else.
# A script on its own stack names its run with it too: it starts with letters, so no run name is digits only, which the
# product would mask as an account number in a subject or a field (ops_pii, `_ACCOUNT`).
RUN_PREFIX = re.compile(r"^uc\d{4}[0-9a-f]{4}$")


def run_prefix() -> str:
    return f"uc{os.getpid() % 10000:04d}{os.urandom(2).hex()}"


_GONE = (200, 202, 204, 404)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class Scratch:
    """The data one run makes: names carry the run's prefix, every create the client sees is recorded as it happens
    (and written to the evidence folder, so a killed run can still be swept), and `cleanup` deletes them last-first.
    The ledger holds `# pid <pid>` then one `<url>\\t<roles team>` line per item still on the target; it is removed
    once nothing is left."""

    def __init__(self) -> None:
        self.prefix = run_prefix()
        self.made: list[tuple[httpx.Client, str, dict[str, str]]] = []
        self.left: list[str] = []
        self.ledger = evidence_dir(_case_id(), "scratch") / f"{self.prefix}.txt"

    def name(self, base: str) -> str:
        return f"{self.prefix}-{base}"

    @staticmethod
    def _line(client: httpx.Client, path: str) -> str:
        return f"{str(client.base_url).rstrip('/')}{path}\t{getattr(client, 'acting_team', 1)}"

    def _write(self) -> None:
        lines = self.left + [self._line(c, p) for c, p, _ in self.made]
        if not lines:
            self.ledger.unlink(missing_ok=True)
            return
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.ledger.write_text(f"# pid {os.getpid()}\n" + "".join(f"{line}\n" for line in lines))

    def track(self, client: httpx.Client, path: str, headers: dict[str, str] | None = None) -> None:
        self.made.append((client, path, dict(headers or {})))
        self._write()

    def cleanup(self, only: httpx.Client | None = None) -> None:
        left: list[str] = []
        mine = [m for m in self.made if only is None or m[0] is only]
        self.made = [m for m in self.made if m not in mine]
        for client, path, headers in reversed(mine):
            try:
                gone = client.delete(path, headers=headers).status_code in _GONE
            except httpx.HTTPError:
                gone = False
            if not gone:
                left.append(path)
                self.left.append(self._line(client, path))
        if mine:
            self._write()
            house_check("everything the run made is deleted", not left, left)

    def sweep_left(self) -> None:
        """Deletes what earlier runs of this use case left on the deployed host: a killed run never reached cleanup,
        so its ledger still lists its items. A ledger whose run is still alive is skipped. Only what a ledger proves is
        its run's own is deleted, as the walk team's admin: the ledger is named for a run prefix (RUN_PREFIX), the line
        names roles team 1 and a URL under the deployed API, and the item there still carries that prefix. Anything
        else is kept and named, so a corrupt or forged ledger neither stops a run nor deletes another team's data."""
        _deployed_guard()
        swept, kept_all = 0, []
        for ledger in sorted(self.ledger.parent.glob("*.txt")):
            prefix, lines = ledger.stem, ledger.read_text(errors="replace").splitlines()
            pid = lines[0][6:] if lines and lines[0].startswith("# pid ") else ""
            if not RUN_PREFIX.match(prefix) or not pid.isdigit():
                print(f"not swept: {ledger.name} is not a run ledger (its name or pid line)", flush=True)
                continue
            if _alive(int(pid)):
                continue
            kept = []
            for line in (raw for raw in lines[1:] if raw.strip()):
                url, _, team = line.partition("\t")
                own = team == "1" and url.startswith(f"{BASE_URL}/api/")
                outcome = self._delete(url, prefix) if own else "foreign"
                if outcome == "foreign":
                    print(f"not swept: {line!r} is not this run's own item in the walk team", flush=True)
                    kept.append(line)
                    continue
                swept += 1
                if outcome == "left":
                    kept.append(line)
                    kept_all.append(line)
            if kept:
                ledger.write_text(f"# pid {pid}\n" + "".join(f"{line}\n" for line in kept))
            else:
                ledger.unlink()
        if swept:
            house_check("what earlier runs left is deleted before this run starts", not kept_all, kept_all)

    @staticmethod
    def _delete(url: str, prefix: str) -> str:
        """"gone" once the item is deleted or not there, "foreign" when it does not carry the run's prefix, "left" when
        the host would not say or would not delete it. A 404 is gone: lines name only the walk team, whose admin sees
        every item in it."""
        try:
            with httpx.Client(headers=_role_headers("admin", 1), timeout=30) as c:
                got = c.get(url)
                if got.status_code == 404:
                    return "gone"
                if got.status_code != 200:
                    return "left"
                try:
                    item = got.json().get("data") or {}
                except ValueError:
                    item = {}
                names = [url.rsplit("/", 1)[1]] + [str(item.get(k) or "") for k in ("id", "name", "title", "workflowId")]
                if not any(name.startswith(prefix) for name in names):
                    return "foreign"
                return "gone" if c.delete(url).status_code in _GONE else "left"
        except httpx.HTTPError:
            return "left"


class _Client(httpx.Client):
    """A client that signs every call as its role and records what a call creates (201 with an id), for cleanup."""

    run: Scratch | None = None
    roles_team = 1
    acting_team = 1

    def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        # Requests that make the model answer: a chat message, a run or a test run. Refused on a deployed host before
        # they are sent, so a staging run spends nothing; counted locally (R-WALK-11). Checked here, not in request(),
        # because stream() and send() never pass through request().
        if request.method == "POST" and MODEL_ROUTE.search(request.url.path):
            if BASE_URL:
                raise SystemExit(
                    f"FAIL refused by the deployed-host guard: POST {request.url.path} makes the model answer; "
                    "a run against a deployed host makes no model call"
                )
            _USED_MODEL_CALLS["count"] += 1
        return super().send(request, **kwargs)

    def request(self, method: str, url: Any, **kwargs: Any) -> httpx.Response:
        res = super().request(method, url, **kwargs)
        if self.run is not None and method in ("POST", "PUT") and res.status_code == 201:
            try:
                made = (res.json().get("data") or {}).get("id")
            except ValueError:
                made = None
            path = str(url).split("?")[0].rstrip("/")
            if made:
                self.run.track(self, path if method == "PUT" else f"{path}/{made}", dict(kwargs.get("headers") or {}))
            elif method == "PUT":
                self.run.track(self, path, dict(kwargs.get("headers") or {}))
        return res


@contextmanager
def scratch() -> Generator[Scratch]:
    """The run's own data: deleted on the way out, also when the script fails."""
    run = Scratch()
    if BASE_URL:
        run.sweep_left()
    try:
        yield run
    finally:
        run.cleanup()


@contextmanager
def client(
    service: str, role: str = "admin", run: Scratch | None = None, *, team: int = 1, acts_in: int | None = None
) -> Generator[httpx.Client]:
    """A client of `service` on the target, signed in as `role` of roles team `team` (1, or 2 for a check across
    teams) and acting in that team, or naming roles team `acts_in` on the same sign-in (a person who is not a member
    there must be refused). Creates it sees are deleted by `run.cleanup()`. On staging only roles team 1 is allowed."""
    if OPS_ENV == "staging":
        _staging_team_one(acts_in or 1)
    headers = _role_headers(role, team)
    if acts_in is not None:
        headers["X-Team-Id"] = target_team(acts_in)
    with _Client(base_url=service_url(service), headers=headers, timeout=60) as c:
        c.run = run
        c.roles_team = team
        c.acting_team = acts_in or team
        try:
            yield c
        finally:
            # Deleted while this client is still open, whether the script passed or failed.
            if run is not None:
                run.cleanup(only=c)
            print(f"MODEL-CALLS {_USED_MODEL_CALLS['count']} ({OPS_ENV})", flush=True)


def person(role: str) -> str:
    """The email of the person `client(.., role)` acts as, for a field that names an owner."""
    if OPS_ENV == "local":
        email = _local_email(role)
        if email is None:
            raise SystemExit(f"FAIL no dev person for the {role} role (services/platform-service/seed)")
        return email
    accounts = role_accounts()
    who = accounts.deployed_account(accounts.read_env(accounts.roles_file()), role)
    if who is None:
        raise SystemExit(f"FAIL no staging account for {role}; fix: {accounts.SEED_FIX}")
    return who.email
