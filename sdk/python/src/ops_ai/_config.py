"""Where the client connects and as whom, from arguments only: `Config.explicit` for a key or token the caller passes,
`login_config` for the profile `opsai login` saved, `Config.public` for the routes that need no credential. Nothing is
read from OPS_* variables. The profile file is `~/.config/ops-ai/config.json`, or $OPS_CONFIG (which only says where the
file is). A profile holding a person's `accessToken` and `refreshToken` renews them on a 401, and the renewed pair is
written back, since a refresh token works once. Programs sharing the file take turns (`_saved_file`). A refresh token is
`<session id>.<secret>`, so another session's pair there is a new sign-in, taken only if it is the same person's."""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from ipaddress import IPv6Address
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse, urlsplit

from ._saved_file import file_lock, write_private
from .errors import MissingCredential, Unauthorized


def config_path() -> Path:
    if os.environ.get("OPS_CONFIG"):
        return Path(os.environ["OPS_CONFIG"])
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "ops-ai" / "config.json"


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return cast(dict[str, Any], json.loads(path.read_text()))
    except ValueError:
        # `from None`: the decoder's error carries the file's whole text, tokens included.
        raise ValueError(f"{path} is not valid JSON: fix or remove it, then run `opsai login`.") from None


def _saved() -> dict[str, Any]:
    return _read(config_path())


def profile_name(name: str | None) -> str:
    return name or str(_saved().get("current") or "default")


def profile_values(name: str | None) -> dict[str, Any]:
    profiles: dict[str, Any] = _saved().get("profiles") or {}
    return profiles.get(profile_name(name)) or {}


def _change(path: Path, change: Callable[[dict[str, Any]], None]) -> None:
    """Applies `change` to the file as it is now and moves the result into place. The caller holds `file_lock(path)`.
    The file holds tokens, so only its owner reads it (mode 600)."""
    saved = _read(path)
    change(saved)
    write_private(path, json.dumps(saved, indent=2))


def _set_fields(path: Path, name: str, fields: dict[str, Any], *, current: bool = False) -> None:
    def change(saved: dict[str, Any]) -> None:
        profiles = cast(dict[str, Any], saved.setdefault("profiles", {}))
        cast(dict[str, Any], profiles.setdefault(name, {})).update(fields)
        if current:
            saved["current"] = name

    _change(path, change)


def save_profile(name: str, fields: dict[str, Any], *, current: bool = False) -> Path:
    """Sets `fields` on a profile, leaving the rest of the file as it is; `current` makes it the one used by default."""
    path = config_path()
    with file_lock(path):
        _set_fields(path, name, fields, current=current)
    return path


def drop_tokens(path: Path, name: str) -> None:
    """Removes a profile's `accessToken` and `refreshToken`. The caller holds `file_lock(path)`."""

    def change(saved: dict[str, Any]) -> None:
        profile = cast(dict[str, Any], saved["profiles"][name])
        profile.pop("accessToken", None)
        profile.pop("refreshToken", None)

    _change(path, change)


def _address(profile: dict[str, Any]) -> tuple[Any, Any]:
    return profile.get("baseUrl"), profile.get("services")


def _session_id(refresh_token: str) -> str | None:
    session, dot, _ = refresh_token.partition(".")
    return session if dot else None


class LoginInAddress(ValueError):
    """An address holds a user name or a password, or cannot be read. Its text repeats no part of the address."""

    def __init__(self) -> None:
        super().__init__(
            "The address of Ops AI holds a user name or a password, or cannot be read. Correct it where it is set "
            "(base_url= or services=; for opsai --base-url, OPS_BASE_URL or the saved profile) and pass the key as "
            "api_key= (OPS_API_KEY for opsai), or sign in."
        )


# Blanks a client drops from the front of an address; `urlsplit` drops them from Python 3.11.4 on.
_BLANKS = "".join(map(chr, range(33)))


def _check_brackets(netloc: str) -> None:
    """Raises `ValueError` when brackets hold anything but one IPv6 address, or stand anywhere but round the host.
    `urlsplit` checks this in later Python releases only."""
    if "[" in netloc or "]" in netloc:
        host = re.fullmatch(r"\[([^\[\]]*)\](?::[0-9]*)?", netloc.rpartition("@")[2])
        IPv6Address(host[1] if host else "")


