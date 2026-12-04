"""uc-757, cli layer: docs/usecases/agents-service/a-builder-writes-a-skill-with.md, step 9. A developer runs
`opsai skills apply` and `opsai skills publish` on a file with steps, `opsai agents apply` on a file with a brief, then
`opsai agents publish-check`, `add-reference` and `publish`. Platform sign-in (lib/main_chains.py bank_stack); no
model is called."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any

from apps_walk import ops_cli
from brief_steps import (
    COMPLIANCE_TEXT,
    SECTIONS,
    brief,
    compliance_id,
    compliance_sections,
    confirm_skill,
    freeze_skill,
    sections_brief,
    with_compliance,
)
from main_chains import bank_stack, publish_bank_module
from usecase_harness import check, finish

RUN = int(time.time())
FILES = Path(tempfile.mkdtemp(prefix="uc757-cli-"))


def written(name: str, body: dict[str, Any]) -> str:
    """A definition file as a developer keeps it; `opsai` reads JSON and YAML alike."""
    path = FILES / f"{name}.json"
    path.write_text(json.dumps(body))
    return str(path)


def answer(result: tuple[int, Any]) -> dict[str, Any]:
    code, out = result
    if code != 0 or not isinstance(out, dict):
        raise SystemExit(f"FAIL opsai: exit {code} {str(out)[:400]}")
    return out


with bank_stack() as s:
    _, read, write = publish_bank_module(
        s.gw, RUN, approval=True, team=s.who["builder"], security=s.who["security"]
    )
    time.sleep(31)  # agents-service keeps each tenant's tool list for 30 seconds

    confirm = answer(ops_cli("builder", "skills", "apply", written("confirm", confirm_skill(RUN, "cli"))))
    answer(ops_cli("builder", "skills", "publish", str(confirm["id"]), "--note", "use case"))
    freeze_file = written("freeze", freeze_skill(RUN, "cli", read, write, str(confirm["id"])))
    freeze = answer(ops_cli("builder", "skills", "apply", freeze_file))
    live_skill = answer(ops_cli("builder", "skills", "publish", str(freeze["id"]), "--note", "use case"))

    # A write step with no rule check is refused, and the command says which rule it broke.
    body = freeze_skill(RUN, "cli", read, write, str(confirm["id"]))
    bare = {**body, "name": f"Bare freeze cli {RUN}", "steps": [*body["steps"][:2], {"do": "Freeze it.", "use": body["steps"][2]["use"]}]}
    code, said = ops_cli("builder", "skills", "apply", written("bare", bare))
    check("9 opsai is refused a write step with no rule check", code != 0 and "write_needs_rule" in json.dumps(said, default=str), (code, said))

    name = f"Freeze desk cli {RUN}"
    agent_file = written("agent", {"name": name, "role": "Freezes accounts", "brief": brief(read)})
    agent = answer(ops_cli("builder", "agents", "apply", agent_file))
    aid = str(agent["id"])
    before = answer(ops_cli("builder", "agents", "publish-check", aid))
    answer(ops_cli("builder", "agents", "add-reference", aid, "tool", read))
    answer(ops_cli("builder", "agents", "add-reference", aid, "skill", str(freeze["id"])))
    after = answer(ops_cli("builder", "agents", "publish-check", aid))
    asked = answer(ops_cli("builder", "agents", "publish", aid, "--note", "use case"))
    live = answer(ops_cli("builder", "agents", "export", aid))
    check(
        "9 opsai applies and publishes a skill with steps and an agent with a brief, after adding what it mentions",
        live_skill.get("publishedVersion") == 1
        and len(live_skill["content"]["steps"]) == 3
        and bool(((agent.get("brief") or {}).get("sections")))
        and [p["id"] for p in before["problems"]] == [f"tool:{read}"]
        and [(b["code"], b["field"]) for b in before.get("blockers") or []] == [("missing_reference", "brief.howToAnswer")]
        and (after["canRequest"], after["problems"], after.get("blockers")) == (True, [], [])
        # A brief's never rules are reviewed by a second person, so the request waits for one or is live at once.
        and asked.get("status") in ("pending", "approved")
        # The freeze skill and the confirm skill it hands to are both on the agent.
        and len(live.get("skills") or []) == 2,
        (live_skill.get("publishedVersion"), bool((agent.get("brief") or {}).get("sections")), before, after, asked.get("status"), live.get("skills")),
    )

    # 27. The same sections from a file: `apply` takes the brief's `sections`, and `export` prints them as the spec's
    # sections, each with its heading. The prompt they make is checked through the API and the SDK; export prints the
    # spec, not the prompt.
    desk_file = written(
        "sections", {"name": f"Sections desk cli {RUN}", "role": "Freezes accounts", "brief": sections_brief(SECTIONS)}
    )
    code, desk = ops_cli("builder", "agents", "apply", desk_file)
    stored: dict[str, Any] = {}
    if code == 0 and isinstance(desk, dict):
        stored = answer(ops_cli("builder", "agents", "export", str(desk["id"])))
    replied = [(x.get("kind"), x.get("heading"), x.get("text")) for x in (stored.get("brief") or {}).get("sections") or []]
    check(
        "27 opsai applies a brief with Tone and a custom section, and export prints both with their headings",
        code == 0
        and [x for x in replied if x[0] in ("custom", "tone")]
        == [("custom", "Freeze wording", SECTIONS[0]["text"]), ("tone", "Tone", "Calm and plain.")],
        (code, desk if code else replied),
    )

    # 31. The workspace's list from files: `opsai agents sections` prints it, `sections-apply` saves a file as an
    # admin and is refused as a viewer, an agent applied with the added section exports it in its place, and
    # `sections-reset` brings the first list back.
    code, listing = ops_cli("admin", "agents", "sections")
    listing = listing if code == 0 and isinstance(listing, dict) else {}
    list_file = written("section-list", with_compliance(listing))
    applied, _ = ops_cli("admin", "agents", "sections-apply", list_file)
    by_viewer, _ = ops_cli("viewer", "agents", "sections-apply", list_file)
    _, seen = ops_cli("builder", "agents", "sections")
    noted_file = written(
        "compliance",
        {
            "name": f"Compliance desk cli {RUN}",
            "role": "Freezes accounts",
            "brief": sections_brief(compliance_sections(compliance_id(seen))),
        },
    )
    code, noted = ops_cli("builder", "agents", "apply", noted_file)
    stored = answer(ops_cli("builder", "agents", "export", str(noted["id"]))) if code == 0 and isinstance(noted, dict) else {}
    fixed = {"purpose", "goal", "how_to_answer", "hand_off", "examples", "never", "success"}
    names = [(x.get("heading"), x.get("text")) for x in (stored.get("brief") or {}).get("sections") or [] if x.get("kind") not in fixed]
    reset, _ = ops_cli("admin", "agents", "sections-reset")
    _, restored = ops_cli("admin", "agents", "sections")
    check(
        "31 opsai saves the workspace's sections as an admin and is refused as a viewer, and export prints the added section with its name",
        applied == 0
        and by_viewer != 0
        and names == [("Compliance notes", COMPLIANCE_TEXT), ("Voice", "Calm and plain.")]
        and reset == 0
        and bool(listing)
        and restored == listing,
        (applied, by_viewer, names, reset, compliance_id(restored)),
    )
finish()
