# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""What the api, sdk and cli layers of uc-1321 share: the team's publish review turned on
and put back, the two agents, and the lines the audit log must hold for them. Each layer asks, decides and reads the
log its own way and compares what it read with `expected`."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from usecase_harness import Scratch, client, data, new_agent, person, until

REVIEW = "/v1/policies/publishReview"
WHY = "The daily limit is missing"
VIEW = "publishes"


@dataclass(frozen=True)
class Asked:
    """The agent whose publish is approved and the one whose publish is rejected, each by its id and name."""

    approved: tuple[str, str]
    rejected: tuple[str, str]


def _review(modes: dict[str, str]) -> dict[str, str]:
    """Sets the team's publish review as its admin and returns what the team had, else what the workspace has. Every
    token issued before is refused."""
    with client("platform", "admin") as priya:
        held = (data(priya.get(REVIEW)) or {}).get("value") or {}
        saved = priya.put(REVIEW, json={"value": modes})
        assert saved.status_code == 200, saved.text[:300]
        return held.get(priya.headers["X-Team-Id"]) or held.get("*") or {"agents": "never"}


@contextmanager
def two_agents_to_review(run: Scratch) -> Generator[Asked]:
    """Publish review on for agents, and two agents a builder made, which `run` deletes; the setting is put
    back after."""
    before = _review({"agents": "always"})
    try:
        with client("agents", "builder", run) as james:
            made = []
            for name in (run.name("Card disputes"), run.name("Fee waivers")):
                r = james.post("/v1/agents", json=new_agent(name, "Answers"))
                assert r.status_code == 201, r.text[:300]
                made.append((str(data(r)["id"]), name))
            yield Asked(*made)
    finally:
        _review(before)


def expected(asked: Asked) -> list[tuple[str, str, str]]:
    """Each line the log must hold, as (action, who, what a person reads)."""
    james, maya = person("builder"), person("approver")
    yes, no = asked.approved[1], asked.rejected[1]
    return sorted([
        ("publish.requested", james, f"Asked to publish agent {yes} v1"),
        ("publish.approved", maya, f"Approved the request to publish agent {yes} v1"),
        ("publish.published", maya, f"Published agent {yes} v1"),
        ("publish.requested", james, f"Asked to publish agent {no} v1"),
        ("publish.rejected", maya, f"Rejected the request to publish agent {no} v1: {WHY}"),
    ])


def about(asked: Asked, rows: list[Any]) -> list[tuple[str, str, str]]:
    """The rows of the log about the two agents, as `expected` names them, each as often as the log holds it."""
    names = (asked.approved[1], asked.rejected[1])
    lines = [(str(r["action"]), str(r["actorEmail"]), str(r["summary"])) for r in rows]
    return sorted(line for line in lines if any(name in line[2] for name in names))


def settled(asked: Asked, read: Callable[[], list[Any]]) -> list[tuple[str, str, str]]:
    """What `read` finds once every line is there (the log is written behind the publish), or what it held after 60 s."""
    want = expected(asked)
    until(lambda: len(about(asked, read())) >= len(want), timeout=60)
    return about(asked, read())