def _holds_login(address: str) -> bool:
    try:
        parts = urlsplit(address.lstrip(_BLANKS))
        _check_brackets(parts.netloc)
        _ = parts.port  # raises when it is no number, as a password without its @ is
        if parts.scheme in ("http", "https") and parts.netloc:
            return bool(parts.username or parts.password)
    except ValueError:
        return True  # what cannot be read may be a password, and the error of the reader would quote it
    # No web address: what stands before an @ may be a password.
    return "@" in address


def refuse_login_in(*addresses: str | None) -> None:
    """Raises `LoginInAddress` when one of them holds a user name or a password, which every request and log would carry
    beside the key, or cannot be read."""
    if any(address and _holds_login(address) for address in addresses):
        raise LoginInAddress


class CannotSave(ValueError):
    """The saved file takes no renewed pair, so none was asked for. Its text names the file and holds no token."""


@dataclass
class SavedSignIn:
    """The profile a session came from."""

    path: Path
    name: str
    # Where the profile pointed: a pair saved for another address is never sent to this one.
    address: tuple[Any, Any]
    # The pair this program last read or wrote there. A different one in the file is another program's renewal; this
    # is not compared with the pair in memory, which is ahead of the file when a save failed.
    seen: tuple[str, str] = field(repr=False)
    # Who the profile was signed in as when this program started; None in a file that does not say.
    person: str | None = None
    # Whether the lock taken for this renewal is still this program's (`file_lock`).
    holds: Callable[[], bool] = field(default=lambda: True, repr=False)

    def read(self) -> tuple[str, str] | None:
        """The pair in the file now; None when the profile is signed out there or points somewhere else. Raises
        `Unauthorized` (`sign_in_changed`) when it is another sign-in that is not known to be the same person's."""
        profiles = cast(dict[str, dict[str, Any]], _read(self.path).get("profiles") or {})
        profile = profiles.get(self.name) or {}
        access, refresh = profile.get("accessToken"), profile.get("refreshToken")
        if not (access and refresh) or _address(profile) != self.address:
            return None
        before, now = _session_id(self.seen[1]), _session_id(str(refresh))
        # Another sign-in, and not known to be the same person's: a file that does not say who (an older opsai wrote
        # it) cannot show that, so the program stops rather than go on as whoever signed in.
        if before != now and not (self.person and profile.get("personId") == self.person):
            raise Unauthorized(
                401,
                "sign_in_changed",
                f"Profile {self.name} is now signed in as someone else, so this program stopped: "
                "start it again to act as them.",
            )
        return str(access), str(refresh)

    def check_can_keep(self) -> None:
        """Before the refresh token is spent: rewrites the file as it is, the way the new pair will be written."""
        try:
            write_private(self.path, self.path.read_text(encoding="utf-8"))
        except OSError:
            raise CannotSave(
                f"The sign-in was not renewed because {self.path} cannot be saved: make that file or its folder "
                "writable, then try again."
            ) from None

    def keep(self, access_token: str, refresh_token: str) -> None:
        """Writes a renewed pair into the profile. The caller holds `file_lock(self.path)`; if another program has since
        taken that lock over, what it saved stays."""
        if not self.holds():
            return
        _set_fields(self.path, self.name, {"accessToken": access_token, "refreshToken": refresh_token})
        self.seen = (access_token, refresh_token)


