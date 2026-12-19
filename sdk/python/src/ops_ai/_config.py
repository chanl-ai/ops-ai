"""Where the client connects and as whom, from arguments only: `Config.explicit` for a key or token the caller passes,
`login_config` for the profile `opsai login` saved, `Config.public` for the routes that need no credential. Nothing is
read from OPS_* variables. The profile file is `~/.config/ops-ai/config.json`, or $OPS_CONFIG (which only says where the
file is). A profile holding a person's `accessToken` and `refreshToken` renews them on a 401, and the renewed pair is
written back, since a refresh token works once."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

from .errors import MissingCredential


def config_path() -> Path:
    if os.environ.get("OPS_CONFIG"):
        return Path(os.environ["OPS_CONFIG"])
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "ops-ai" / "config.json"


def _saved() -> dict[str, Any]:
    path = config_path()
    return cast(dict[str, Any], json.loads(path.read_text())) if path.exists() else {}


def _profile_name(name: str | None) -> str:
    return name or str(_saved().get("current") or "default")


def profile_values(name: str | None) -> dict[str, Any]:
    path = config_path()
    if not path.exists():
        return {}
    profiles: dict[str, Any] = json.loads(path.read_text()).get("profiles") or {}
    return profiles.get(_profile_name(name)) or {}


def save_profile(name: str, fields: dict[str, Any], *, current: bool = False) -> Path:
    """Sets `fields` on a profile, leaving the rest of the file as it is; `current` makes it the one used by default.
    The file holds tokens, so only its owner reads it (mode 600)."""
    path = config_path()
    saved = _saved()
    profiles = cast(dict[str, Any], saved.setdefault("profiles", {}))
    cast(dict[str, Any], profiles.setdefault(name, {})).update(fields)
    if current:
        saved["current"] = name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved, indent=2))
    path.chmod(0o600)
    return path


def _keep_tokens(name: str) -> Callable[[str, str], None]:
    """Writes a renewed pair into the profile it came from."""

    def keep(access_token: str, refresh_token: str) -> None:
        save_profile(name, {"accessToken": access_token, "refreshToken": refresh_token})

    return keep


@dataclass
class Session:
    """A signed-in person's tokens, shared by every client made from one sign-in (`with_team`): a refresh token works
    once, so the first call that renews it changes it for all of them."""

    access_token: str
    refresh_token: str
    # Called with each renewed pair: a saved profile writes it back.
    on_renew: Callable[[str, str], None] | None = field(default=None, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    async_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


@dataclass
class Config:
    base_url: str
    api_key: str | None = None
    # A person's session token (`OpsAI.sign_in`, or the login's accessToken), sent as a Bearer token. When one is given
    # it is who the call acts as, ahead of an API key: some changes (editing a workflow) are a person's.
    access_token: str | None = None
    team: str | None = None
    # A session from `sign_in`: its token is sent instead of `access_token`, and a 401 renews it once and retries,
    # as after a role change (`permissions_changed`) or an expired token.
    session: Session | None = None
    # A service reached at its own address instead of through the origin, e.g. {"agents": "http://localhost:8700"}.
    services: dict[str, str] = field(default_factory=dict)
    timeout: float = 30.0
    max_retries: int = 2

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
                f"Profile {name} is anonymous, which only a local dev stack accepts, and {address} is not local: "
                "run `opsai login` for a deployed install."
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
    name = _profile_name(profile)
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
        _require_local(name, [base_url or "", *services.values()])
    session = None
    if token and saved.get("refreshToken"):
        session = Session(str(token), str(saved["refreshToken"]), on_renew=_keep_tokens(name))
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
