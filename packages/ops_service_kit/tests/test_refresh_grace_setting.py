"""The window a rotated console refresh token stays accepted is bounded: a longer one is refused at start-up."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ops_service_kit.settings import Settings


def test_a_window_past_a_minute_stops_start_up() -> None:
    assert Settings().platform_refresh_grace_seconds == 30
    assert Settings(platform_refresh_grace_seconds=60).platform_refresh_grace_seconds == 60
    with pytest.raises(ValidationError, match="platform_refresh_grace_seconds"):
        Settings(platform_refresh_grace_seconds=61)
