"""The storyline draft (scripts/videos/from_storyline.py): one series section of a storylines page becomes a story file,
a chat script stub and a team seed stub, and every step the tool cannot turn into a console page says so with a TODO
line. The routes come from the table in docs/architecture/console-areas.md and the pages under apps/console, and the
draft is read back through the real story reader, so none of those are faked here."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "videos"))
import from_storyline
import story as stories

STORYLINES = """# Ops AI feature video series: storylines

Status: current.

## 2. Automate a claim intake (team: Claims Operations, a fictional insurer)

The job: claim emails arrive all day with a form attached. Small claims should be checked and settled without anyone
retyping the form; large ones must wait for a person.

Seed to write: a "Claim form" document type, a claims mailbox on the local mail server, a policy-wording knowledge
base, and a payout limit that the workflow's condition reads.

1. **Watch the mailbox.** In **Agent Builder -> Channels**, connect the claims mailbox.
2. **Start the workflow.** **Agent Builder -> Workflows -> New workflow**, trigger **Email received** on that mailbox.
3. **Read the form.** Add a document step with the "Claim form" document type; the step pulls claimant, policy number,
   amount and incident date, each with the page it came from.
4. **Check the claim.** Add an agent step that checks the claim against the policy-wording knowledge base.
   **(check)** No use case shows this step citing its sources end to end.
5. **Publish and approve.** **Publish** asks a second person. They decide in **Work -> Human Tasks**; the
   **Governance -> Reviews** page lists the decision afterwards.

Whole-job take: an email in, a claim decided, a person asked only where the rule says.

## 3. Connect a company system once (team: Patient Services, a fictional health network)

The job: agents need records from the scheduling system.

1. **Connect the app.** **Data Gateway -> Connected apps**: IT connects Salesforce for the team and signs in once.

Whole-job take: from a new connection to a governed tool call and its log line.
""".replace("->", chr(0x203A))  # a storylines page joins area and page with U+203A, which ruff refuses in source

SLUG = "automate-a-claim-intake"


def draft(tmp_path: Path, series: str | None = "2") -> int:
    source = tmp_path / "storylines.md"
    source.write_text(STORYLINES)
    argv = [str(source), "--out", str(tmp_path / "out")]
    if series:
        argv += ["--series", series]
    return from_storyline.main(argv)


def written(tmp_path: Path, name: str) -> str:
    return (tmp_path / "out" / name).read_text()


def blocks_of(tmp_path: Path) -> dict[str, list[dict[str, object]]]:
    return yaml.safe_load(written(tmp_path, f"{SLUG}.yaml"))["blocks"]


def test_a_step_naming_no_console_screen_prints_a_todo_and_films_no_page(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert draft(tmp_path) == 0
    todos = [line for line in capsys.readouterr().out.splitlines() if line.startswith("TODO:")]
    assert any(line.startswith('TODO: step 3 "Read the form"') for line in todos)
    assert any(line.startswith('TODO: step 4 "Check the claim"') and "(check)" in line for line in todos)
    step3 = next(steps for name, steps in blocks_of(tmp_path).items() if name.startswith("step-3-"))
    assert [s for s in step3 if "url" in s] == []


def test_an_area_and_page_name_becomes_the_route_the_console_serves(tmp_path: Path) -> None:
    draft(tmp_path)
    blocks = blocks_of(tmp_path)
    urls = {name.split("-")[1]: [s["url"] for s in steps if "url" in s] for name, steps in blocks.items()}
    assert urls["1"] == ["/build/channels"]
    assert urls["2"] == ["/build/workflows"]  # "New workflow" is a button on that page, not a page
    assert urls["5"] == ["/work/tasks", "/govern/reviews"]


def test_the_draft_loads_and_plans_for_every_video_through_the_story_reader(tmp_path: Path) -> None:
    draft(tmp_path)
    loaded = stories.load(tmp_path / "out" / f"{SLUG}.yaml")
    assert [v["n"] for v in loaded["videos"]] == [1, 2, 3, 4, 5, 6]
    plans = [stories.plan(loaded, n) for n in range(1, 7)]
    assert {(p["team"], p["as"]) for p in plans} == {("Claims Operations", "handler")}
    whole_job = [s["url"] for s in plans[5]["film"] if "url" in s]
    assert whole_job == ["/build/channels", "/build/workflows", "/work/tasks", "/govern/reviews"]


def test_the_seed_and_chat_stubs_have_the_shape_the_tools_read(tmp_path: Path) -> None:
    draft(tmp_path)
    seed = json.loads(written(tmp_path, "claims-operations.team.json"))
    assert seed["team"] == {"name": "Claims Operations"}
    assert seed["builder"] in [p["key"] for p in seed["people"]]
    assert [d["name"] for d in seed["documentTypes"]] == ["Claim form"]
    chat = yaml.safe_load(written(tmp_path, f"{SLUG}.chat.yaml"))
    assert chat["turns"] == []  # the section quotes no question, so none is invented


def test_a_file_with_several_series_and_no_series_number_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as refused:
        draft(tmp_path, series=None)
    assert "2" in str(refused.value) and "3" in str(refused.value)
    assert not (tmp_path / "out").exists()


def test_a_draft_never_overwrites_a_file_already_in_the_folder(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    mine = out / f"{SLUG}.yaml"
    mine.write_text("hand written")
    with pytest.raises(SystemExit):
        draft(tmp_path)
    assert mine.read_text() == "hand written"
    assert [p.name for p in out.iterdir()] == [mine.name]
