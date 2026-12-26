"""The sign-in service the saved sign-in tests talk to, on this machine, keeping the platform's rules: an access token
lapses, a refresh token is `<session id>.<secret>` and works once, and an old one ends the session. Tokens are `at-N`
and `<session id>.rt-N`. The fixture `start` starts one."""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

REFRESH = "/api/platform/v1/auth/refresh"
AGENT = {"id": "ag_1"}
REFUSED = {"success": False, "error": {"code": "unauthorized", "message": "Sign in again."}}
FAILED = {"success": False, "error": {"code": "internal_error", "message": "Something went wrong."}}
PEOPLE = {"a@ops.test": "usr_a", "b@ops.test": "usr_b"}


class Platform:
    """The sign-in service. `calls_per_token` is how many calls of one program an access token answers before it lapses
    for that program, `refresh_takes` delays each renewal, and `answer_in` sends a renewal's answer in twelve
    parts over that long."""

    def __init__(self, *, calls_per_token: int = 10**9, refresh_takes: float = 0.0, answer_in: float = 0.0) -> None:
        self.calls_per_token, self.refresh_takes, self.answer_in = calls_per_token, refresh_takes, answer_in
        self.issued = 0
        self.sessions: dict[str, dict[str, Any]] = {}
        # Per access token, its session and how many calls of one program it answers; a renewal does not end the token
        # before. Counted per program, so one that is held up never finds its calls spent by another.
        self.tokens: dict[str, tuple[str, int]] = {}
        self.used: Counter[tuple[str, str]] = Counter()
        self.refreshes = self.replays = self.sign_outs = self.signed_out = 0
        # "refresh" or "sign-out": the request that is answered 500, neither done nor refused.
        self.failing = ""
        self.refresh_at: list[float] = []
        self.served: list[str] = []
        # Run when a renewal or a sign-out arrives, before it is answered: what another program does meanwhile.
        self.at_refresh: Callable[[], None] | None = None
        self.at_sign_out: Callable[[], None] | None = None
        self.mu = threading.Lock()
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self.http.daemon_threads = True
        self.http.handle_error = lambda *_: None  # type: ignore[method-assign]  # a caller that gave up closed its end
        self.base = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()

    def open(self, person: str = "usr_a", *, lapsed: bool = True) -> tuple[str, str]:
        """A new session for `person` and its first pair; `lapsed` when its access token no longer answers."""
        with self.mu:
            session = f"ses_{len(self.sessions) + 1}"
            self.sessions[session] = {"person": person, "ended": False}
            return self._issue(session, calls=0 if lapsed else self.calls_per_token)

    def _issue(self, session: str, *, calls: int) -> tuple[str, str]:
        self.issued += 1
        pair = f"at-{self.issued}", f"{session}.rt-{self.issued}"
        self.sessions[session].update(access=pair[0], refresh=pair[1])
        self.tokens[pair[0]] = session, calls
        return pair

    def pair(self, session: str = "ses_1") -> tuple[str, str]:
        held = self.sessions[session]
        return held["access"], held["refresh"]

    def lapse(self, person: str) -> None:
        """Every access token `person` holds stops answering."""
        with self.mu:
            for token, (session, _) in self.tokens.items():
                if self.sessions[session]["person"] == person:
                    self.tokens[token] = session, 0

    def sign_in(self, email: str) -> dict[str, Any]:
        token, refresh = self.open(PEOPLE[email], lapsed=False)
        principal = {"kind": "person", "sub": PEOPLE[email], "email": email, "teamId": "team_a", "teamIds": ["team_a"]}
        return {"token": token, "refreshToken": refresh, "expiresAt": "2099-01-01T00:00:00Z", "principal": principal}

    def renew(self, refresh_token: str) -> tuple[str, str] | None:
        """The next pair, or None when the token is not the session's newest: that ends the session."""
        with self.mu:
            self.refreshes += 1
            self.refresh_at.append(time.monotonic())
            session = refresh_token.partition(".")[0]
            held = self.sessions.get(session)
            if held is None or held["ended"] or held["refresh"] != refresh_token:
                self.replays += 1
                if held is not None:
                    held["ended"] = True
                return None
            return self._issue(session, calls=self.calls_per_token)

    def acting(self, bearer: str | None, program: str, *, sign_out: bool) -> str | None:
        """The person a call's access token stands for, or None when it has lapsed or its session is over. `program`
        is the caller's User-Agent, which differs between the two SDKs."""
        token = (bearer or "").removeprefix("Bearer ")
        with self.mu:
            self.sign_outs += sign_out
            session, calls = self.tokens.get(token, ("", 0))
            if self.used[token, program] >= calls or self.sessions[session]["ended"]:
                return None
            self.used[token, program] += 1
            held = self.sessions[session]
            if sign_out:
                held["ended"] = True
                self.signed_out += 1
            else:
                self.served.append(held["person"])
            return str(held["person"])

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


def _handler(platform: Platform) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def caller(self) -> tuple[str | None, str]:
            return self.headers.get("authorization"), self.headers.get("user-agent") or ""

        def answer(self, status: int, body: Any = None, *, over: float = 0.0) -> None:
            raw = b"" if body is None else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            if not over:
                self.wfile.write(raw)
                return
            size = max(1, -(-len(raw) // 12))
            for start in range(0, len(raw), size):
                time.sleep(over / 12)
                self.wfile.write(raw[start : start + size])
                self.wfile.flush()

        def do_POST(self) -> None:
            sent = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
            if self.path.endswith("/v1/auth/sign-in"):
                return self.answer(200, {"success": True, "data": platform.sign_in(sent["email"])})
            if self.path.endswith("/v1/auth/" + platform.failing):
                return self.answer(500, FAILED)
            if self.path.endswith("/v1/auth/refresh"):
                if platform.at_refresh is not None:
                    platform.at_refresh()
                time.sleep(platform.refresh_takes)
                pair = platform.renew(sent["refreshToken"])
                if pair is None:
                    return self.answer(401, REFUSED)
                data = {"token": pair[0], "refreshToken": pair[1]}
                return self.answer(200, {"success": True, "data": data}, over=platform.answer_in)
            if self.path.endswith("/v1/auth/sign-out"):
                if platform.at_sign_out is not None:
                    platform.at_sign_out()
                ended = platform.acting(*self.caller(), sign_out=True)
                return self.answer(204) if ended else self.answer(401, REFUSED)
            return self.do_GET()

        def do_GET(self) -> None:
            person = platform.acting(*self.caller(), sign_out=False)
            self.answer(200, {"success": True, "data": AGENT}) if person else self.answer(401, REFUSED)

    return Handler


@pytest.fixture
def start() -> Iterator[Callable[..., Platform]]:
    """Starts a sign-in service; every one started is stopped when the test ends."""
    started: list[Platform] = []

    def make(**how: Any) -> Platform:
        started.append(Platform(**how))
        return started[-1]

    yield make
    for platform in started:
        platform.close()
