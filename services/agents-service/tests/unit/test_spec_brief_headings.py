"""An agent's brief as its spec document heads every section: a section stored without a name (an older save, or one
saved from a flat brief) takes the label the workspace's default list gives its kind, not the kind's id."""

from typing import cast

from ops_agents.domain.agent_spec import spec_brief
from ops_service_kit.http import Json


def test_a_section_stored_without_a_name_is_headed_by_its_label() -> None:
    stored: Json = {
        "purpose": "Freezes accounts for callers.",
        "sections": [
            {"kind": "tone", "name": "", "text": "Calm and plain."},
            {"kind": "custom", "name": "Freeze wording", "text": "Say freeze."},
        ],
    }
    sections = cast(list[Json], spec_brief(stored, "Freezes accounts")["sections"])
    assert [(s["kind"], s["heading"]) for s in sections if s["kind"] in ("tone", "custom")] == [
        ("tone", "Tone"),
        ("custom", "Freeze wording"),
    ]
