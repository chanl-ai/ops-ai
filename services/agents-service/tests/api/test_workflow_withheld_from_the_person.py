"""A granted workflow the turn's person may not run, by failure mode: it is left out of the turn without a word, so
the agent answers that it has no such tool and the person never learns that their role is the reason."""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from ops_agents.api.child_runs import ChildRuns, acting_for
from ops_agents.api.deps import Runtime
from tests.api.test_child_runs import (
    stack,  # noqa: F401  # pyright: ignore[reportUnusedImport] - the shared app fixture
)
from tests.api.test_workflow_tools_for_the_person import member

# One the agent holds and the registry has published, and one it holds that was never published.
GRANTED = ["workflow:dispute_email", "workflow:never_published"]


async def withheld(runs: ChildRuns) -> list[str]:
    # Not on ChildRuns yet: read through Any so the missing method fails the test, not the type check.
    told: Any = getattr(runs, "withheld", None)
    assert told is not None, "ChildRuns says which granted workflows the turn's person may not run"
    return list(await told(GRANTED))


@pytest.mark.usefixtures("local_tenant")
async def test_the_turn_names_a_granted_workflow_its_person_may_not_run(
    stack: tuple[AsyncClient, Runtime],  # noqa: F811
) -> None:
    _, rt = stack
    runs = ChildRuns(rt)
    with acting_for(member("viewer")):
        assert await runs.offers(GRANTED) == [], "a viewer is not offered the workflow"
        told = await withheld(runs)
        assert len(told) == 1 and "dispute_email" in told[0], told
    with acting_for(member("builder")):
        assert [o.name for o in await runs.offers(GRANTED)] == ["workflow__dispute_email"]
        assert await withheld(runs) == [], "a builder may run it: nothing is withheld"
    assert await withheld(runs) == [], "a turn nobody is in has no person to tell"
