"""The second copy check, by failure mode: a copy under a new name let through, generated code and test data reported,
code that only looks alike reported, a moved file taken for a new copy, a row added with no review, and a run that
compared nothing passing."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_second_copies as c  # pyright: ignore[reportMissingImports]

PY = '''
async def {name}(db, {arg}: {hint}):
    """{name} says something of its own."""
    {local} = []
    async with db.begin() as tx:
        for row in await tx.execute(select({table}).where({table}.c.id == {arg})):
            if row.state != "closed" and row.amount > LIMIT:
                {local}.append(row.amount)
    return total({local}) if {local} else None
'''
FIRST = PY.format(name="open_amounts", arg="case_id", hint="str", local="amounts", table="cases")
SECOND = PY.format(name="still_due", arg="ref", hint="CaseId", local="found", table="cases")
TSX = """
export function {name}({{ {title}, {done} }}: {{ {title}: string; {done}: () => void }}) {{
  const [{on}, set{on}] = useState(false)
  const {act} = () => {{ set{on}(true); {done}() }}
  return (
    <Card className="p-4">
      <Heading>{{{title}}}</Heading>
      <Button disabled={{{on}}} onClick={{() => {act}()}}>Done</Button>
    </Card>
  )
}}
"""
HOOK = """
export function {name}(id: string) {{
  const qc = useQueryClient()
  return useMutation({{
    mutationFn: (body: Body) => {call}(id, body),
    onSuccess: () => qc.invalidateQueries({{ queryKey: {key} }}),
    onError: (e: Error) => toast.error(e.message),
  }})
}}
"""


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """An empty checkout with an empty list."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / c.LIST).write_text(c.HEADER)
    return tmp_path


def put(tree: Path, path: str, text: str) -> None:
    (tree / path).parent.mkdir(parents=True, exist_ok=True)
    (tree / path).write_text(text)


def run(tree: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> tuple[int, str]:
    code = c.main([*flags], tree)
    return code, capsys.readouterr().out


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (
            ("services/kb-service/src/a.py", FIRST),
            # A folder of a service that shares its name with a folder at the root is read too.
            ("services/files-service/src/plugins/b.py", SECOND),
        ),
        (
            (
                "apps/console/src/components/done-card.tsx",
                TSX.format(name="DoneCard", title="title", done="onClose", on="Sent", act="close"),
            ),
            ("apps/embed/src/finish.tsx", TSX.format(name="Finish", title="head", done="onEnd", on="Off", act="end")),
        ),
    ],
    ids=["two services", "console and embed"],
)
def test_a_copy_under_a_new_name_fails_with_both_places(
    tree: Path, capsys: pytest.CaptureFixture[str], first: tuple[str, str], second: tuple[str, str]
) -> None:
    put(tree, *first)
    assert run(tree, capsys)[0] == 0
    put(tree, *second)
    code, said = run(tree, capsys)
    assert code == 1 and f"{first[0]}:2 " in said and f"{second[0]}:2 " in said, said
    assert "Keep one and use it from the others" in said
    # With the printed rows on the list the same copy passes, so an old one blocks nobody.
    with (tree / c.LIST).open("a") as listed:
        listed.writelines(line.strip() + "\n" for line in said.splitlines() if line.startswith("    "))
    code, said = run(tree, capsys)
    assert code == 0, said


