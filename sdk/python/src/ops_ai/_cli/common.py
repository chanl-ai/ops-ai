"""Shared argument parsing, client construction and printing for `opsai` areas."""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import ssl
import sys
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse
from urllib.request import getproxies, proxy_bypass

import httpx

from ops_ai import OpsAI
from ops_ai._config import Session, profile_values
from ops_ai._io import load_data
from ops_ai._tools import ToolRefused
from ops_ai._transport import REFRESH_PATH
from ops_ai.errors import EXIT_CODES, NotFound, OpsError, PublishBlocked, RunFailed

from . import done

CHECK_ADDRESS = "Check the address and that Ops AI is running."


class _VerbOptions(argparse.ArgumentParser):
    """The shared options as a parent of a verb's parser (`verb_options`)."""


class _Area(argparse.ArgumentParser):
    """An area's parser: every verb added below it, at any depth, is a `_Verb`."""

    def add_subparsers(self, **kwargs: Any) -> Any:
        kwargs.setdefault("parser_class", _Verb)
        return super().add_subparsers(**kwargs)


class _Verb(_Area):
    """A verb's parser. It takes the shared options whether or not the area asked for them, so they may follow the
    verb in every area; given in both places, the value after the verb wins."""

    def __init__(self, *args: Any, parents: Sequence[argparse.ArgumentParser] = (), **kwargs: Any) -> None:
        shared = [] if any(isinstance(p, _VerbOptions) for p in parents) else [verb_options()]
        super().__init__(*args, parents=[*parents, *shared], **kwargs)


def parser(prog: str, description: str) -> argparse.ArgumentParser:
    """An area's parser. The shared options are read before the verb here and after it by every verb's own parser."""
    ap = _Area(prog=prog, description=description)
    _options(ap)
    return ap


def verb_options() -> argparse.ArgumentParser:
    """The same options for a verb's own parser, so they may follow its arguments (`opsai resources list x --json`).
    Unset there, they keep what was given before the verb. Every verb of `parser()` has them already; an area that
    still names them as a parent gets them once."""
    parent = _VerbOptions(add_help=False, argument_default=argparse.SUPPRESS)
    _options(parent)
    return parent


