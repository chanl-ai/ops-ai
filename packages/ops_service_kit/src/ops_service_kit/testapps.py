"""What a suite that starts an app per test needs: `released_apps` frees the app a test built (FastAPI's module-level
caches hold every endpoint closure they saw, and with it the app), and `share_routes` builds a module-level router's
routes once per process."""

from __future__ import annotations

import copy
import dataclasses
from collections.abc import Iterator
from typing import Any

from fastapi import routing as _routing
from fastapi.dependencies import models as _models

__all__ = ["release_app_caches", "released_apps", "share_routes"]

_CACHES = ("_is_gen_callable_cached", "_is_async_gen_callable_cached", "_is_coroutine_callable_cached")


def release_app_caches() -> int:
    """Clears FastAPI's per-callable caches and returns how many it found (0 when a FastAPI release renamed them)."""
    found = 0
    for name in _CACHES:
        cache = getattr(_models, name, None)
        if cache is not None and hasattr(cache, "cache_clear"):
            cache.cache_clear()
            found += 1
    return found


def released_apps() -> Iterator[None]:
    """Body of an autouse fixture: the test runs, then the caches let go of its app."""
    yield
    release_app_caches()


_BUILT = "_ops_built_for"
_PROVIDER = "dependency_overrides_provider"


def share_routes() -> bool:
    """FastAPI resolves each included route (its dependencies, models and response fields) again for every app, on the
    app's first request. After this call a route object is resolved once per way it is included, and each app gets its
    own copy that reads its own `dependency_overrides`. False, and nothing changed, on a FastAPI without these parts.

    Only a router several apps include gains by it: one made inside the app factory has new routes for each app."""
    router: Any = getattr(_routing, "_IncludedRouter", None)
    context = getattr(_routing, "_RouterIncludeContext", None)
    build: Any = getattr(router, "_build_effective_context", None)
    if build is None or not dataclasses.is_dataclass(context):
        return False
    if _PROVIDER not in {f.name for f in dataclasses.fields(context)}:
        return False
    if getattr(build, _BUILT, False):
        return True

    def shared(self: Any, route: Any) -> Any:
        if not isinstance(route, _routing.APIRoute):
            return build(self, route)
        included = self.include_context
        # Kept on the route, without the app: an app's own routes go when it does, and no app outlives its test.
        plain = dataclasses.replace(included, **{_PROVIDER: None})
        built: list[tuple[Any, Any]] = route.__dict__.setdefault(_BUILT, [])
        found = next((resolved for way, resolved in built if way == plain), None)
        if found is None:
            found = build(dataclasses.replace(self, include_context=plain), route)
            built.append((plain, found))
        mine = copy.copy(found)
        setattr(mine, _PROVIDER, getattr(included, _PROVIDER))
        return mine

    setattr(shared, _BUILT, True)
    router._build_effective_context = shared
    return True
