"""The signed-in SDK client of a use case that runs against the target stack (the one `make up` or a box started)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from ops_ai import OpsAI
from usecase_harness import client, scratch, service_url, target_team


@contextmanager
def builder_sdk() -> Generator[tuple[OpsAI, str]]:
    """(the builder's SDK client, this run's name prefix); the run's own data is deleted on the way out."""
    with scratch() as run, client("agents", "builder", run) as http:
        token = http.headers["Authorization"].removeprefix("Bearer ")
        services = {s: service_url(s) for s in ("platform", "agents", "files")}
        yield OpsAI(access_token=token, team=target_team(), base_url=service_url("platform"), services=services), run.prefix
