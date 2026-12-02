"""A service outside dev refuses to start on a session-token key too short to sign with: widget sessions, step-ups and
resume links are HMACs under it, so a short value is guessable however it was set."""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from ops_service_kit.settings import Settings, require_keys


def test_a_short_session_token_key_is_refused_outside_dev() -> None:
    settings = Settings(environment="production", session_token_key=SecretStr("x" * 31))
    with pytest.raises(ValueError, match="at least 32"):
        require_keys(settings, "session_token_key")
    require_keys(Settings(environment="production", session_token_key=SecretStr("x" * 32)), "session_token_key")