def _options(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--profile")
    ap.add_argument("--team")
    ap.add_argument("--base-url")
    ap.add_argument("--json", action="store_true", dest="as_json")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument(
        "--as",
        dest="as_role",
        metavar="ROLE",
        help="dev only: sign in on a local stack as a seeded person: a dev role, a name (james), or an email",
    )


# A local stack's services, each at its own port as `make` starts them (make/env.mk), when its port is named.
SERVICE_PORTS = {
    "platform": "OPS_PLATFORM_PORT",
    "agents": "OPS_AGENTS_PORT",
    "tools": "OPS_TOOLS_PORT",
    "kb": "OPS_KB_PORT",
    "files": "OPS_FILES_PORT",
    "documents": "OPS_DOCUMENTS_PORT",
    "models": "OPS_MODELS_PORT",
}
SEED = Path("services/platform-service/seed")
# The default port of each service when `make` names none (make/env.mk), before OPS_PORT_OFFSET is added.
DEFAULT_PORTS = {
    "platform": 8710,
    "agents": 8700,
    "tools": 8720,
    "kb": 8740,
    "files": 8750,
    "documents": 8760,
    "models": 8730,
}


def local_services(base: str | None) -> dict[str, str]:
    """The services' addresses on this machine: each port a variable names, and, with no base URL given, the make
    defaults plus OPS_PORT_OFFSET for the rest, so a stack that `make up` started answers outside make too. A base
    URL (the console's address) already reaches every service, so no ports are guessed beside it."""
    named = {s: f"http://127.0.0.1:{os.environ[v]}" for s, v in SERVICE_PORTS.items() if os.environ.get(v)}
    if base:
        return named
    offset = int(os.environ.get("OPS_PORT_OFFSET") or 0)
    return {s: f"http://127.0.0.1:{port + offset}" for s, port in DEFAULT_PORTS.items()} | named


def client(ns: argparse.Namespace) -> OpsAI:
    """The client a command acts as: `--as` (dev only), else the key or token in OPS_API_KEY / OPS_TOKEN, else the
    login `opsai login` saved. The command reads its documented variables here and hands them to the SDK as arguments;
    the SDK itself reads none."""
    return dev_client(ns) if getattr(ns, "as_role", None) else done.watch(_named_client(ns))


def _named_client(ns: argparse.Namespace) -> OpsAI:
    profile = ns.profile or os.environ.get("OPS_PROFILE")
    key, token = os.environ.get("OPS_API_KEY"), os.environ.get("OPS_TOKEN")
    if not (key or token):
        return OpsAI.from_login(profile, team=ns.team, base_url=ns.base_url)
    saved = profile_values(profile)
    return OpsAI(
        api_key=key,
        access_token=token,
        base_url=ns.base_url or os.environ.get("OPS_BASE_URL") or saved.get("baseUrl"),
        team=ns.team or os.environ.get("OPS_TEAM") or saved.get("team"),
        services=saved.get("services"),
    )


def dev_client(ns: argparse.Namespace) -> OpsAI:
    """`--as`: a dev seed person signed in through the password sign-in, the way `make api AS=<role>` signs in, acting
    in `--team` or the team their sign-in names. Only against a local stack: the dev seed's password opens nothing
    else. The session is kept until it expires and renewed on a 401 with its refresh token."""
    base, services, session, team = dev_sign_in(ns)
    if session.get("refreshToken"):
        keep = Session(session["token"], session["refreshToken"], on_renew=session.get("_keep"))
        return done.watch(
            OpsAI(base_url=base, services=services, access_token=session["token"], team=team, session=keep)
        )
    return done.watch(OpsAI(base_url=base, services=services, access_token=session["token"], team=team))


def dev_sign_in(
    ns: argparse.Namespace, *, fresh: bool = False
) -> tuple[str, dict[str, str], dict[str, Any], str | None]:
    """The address, per-service addresses, session and team of a `--as` sign-in; `fresh` signs in again rather than
    use a kept session, which may hold no refresh token (`make api` keeps none)."""
    given = ns.base_url or os.environ.get("OPS_BASE_URL")
    services = local_services(given)
    base = given or services["platform"]
    # Both addresses: under `make` the stack's ports are exported, so the platform address is local even when the
    # caller pointed --base-url at another host.
    platform = services.get("platform") or base
    hosts = {urlparse(u).hostname or "" for u in (base, platform)}
    if not hosts <= {"127.0.0.1", "localhost"}:
        raise ValueError("--as signs in dev seed people on a local stack only")
    email = dev_email(ns.as_role)
    session = None if fresh else _cached(ns.as_role, platform)
    if session is not None and not session.get("refreshToken"):
        # A session with no refresh token (make api keeps none) cannot renew after a role change answers
        # permissions_changed, so it is signed in again rather than reused.
        session = None
    if session is None:
        password = os.environ.get("OPS_PLATFORM_DEMO_PASSWORD") or "northfield-demo"
        try:
            session = sign_in(base, services, email, password)
        except NotFound as e:
            raise ValueError(
                f"no Ops AI stack answers sign-in at {base}; start one with make up, name its ports (OPS_PLATFORM_PORT "
                "and the others, or OPS_PORT_OFFSET), or set OPS_BASE_URL to the console's address"
            ) from e
        _keep(ns.as_role, platform, session)
    who, kept = ns.as_role, session
    session["_keep"] = lambda token, refresh: _keep(who, platform, {**kept, "token": token, "refreshToken": refresh})
    return base, services, session, team_of(ns.team, session)


def sign_in(base: str, services: dict[str, str], email: str, password: str) -> dict[str, Any]:
    """The password sign-in: the session platform-service answers (token, refresh token, principal)."""
    anonymous = OpsAI.anonymous(base, services=services)
    try:
        return cast(dict[str, Any], anonymous.raw.platform.auth_sign_in({"email": email, "password": password}))
    finally:
        anonymous.close()


def team_of(chosen: str | None, session: dict[str, Any]) -> str | None:
    """`chosen`, else the team the sign-in names as the person's own, else their first."""
    principal = cast(dict[str, Any], session.get("principal") or {})
    return chosen or principal.get("teamId") or next(iter(principal.get("teamIds") or []), None)


def _seed() -> Path:
    for folder in (Path.cwd(), *Path.cwd().parents):
        if (folder / SEED / "dev-roles.json").is_file():
            return folder / SEED
    raise ValueError(f"--as: no {SEED} above this folder; give an email instead")


def dev_email(who: str) -> str:
    """The email `who` names: an email, a dev role (seed/dev-roles.json), or a seeded person's full name, first name or
    email name (seed/people.json)."""
    if "@" in who:
        return who
    roles = _roles()
    if who in roles:
        return roles[who]
    people = cast(list[dict[str, Any]], json.loads((_seed() / "people.json").read_text())["people"])
    wanted = who.strip().lower()
    hits = [
        str(p["email"])
        for p in people
        if wanted in (p["name"].lower(), p["name"].split()[0].lower(), p["email"].split("@")[0].lower())
    ]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise ValueError(f"--as {who} names {len(hits)} people; give the email: {', '.join(hits)}")
    names = ", ".join(p["name"].split()[0].lower() for p in people)
    raise ValueError(f"--as {who} is not a dev role or a seeded person; use one of {', '.join(roles)}, {names}")


def _cache_file(who: str) -> Path | None:
    """The session file `make api AS=` keeps too, so the two share one sign-in per person; none outside the repo, where
    an email signs in each time."""
    tokens = os.environ.get("OPS_API_TOKENS")
    try:
        root = Path(tokens) if tokens else _seed().parents[2] / ".run" / "api-tokens"
    except ValueError:
        return None
    key = dev_email(who) if "@" in who or who not in _roles() else who
    return root / f"local-{re.sub(r'[^a-z0-9._-]', '_', key.lower())}.json"


def _roles() -> dict[str, str]:
    known = json.loads((_seed() / "dev-roles.json").read_text())
    return {k: str(v) for k, v in known.items() if not k.startswith("_")}


def _cached(who: str, platform: str) -> dict[str, Any] | None:
    """A kept session that has not expired, issued by this stack's platform-service (another stack signs with another
    key)."""
    path = _cache_file(who)
    if path is None:
        return None
    try:
        saved = cast(dict[str, Any], json.loads(path.read_text()))
        expires = datetime.fromisoformat(str(saved["expiresAt"]).replace("Z", "+00:00")).timestamp()
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if expires < time.time() + 30 or saved.get("platform") != platform:
        return None
    team = saved.get("team")
    return {**saved, "principal": {"email": saved.get("email"), **({"teamId": team} if team else {})}}


def _keep(who: str, platform: str, session: dict[str, Any]) -> None:
    principal = cast(dict[str, Any], session.get("principal") or {})
    saved = {
        "email": principal.get("email") or session.get("email"),
        "team": team_of(None, session),
        "platform": platform,
        "token": session["token"],
        "refreshToken": session.get("refreshToken"),
        "expiresAt": session.get("expiresAt"),
    }
    path = _cache_file(who)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved))
    path.chmod(0o600)


