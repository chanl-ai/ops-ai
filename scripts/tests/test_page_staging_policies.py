"""A page marked safe for staging may turn a policy on in the roles team (uc-988 and uc-989 turn on AI steps); the
staging target puts every policy the page changed back when the page ends, even when it fails, so the team is left as
the run found it."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "docs/usecases/lib"))

import page_staging


class Reply:
    def __init__(self, data: Any) -> None:
        self.status_code, self.data = 200, data

    def json(self) -> Any:
        return {"success": True, "data": self.data}


class Platform:
    """The policies routes of platform-service, over one team's values."""

    def __init__(self, values: dict[str, Any]) -> None:
        self.values = dict(values)

    def get(self, path: str, **_: Any) -> Reply:
        return Reply([{"key": k, "value": v} for k, v in self.values.items()])

    def put(self, path: str, json: Any, **_: Any) -> Reply:
        self.values[path.rsplit("/", 1)[1]] = json["value"]
        return Reply({})


def test_a_policy_the_page_turned_on_is_put_back_after_the_page_fails() -> None:
    platform = Platform({"aiSteps": False, "chatRetentionDays": 30})
    with pytest.raises(RuntimeError), page_staging.policies_kept(platform):
        platform.put("/v1/policies/aiSteps", {"value": True})
        raise RuntimeError("a step failed")
    assert platform.values == {"aiSteps": False, "chatRetentionDays": 30}