def test_generated_code_and_test_data_are_not_reported(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    put(tree, "services/kb-service/src/a.py", FIRST)
    for path in (
        "sdk/python/src/ops_ai/_generated/models.py",
        "services/kb-service/tests/helpers.py",
        "services/kb-service/tests/fixtures/sample.py",
        "services/kb-service/migrations/versions/0001_first.py",
        "packages/ops_x/src/ops_x/test_data.py",
    ):
        put(tree, path, SECOND)
    put(tree, "packages/ops_x/src/ops_x/schema.py", f'"""Written by a script: do not edit."""\n{SECOND}')
    code, said = run(tree, capsys)
    assert code == 0, said


def test_code_that_only_looks_alike_is_not_a_copy(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    head = "import json\nimport os\nfrom pathlib import Path\nfrom typing import Any, NotRequired, TypedDict\n"
    row = "\n\nclass Row(TypedDict):\n    id: str\n    name: str\n    state: str\n    made_at: str\n    team_id: str\n"
    put(tree, "services/kb-service/src/a.py", head + row + FIRST)
    # The same imports and type, and the same query on another table.
    put(tree, "services/files-service/src/b.py", head + row + SECOND.replace("cases", "files"))
    # Two hooks of one shape, each with its own call and its own list to refresh.
    put(tree, "apps/console/src/hooks/a.ts", HOOK.format(name="useSaveAgent", call="saveAgent", key="agentKey"))
    put(tree, "apps/console/src/hooks/b.ts", HOOK.format(name="useSaveTool", call="saveTool", key="toolKey"))
    code, said = run(tree, capsys)
    assert code == 0, said


def test_a_moved_file_is_no_new_copy_and_a_copy_that_is_gone_leaves_the_list(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    put(tree, "services/kb-service/src/a.py", FIRST)
    put(tree, "services/files-service/src/b.py", SECOND)
    (tree / c.LIST).unlink()
    assert run(tree, capsys, "--seed")[0] == 0
    listed = (tree / c.LIST).read_text()
    (tree / c.LIST).write_text(listed.replace("\n\nservices", "\n\n# The reason.\nservices"))

    (tree / "services/kb-service/src/a.py").rename(tree / "services/kb-service/src/moved.py")
    code, said = run(tree, capsys)
    assert code == 1 and "0 new copies" in said and "a.py open_amounts is now services/kb-service/src/moved.py" in said
    assert run(tree, capsys, "--update")[0] == 0 and run(tree, capsys)[0] == 0
    now = (tree / c.LIST).read_text()
    assert "moved.py open_amounts" in now and "a.py open_amounts" not in now and "# The reason." in now, now

    (tree / "services/files-service/src/b.py").unlink()
    code, said = run(tree, capsys)
    assert code == 1 and "0 new copies" in said and said.count("no copy any more") == 2, said
    assert run(tree, capsys, "--update")[0] == 0 and run(tree, capsys)[0] == 0
    assert (tree / c.LIST).read_text() == c.HEADER, "a code's reason goes with its last row"


def test_update_never_lists_a_new_copy(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    put(tree, "services/kb-service/src/a.py", FIRST)
    put(tree, "services/files-service/src/b.py", SECOND)
    assert run(tree, capsys, "--update")[0] == 1
    assert (tree / c.LIST).read_text() == c.HEADER


def test_a_commit_that_adds_a_row_needs_a_review_and_a_moved_file_does_not(
    tree: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    for name in [n for n in os.environ if n.startswith("GIT_")]:  # a hook's own repository
        monkeypatch.delenv(name)
    monkeypatch.delenv("OPS_STANDARDS_BASE", raising=False)
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "required")

    def commit(*places: str) -> str:
        (tree / c.LIST).write_text(c.HEADER + "\n" + "".join(f"{p} read\n" for p in places))
        for args in (
            ("add", "scripts", "apps"),
            ("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "list"),
        ):
            subprocess.run(["git", *args], cwd=tree, check=True)
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tree, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    subprocess.run(["git", "init", "-q"], cwd=tree, check=True)
    put(tree, "apps/a.ts", "one\ntwo\nthree\n")
    began = commit("apps/a.ts", "apps/b.ts")
    (tree / "apps/a.ts").rename(tree / "apps/moved.ts")
    commit("apps/moved.ts", "apps/b.ts")
    assert c.main(["--commits"], tree, began) == 0, capsys.readouterr().out
    # The same function name in a file that did not move is another copy, though an old row left with it.
    commit("apps/moved.ts", "apps/other.ts")
    capsys.readouterr()
    assert c.main(["--commits"], tree, began) == 1
    said = capsys.readouterr().out
    assert "apps/other.ts read" in said and "moved" not in said, said
    shallow = tmp_path_factory.mktemp("shallow") / "clone"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{tree}", str(shallow)], check=True)
    assert c.main(["--commits"], shallow, began) == 1
    assert "shallow" in capsys.readouterr().out


def test_a_run_that_compared_nothing_fails_and_says_why(
    tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, said = run(tree, capsys)
    assert code == 1 and "nothing was compared" in said, said
    put(tree, "services/kb-service/src/a.py", FIRST)
    (tree / c.LIST).write_text(f"{c.HEADER}<<<<<<< HEAD\n")
    code, said = run(tree, capsys)
    assert code == 1 and f"{c.LIST}:4 is not a" in said, said
    (tree / c.LIST).write_text(c.HEADER)
    for path, text in (("services/kb-service/src/b.py", "def half(:\n"), ("apps/console/src/b.ts", "const half = {")):
        put(tree, path, text)
        code, said = run(tree, capsys)
        assert code == 1 and f"{path} cannot be read" in said, said
        (tree / path).unlink()
    # A checkout without its node packages cannot read TypeScript.
    put(tree, "apps/console/src/a.ts", "export const one = 1\n")
    put(tree, "scripts/second_copies.mjs", c.READER.read_text())
    monkeypatch.setattr(c, "READER", tree / "scripts/second_copies.mjs")
    code, said = run(tree, capsys)
    assert code == 1 and "pnpm install" in said, said
