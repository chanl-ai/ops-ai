"""`opsai logout`: ends a saved profile's sign-in at its own address and removes that profile's tokens. The profile
keeps its address and team. No token is printed."""

from __future__ import annotations

import argparse
import os
import sys

from ops_ai import OpsAI
from ops_ai._config import config_path, drop_tokens, profile_name, profile_values
from ops_ai._saved_file import file_lock
from ops_ai.errors import Unauthorized

from .common import emit, parser, refuse

# The sign-out is sent while the saved file is locked, so it must end before the lock counts as stale.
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
    nothing = {"profile": name, "removed": False}
    if not path.exists():
        return emit(ns, nothing, text=f"Profile {name} has no saved sign-in.")
    # Held across the call, so no other program renews or signs in to this profile before its tokens are removed.
    with file_lock(path):
        saved = profile_values(name)
        token = saved.get("accessToken")
        if not (token or saved.get("refreshToken")):
            return emit(ns, nothing, text=f"Profile {name} has no saved sign-in.")
        ended = False
        if token:
            ops = OpsAI(
                access_token=str(token),
                base_url=saved.get("baseUrl"),
                services=saved.get("services"),
                timeout=TIMEOUT_S,
            )
            try:
                ops.raw.platform.auth_sign_out()
                ended = True
            except Unauthorized:
                pass
            except Exception as exc:
                # The kind of failure only: a transport error's text can quote the header that holds the token.
                sys.stderr.write(
                    f"Could not sign out of profile {name} ({type(exc).__name__}): its tokens are kept. Try again.\n"
                )
                return 1
            finally:
                ops.close()
        drop_tokens(path, name)
    text = (
        f"Signed out of profile {name}."
        if ended
        else f"Removed the tokens of profile {name}. The server did not accept them, "
        "so the sign-in may stay open there until it expires."
    )
    return emit(ns, {"profile": name, "removed": True, "signedOut": ended}, text=text)