def payload(value: str | None) -> Any:
    if value is None or value == "":
        return {}
    if value == "-":
        return load_data(sys.stdin.read())
    if "=" in value and not Path(value).exists() and not value.startswith("{"):
        out: dict[str, Any] = {}
        for part in value.split(","):
            key, _, item = part.partition("=")
            out[key] = item
        return out
    return load_data(value)


def emit(ns: argparse.Namespace, data: Any, *, text: str | None = None) -> int:
    if ns.as_json:
        sys.stdout.write(json.dumps(data, default=str) + "\n")
        return 0
    if ns.quiet:
        return 0
    sys.stdout.write((text if text is not None else _plain(data)) + "\n")
    return 0


# The errors after which the service may have the whole call: only its answer is missing.
UNFINISHED = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)


def _unanswered(exc: httpx.TransportError) -> str:
    """What a call that got no whole answer says: the address it went to, the cause, and what to do. A write that may
    have run is never to be repeated unseen, nor is a command that had already changed something: the lines after this
    one say what. An error these words do not fit is told by its cause alone."""
    again = "" if done.anything() else "Try again."
    try:
        request = exc.request
    except RuntimeError:
        # An error made without a request: with a text, it is a sign-in renewal given up on.
        return f"{exc} {again}".rstrip() if str(exc) else type(exc).__name__
    cause = _cause(exc, request)
    url = request.url
    # netloc is the host and port, without the user name and password an address may hold.
    address = f"{url.scheme}://{url.netloc.decode()}"
    if isinstance(exc, (httpx.ConnectTimeout, httpx.ConnectError)):
        proxied = getproxies().get(url.scheme) and not proxy_bypass(url.host)
        reached = f"{address} through the proxy this machine is set to use" if proxied else address
        why = (
            "it did not answer in time"
            if isinstance(exc, httpx.ConnectTimeout)
            else _why_unreached(exc) or cause.rstrip(".")
        )
        return f"Could not reach {reached}: {why}. {'Check the proxy too.' if proxied else CHECK_ADDRESS}"
    if not isinstance(exc, UNFINISHED) or isinstance(exc, httpx.PoolTimeout):
        return cause
    said = f"{address} did not finish answering ({cause.rstrip('.')})."
    # A renewal changes nothing but the sign-in, and the call it was for was turned away before it did anything.
    if request.method == "GET" or request.url.path.endswith(REFRESH_PATH):
        return f"{said} {again}".rstrip()
    return f"{said} {done.MAY_HAVE}"


