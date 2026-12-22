"""AI Risk review decisions whose decider the tenant no longer holds: a person removed or suspended after deciding in
the Reviews queue must not leave the review waiting under an id no queue item can decide. Faked at the HTTP edge as in
test_risk_reviews.py; the platform app, its store and its database are real."""

from __future__ import annotations

import pytest

from .conftest import SignInRig
from .test_risk_reviews import (  # pyright: ignore[reportPrivateUsage]
    _decide,  # pyright: ignore[reportPrivateUsage]
    _event_keys,  # pyright: ignore[reportPrivateUsage]
    _intake,  # pyright: ignore[reportPrivateUsage]
    _latest,  # pyright: ignore[reportPrivateUsage]
    _project,  # pyright: ignore[reportPrivateUsage]
    _review,  # pyright: ignore[reportPrivateUsage]
    rig,  # noqa: F401  # pyright: ignore[reportUnusedImport]  # the fixture, named by usefixtures
    stored,  # noqa: F401  # pyright: ignore[reportUnusedImport]  # the fixture `rig` needs
)

pytestmark = pytest.mark.usefixtures("rig")


async def test_a_decider_the_tenant_does_not_hold_is_refused_and_the_review_is_asked_again(signin: SignInRig) -> None:
    project = await _project(signin, "Claims triage")
    assessment = await _intake(signin, project["id"], personalData="yes")
    review = _review(await _latest(signin, project["id"]), "privacy")
    gone = await _decide(signin, review["id"], project["id"], assessment["id"], f"left@{signin.zone}")
    assert (gone.status_code, gone.json()["error"]["code"]) == (403, "decider_unknown"), gone.text
    again = _review(await _latest(signin, project["id"]), "privacy")
    assert again["id"] != review["id"], "the review still waits under the id no queue item can decide"
    assert await _event_keys(signin) == sorted([review["id"], again["id"]]), "the fresh review is never reported"
