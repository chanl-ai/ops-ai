"""Prepares each route of the app once per test run. FastAPI prepares an included router's routes again for every app
that includes it, and nearly every API test starts an app of its own, with some 320 routes.

Each app gets its own copy of a prepared route, and the copy asks that app for its dependency overrides, so a stand-in
caller one test sets reaches no other app. What was prepared is kept on the route itself: a router made for one app
goes when the app does. The FastAPI version this relies on is named in `ops_service_kit.contract.api_routes`. At a
FastAPI upgrade, check that the step wrapped here is still there, since the tests only run slower without it, and
whether a prepared route has another field that belongs to one app: only the dependency overrides are set here."""

from __future__ import annotations

import copy
from dataclasses import replace
from typing import Any

from fastapi import routing

STEP = "_build_effective_context"
KEPT = "_prepared_for_tests"


def share_prepared_routes() -> None:
    """Wraps the step where FastAPI prepares one route for one app. Without that step the tests still run, slower."""
    included: Any = getattr(routing, "_IncludedRouter", None)
    prepare: Any = getattr(included, STEP, None)
    if prepare is None:
        return

    def build(self: Any, route: Any) -> Any:
        if not isinstance(route, routing.APIRoute):
            return prepare(self, route)
        app = self.include_context.dependency_overrides_provider
        # All the include adds to a route, but for the app: two mounts of one router differ in prefix or responses.
        include = replace(self.include_context, dependency_overrides_provider=None)
        kept: list[tuple[Any, Any]] = vars(route).setdefault(KEPT, [])
        made = next((made for known, made in kept if known == include), None)
        if made is None:
            made = prepare(self, route)
            made.dependency_overrides_provider = None
            kept.append((include, made))
        own = copy.copy(made)
        own.dependency_overrides_provider = app
        return own

    setattr(included, STEP, build)