def _cause(exc: httpx.TransportError, request: httpx.Request) -> str:
    """The error's own words, without its number and without what the request keeps secret: the password in its address,
    and the sign-in or key in its headers."""
    said = re.sub(r"^\[Errno -?\d+\] ", "", str(exc)) or type(exc).__name__
    raw = request.url.userinfo.decode()
    secrets = {raw, raw.partition(":")[2], request.url.password}
    for name in ("authorization", "x-api-key"):
        value = request.headers.get(name, "")
        # h11 names a refused header by its bytes, where a line break reads as \\n.
        secrets |= {value, value.removeprefix("Bearer "), repr(value)[1:-1], repr(value.removeprefix("Bearer "))[1:-1]}
    for secret in sorted(filter(None, secrets), key=len, reverse=True):
        said = said.replace(secret, "***")
    return said


def _why_unreached(exc: BaseException) -> str | None:
    """A failed connection in plain words, or None when it is none of the common ones."""
    cause: BaseException | None = exc
    while cause:
        if isinstance(cause, ssl.SSLCertVerificationError):
            return f"its certificate is not trusted here ({cause.verify_message})"
        if isinstance(cause, socket.gaierror):
            return "that name was not found"
        if isinstance(cause, ConnectionRefusedError):
            return "nothing is running there"
        cause = cause.__cause__ or cause.__context__
    return None


def refuse(exc: BaseException, *, refused: int | None = None) -> int:
    """What went wrong and what the command had already done, on stderr, and an exit status per error kind
    (ops_ai.errors.EXIT_CODES), so a script can tell a refused call from a failed app without reading the text.
    `refused` overrides what an answer from the service (OpsError) exits with, for a verb whose exit 1 means something
    else (`agents eval`: blocked passes 2)."""
    code = _refused(exc, refused)
    done.tell(str(exc))
    return code


