"""`opsai logout`: ends a saved profile's sign-in at its own address and removes that profile's tokens. The sign-in is
renewed first, so it ends on the server even when the saved access token has lapsed. The profile keeps its address and
team. No token is printed."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from typing import Any

from ops_ai import OpsAI
from ops_ai._config import CannotSave, LoginInAddress, config_path, drop_tokens, profile_name, profile_values
from ops_ai._saved_file import file_lock
from ops_ai.errors import Unauthorized

from .common import emit, parser, refuse

# The limit of each sign-out, sent while the saved file is locked.
TIMEOUT_S = 10.0


def main(argv: list[str]) -> int:
    ns = parser("opsai logout", "End a saved sign-in and remove its tokens.").parse_args(argv)
    try:
        return _logout(ns)
    except Exception as exc:
        return refuse(exc)


def _logout(ns: argparse.Namespace) -> int:
    if ns.as_role or ns.base_url:
        raise ValueError("opsai logout acts on a saved profile at its own address: give --profile only")
    path = config_path()
    name = profile_name(ns.profile or os.environ.get("OPS_PROFILE"))
    still = [v for v in ("OPS_TOKEN", "OPS_API_KEY") if os.environ.get(v)]
    if still:
        sys.stderr.write(f"{' and '.join(still)} is still set: later commands keep using it until you unset it.\n")
    nothing = {"profile": name, "removed": False}
    if not path.exists():
        return emit(ns, nothing, text=f"Profile {name} has no saved sign-in.")
    # Held across the calls, so no other program renews or signs in to this profile before its tokens are removed.
    with file_lock(path) as held:
        saved = profile_values(name)
        token = saved.get("accessToken")
        if not (token or saved.get("refreshToken")):
            return emit(ns, nothing, text=f"Profile {name} has no saved sign-in.")
        ended = False
        if token:
            try:
                ended = _end(name, saved, str(token), held)
            except Exception as exc:
                # The kind of failure only: a transport error's text can quote the header that holds the token.
                why = (
                    str(exc)
                    if isinstance(exc, (CannotSave, LoginInAddress))
                    else "The server did not answer as expected. Try again."
                )
                sys.stderr.write(f"Could not sign out of profile {name}, so its tokens are kept. {why}\n")
                return 1
        if not held():
            sys.stderr.write(f"Another program took over {path}, so nothing was removed from it. Try again.\n")
            return 1
        drop_tokens(path, name)
    text = (
        f"Signed out of profile {name}."
        if ended
        else f"Removed the tokens of profile {name}. The server did not accept them, "
        "so the sign-in may stay open there until it expires."
    )
    return emit(ns, {"profile": name, "removed": True, "signedOut": ended}, text=text)


class _StillSignedIn(Exception):
    """Neither ended nor refused: the sign-in may still be open."""


def _end(name: str, saved: dict[str, Any], token: str, held: Callable[[], bool]) -> bool:
    """Ends the sign-in on the server: renews it once with the saved refresh token, keeps the new pair, then signs out
    with the new access token. The saved access token is never sent first: whether it has lapsed cannot be known here,
    and a refused sign-out would leave the sign-in open. When the renewal is refused, one sign-out is tried with the
    saved access token; False when that is refused too (the sign-in is over). Raises when it may still be open. A
    profile with no refresh token signs out with what it has."""
    if not saved.get("refreshToken"):
        return _sign_out(saved, token)
    ops = OpsAI.from_login(name, timeout=TIMEOUT_S)
    try:
        session = ops.config.session
        if session is None or session.saved is None:
            return False
        session.saved.holds = held
        status = ops._refresh_held()  # pyright: ignore[reportPrivateUsage]
        if status == 401:
            # Refused: the sign-in is over, or the server no longer knows this refresh token while the sign-in is
            # still open. One sign-out with the saved access token ends it in the second case.
            return _sign_out(saved, token)
        if status != 200 or not _sign_out(saved, session.access_token):
            raise _StillSignedIn
        return True
    finally:
        ops.close()


def _sign_out(saved: dict[str, Any], token: str) -> bool:
    """False when the server does not accept the access token."""
    ops = OpsAI(access_token=token, base_url=saved.get("baseUrl"), services=saved.get("services"), timeout=TIMEOUT_S)
    try:
        ops.raw.platform.auth_sign_out()
    except Unauthorized:
        return False
    finally:
        ops.close()
    return True