@dataclass
class Session:
    """A signed-in person's tokens, shared by every client made from one sign-in (`with_team`): a refresh token works
    once, so the first call that renews it changes it for all of them."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    # Called with each renewed pair: a saved profile writes it back.
    on_renew: Callable[[str, str], None] | None = field(default=None, repr=False)
    # Set for a saved profile: a renewal holds that file's lock and reads it first, and `on_renew` runs under it.
    saved: SavedSignIn | None = field(default=None, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    async_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


@dataclass
class Config:
    base_url: str
    api_key: str | None = field(default=None, repr=False)
    # A person's session token (`OpsAI.sign_in`, or the login's accessToken), sent as a Bearer token. When one is given
    # it is who the call acts as, ahead of an API key: some changes (editing a workflow) are a person's.
    access_token: str | None = field(default=None, repr=False)
    team: str | None = None
    # A session from `sign_in`: its token is sent instead of `access_token`, and a 401 renews it once and retries,
    # as after a role change (`permissions_changed`) or an expired token.
    session: Session | None = None
    # A service reached at its own address instead of through the origin, e.g. {"agents": "http://localhost:8700"}.
    services: dict[str, str] = field(default_factory=dict)
    timeout: float = 30.0
    max_retries: int = 2

    def __post_init__(self) -> None:
        refuse_login_in(self.base_url, *self.services.values())

    @classmethod
    def explicit(
        cls,
        *,
        api_key: str | None = None,
        access_token: str | None = None,
        base_url: str | None = None,
        team: str | None = None,
        services: dict[str, str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        session: Session | None = None,
    ) -> Config:
        """A client's settings from its arguments alone. A credential (`api_key`, `access_token` or `session`) and the
        address are both required: nothing is filled in from OPS_* variables or a saved login."""
        if not (api_key or access_token or session):
            raise MissingCredential(
                "No credential: pass api_key= (or access_token=), or use OpsAI.from_login() for the login that "
                "`opsai login` saved. OPS_* variables are not read."
            )
        return cls._build(
            base_url=base_url,
            api_key=api_key,
            access_token=access_token,
            team=team,
            services=services,
            timeout=timeout,
            max_retries=max_retries,
            session=session,
        )

    @classmethod
    def public(
        cls,
        base_url: str | None,
        *,
        services: dict[str, str] | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
    ) -> Config:
        """Settings that send no credential and no team, for the routes that need none (sign-in)."""
        return cls._build(
            base_url=base_url,
            api_key=None,
            access_token=None,
            team=None,
            services=services,
            timeout=timeout,
            max_retries=max_retries,
            session=None,
        )

    @classmethod
    def _build(
        cls,
        *,
        base_url: str | None,
        api_key: str | None,
        access_token: str | None,
        team: str | None,
        services: dict[str, str] | None,
        timeout: float | None,
        max_retries: int | None,
        session: Session | None,
    ) -> Config:
        if not base_url:
            raise ValueError("No Ops AI address: pass base_url, as in base_url='https://ops.example.com'")
        return cls(
            base_url=base_url,
            api_key=api_key or None,
            access_token=access_token or None,
            team=team or None,
            services=dict(services or {}),
            timeout=timeout if timeout is not None else 30.0,
            max_retries=max_retries if max_retries is not None else 2,
            session=session,
        )


LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _require_local(name: str, addresses: list[str]) -> None:
    """A profile marked `anonymous` carries no credential: a dev-auth stack names the person by the team header alone.
    Any other server would take the header at its word, so every address the profile reaches must be this machine's."""
    for address in addresses:
        if address and urlparse(address).hostname not in LOCAL_HOSTS:
            raise MissingCredential(
                f"Profile {name} is anonymous, which only a local dev stack accepts, and one of its addresses is "
                "not local: run `opsai login` for a deployed install."
            )


def login_config(
    profile: str | None = None,
    *,
    base_url: str | None = None,
    team: str | None = None,
    services: dict[str, str] | None = None,
    timeout: float | None = None,
    max_retries: int | None = None,
) -> Config:
    """The settings `opsai login` saved in a profile (the file's current one when `profile` is left out), with the
    arguments given here winning. A profile holding a person's tokens renews them on a 401 and writes the new pair
    back. Only the login file is read, never OPS_* variables."""
    path = config_path()
    name = profile_name(profile)
    saved = profile_values(name)
    token, key = saved.get("accessToken"), saved.get("apiKey")
    anonymous = saved.get("anonymous") is True and not (token or key)
    if not (token or key or anonymous):
        # A profile holding only an address and team needs a different fix from a missing one.
        found = (
            f"Profile {name} in {config_path()} holds no API key or token. Run `opsai login`, or on a local dev stack "
            'add "anonymous": true to it'
            if name in (_saved().get("profiles") or {})
            else f"No saved login for profile {name} in {config_path()}: run `opsai login`"
        )
        raise MissingCredential(f"{found}, or pass api_key= to OpsAI().")
    services = {**(saved.get("services") or {}), **(services or {})}
    base_url = base_url or saved.get("baseUrl")
    if anonymous:
        # First, so an address that holds a login is told how to be corrected.
        refuse_login_in(base_url, *services.values())
        _require_local(name, [base_url or "", *services.values()])
    session = None
    if token and saved.get("refreshToken"):
        pair = str(token), str(saved["refreshToken"])
        source = SavedSignIn(path, name, _address(saved), pair, saved.get("personId"))
        session = Session(*pair, on_renew=source.keep, saved=source)
    return Config._build(
        base_url=base_url,
        api_key=key,
        access_token=token,
        team=team if team is not None else saved.get("team"),
        services=services,
        timeout=timeout,
        max_retries=max_retries,
        session=session,
    )