def _refused(exc: BaseException, refused: int | None) -> int:
    if isinstance(exc, RunFailed):
        sys.stderr.write(exc.line() + "\n")
        return EXIT_CODES[exc.kind]
    if isinstance(exc, PublishBlocked):
        # A blocker is refused whatever verb met it (`agents eval` included): exit 3, one line per problem.
        sys.stderr.write(f"{exc.code}: {exc.message}\n")
        for p in exc.problems:
            sys.stderr.write(f"  {p.get('kind') or p.get('code')}: {p.get('message', '')}\n")
        return EXIT_CODES["refused"]
    if isinstance(exc, OpsError):
        path = exc.details.get("path") if isinstance(exc.details, dict) else None
        where = path[0] if isinstance(path, list) and path else path
        sys.stderr.write(f"{exc.code}: {where}: {exc.message}\n" if where else f"{exc.code}: {exc.message}\n")
        # A refused spec (`spec_invalid`) names each broken rule at its JSON pointer.
        problems = exc.details.get("problems") if isinstance(exc.details, dict) else None
        for p in problems if isinstance(problems, list) else []:
            if isinstance(p, dict):
                sys.stderr.write(f"  {p.get('path', '')}: {p.get('message', '')}\n")
        return EXIT_CODES[exc.kind] if refused is None else refused
    if isinstance(exc, (NotImplementedError, ToolRefused)):
        # A function the sandbox could not run is refused input, as a bad spec file is.
        sys.stderr.write(f"{exc}\n")
        return 2
    if isinstance(exc, httpx.TransportError):
        sys.stderr.write(f"{_unanswered(exc)}\n")
        return 2
    if isinstance(exc, httpx.InvalidURL):
        # It quotes the part it could not read, which may be a piece of the password in the address.
        sys.stderr.write(f"The address cannot be read: {str(exc).split(':')[0].split(',')[0]}. Check --base-url.\n")
        return 2
    # An error raised with no text (a timeout, often) is named by its class, never printed as a blank line.
    sys.stderr.write(f"{str(exc) or type(exc).__name__}\n")
    return 1 if isinstance(exc, ValueError) else 2


def _plain(data: Any) -> str:
    if isinstance(data, str):
        return data
    return json.dumps(data, indent=2, default=str)


def short(value: Any, n: int = 160) -> str:
    """One value on one line, cut to `n` characters."""
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def table(ns: argparse.Namespace, rows: Any, *columns: str) -> int:
    """A list as one line per row, the named fields in order (a dotted name reads a nested field); `--json` prints the
    rows as they came."""
    items = list(rows or [])
    lines = ["  ".join(short(_field(r, c), 80) for c in columns) for r in items]
    return emit(ns, items, text="\n".join(lines) if lines else "(none)")


def _field(row: Any, name: str) -> Any:
    value = row
    for part in name.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return "-" if value is None or value == "" else value


def console_url(path: str) -> str | None:
    """The console's page for `path` on a local stack, when its port is known (`make` exports it)."""
    port = os.environ.get("OPS_CONSOLE_PORT")
    return f"http://localhost:{port}{path}" if port else None


def values(pairs: list[str] | None) -> dict[str, str]:
    """`k=v` arguments as a dict."""
    out: dict[str, str] = {}
    for pair in pairs or []:
        key, sep, item = pair.partition("=")
        if not sep:
            raise ValueError(f"{pair}: give a field as name=value")
        out[key] = item
    return out


# What a test run makes is named with this prefix, in the title or file name the routes already store, so
# `opsai test-data clean` finds it later and nothing unmarked is ever taken for test data.
MARK = "[test] "


def testing(ns: argparse.Namespace) -> bool:
    """A dev seed sign-in (`--as`) is a test run on a local stack; OPS_TEST_DATA=1 marks a profile's runs too."""
    return bool(getattr(ns, "as_role", None)) or os.environ.get("OPS_TEST_DATA") == "1"


def marked(ns: argparse.Namespace, name: str) -> str:
    """`name` with the test-data prefix on a test run, as it is otherwise."""
    return f"{MARK}{name}" if testing(ns) and not name.startswith(MARK) else name
