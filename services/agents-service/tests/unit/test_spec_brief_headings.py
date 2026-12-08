"""An agent's brief as its spec document heads every section: a section stored without a name (an older save, or one
saved from a flat brief) takes the label the workspace's own section list gives its kind, as both SDKs head it, and
its kind's id only when the list has no such section."""

from typing import cast

from ops_agents.domain.agent_spec import exported
from ops_service_kit.http import Json

STORED: Json = {
    "promptMode": "brief",
    "role": "Freezes accounts for callers.",
    "brief": {
        "purpose": "Freezes accounts for callers.",
        "sections": [
            {"kind": "tone", "name": "", "text": "Calm and plain."},
            {"kind": "escalation", "name": "", "text": "Say a person will call back."},
            {"kind": "custom", "name": "Freeze wording", "text": "Say freeze."},
        ],
    },
}


def test_a_section_stored_without_a_name_is_headed_by_the_workspace_list() -> None:
    doc = exported(STORED, "a1", labels={"tone": "Voice"})
    sections = cast(list[Json], cast(Json, doc["brief"])["sections"])
    assert [(s["kind"], s["heading"]) for s in sections] == [
        ("tone", "Voice"),
        ("escalation", "escalation"),
        ("custom", "Freeze wording"),
    ]
