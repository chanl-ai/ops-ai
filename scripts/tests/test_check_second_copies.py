"""The second copy check, by failure mode: a copy under a new name let through, generated code and test data reported,
code that only looks alike reported, a change of a listed block that stops somebody who added no copy or lets a new one
through, a row added with no reason or no review, and a run that compared nothing passing."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import textwrap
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
WALK = """
def {0}(node, {1}):
    {2} = [node.name] if node.name in {1} else []
    for child in node.children:
        {2}.extend({0}(child, {1}))
    return {2}
"""
WINDOW = """
export function {0}({{ {1}, {2} }}: Props) {{
  const {{ data }} = useAgents({1})
  return <List rows={{data.map((row) => ({{ {3}: row.id, at: {2} }}))}} label="Select an agent" />
}}
"""
WINDOW_AS_CONSTANT = """
export const {0} = ({{ {1}, {2} }}: {{ {1}: string; {2}: Date }}) => {{
  const {{ data: found }} = useAgents({1} as string)
  return (
    <List rows={{found.map((row) => {{ return {{ {3}: row.id, at: {2} }} }})}} label="Select a person" />
  )
}}
"""
MEMBER = """
export const {0} = {{
  async load({1}: string) {{
    const {2} = await this.client.read(`/v1/agents/${{{1}}}`, {{ {2}: true, limit: 5 }})
    return {2}.rows.filter((row) => row.open && row.team === {1})
  }},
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
    for folder in c.READ:
        (tmp_path / folder).mkdir()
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
        (
            ("services/kb-service/src/a.py", WALK.format("names", "wanted", "out")),
            ("packages/ops_x/src/ops_x/b.py", WALK.format("titles", "asked", "found")),
        ),
        (
            ("apps/console/src/a.tsx", WINDOW.format("AgentWindow", "team", "since", "key")),
            ("apps/console/src/b.tsx", WINDOW_AS_CONSTANT.format("PeopleWindow", "group", "from", "key")),
        ),
        (
            ("apps/console/src/a.ts", MEMBER.format("agents", "id", "found")),
            ("sdk/typescript/src/b.ts", MEMBER.format("people", "team", "found")),
        ),
        (
            ("apps/console/src/components/ui/window.tsx", WINDOW.format("AgentWindow", "team", "since", "key")),
            ("apps/console/src/components/agents.tsx", WINDOW.format("PeopleWindow", "group", "from", "key")),
        ),
    ],
    ids=[
        "two services",
        "console and embed",
        "calls itself",
        "a constant for a function",
        "an object's method",
        "the component library and the product",
    ],
)
def test_a_copy_under_a_new_name_fails_with_both_places(
    tree: Path, capsys: pytest.CaptureFixture[str], first: tuple[str, str], second: tuple[str, str]
) -> None:
    put(tree, *first)
    assert run(tree, capsys)[0] == 0
    put(tree, *second)
    code, said = run(tree, capsys)
    assert code == 1 and f"  {first[0]}:" in said and f"  {second[0]}:" in said, said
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
    # The component library's files repeat each other; the product's code beside them is still compared with them.
    for n, folder in enumerate(("ui", "ai-elements")):
        name = f"apps/console/src/components/{folder}/window.tsx"
        put(tree, name, WINDOW.format(f"Window{n}", f"team{n}", f"since{n}", "key"))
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
    # The same words around another address, another SQL statement, and another key in what is sent.
    for n, (address, table, key) in enumerate((("agents", "cases", "name"), ("tools", "files", "label"))):
        call = f'    return self._send("POST", f"/v1/{address}/{{one}}", {{"team": team, "at": at}}, retry=retry)\n'
        query = f'    rows = db.execute(text("SELECT id FROM {table} WHERE id = :id"), {{"id": one}}).all()\n'  # noqa: S608
        rest = "    return [row.id for row in rows if row.id != one and row.id not in seen]\n"
        put(tree, f"packages/ops_x/src/ops_x/{address}.py",
            f"def send(self, one, team, at, retry):\n{call}\n\ndef read(db, one, seen):\n{query}{rest}")  # fmt: skip
        send = f"export async function send{n}({key}: string, team: string, at: Date) {{\n"
        send += f"  const sent = await post(client, {{ {key}, team, at }})\n  return sent.rows.map((r) => r.id)\n}}\n"
        put(tree, f"sdk/typescript/src/{address}.ts", send)
        # The same call to another address of ours, and of somebody else's.
        for m, sent in enumerate((f"/v1/{address}", f"https://{address}.example.test/")):
            call = f'    rows = client.get("{sent}", team=team, limit=5).json()["rows"]\n'
            put(
                tree,
                f"packages/ops_x/src/ops_x/{address}_{m}.py",
                f"def rows{n}{m}(client, one, seen, team):\n{call}{rest}",
            )
        # The same call to another address, in quotes and with a value in it, and another statement.
        statement = f"'SELECT id FROM {table}'"  # noqa: S608
        for m, sent in enumerate(
            (f"'/v1/{address}'", f"`/v1/{address}/${{one}}`", f"'https://{address}.example.test/'", statement)
        ):
            call = f"  const found = await client.read({sent}, {{ team, limit: 5 }})\n"
            read = f"export async function read{n}{m}(client: Client, one: string, team: string) {{\n{call}"
            read += "  return found.rows.filter((row) => row.open && row.id !== one)\n}\n"
            put(tree, f"sdk/typescript/src/read-{address}-{m}.ts", read)
    # Two members that each call the free function of their own name.
    for name in ("delete", "update"):
        body = f"        done = {name}(self.table).where(self.table.c.id == one, self.table.c.team == team)\n"
        body += "        return self.run(done.returning(self.table))\n"
        put(tree, f"packages/ops_x/src/ops_x/{name}.py", f"class Rows:\n    def {name}(self, one, team):\n{body}")
    code, said = run(tree, capsys)
    assert code == 0, said


CODE = """
def {name}(db, one):
    rows = db.read(one).{code}()
    return [row.id for row in rows if row.state and row.id != one and row.amount > 3]
"""
NESTED = """
def {name}(db, one):
    def kept(rows, most):
        rows = [row for row in rows if row.state and row.id != one]
        return [row.id for row in rows if row.amount > most and row.at]
    return kept(db.read(one).nested(), 3)
"""
# A callback written in place, of 28 to 60 nodes, and one above that.
SHORT = "on{name}((row) => {{ if (row.open && row.id !== one) kept.push({{ id: row.id, at: row.at, by: row.by }}) }})\n"
LONG = SHORT.replace(
    "{{ if", "{{ if (row.late) late.push({{ id: row.id, at: row.at, by: row.by, team: row.team }}); if"
)
SCRIPT = """
export function {name}(rows: Row[], one: string) {{
  return rows.filter((row) => row.open && row.id !== one).map((row) => ({{ id: row.id, at: row.at, by: row.by }}))
}}
"""
SMALL = "export const {name} = () => 1\n"
TINY = "def {name}(db):\n    return db\n"
WRITTEN = {"nested": NESTED, "short": SHORT, "long": LONG, "tiny": TINY, "script": SCRIPT, "small": SMALL}


def row(place: str) -> str:
    """`a:f` as the list writes it: the function f in the file a; a name with a dot is the whole name of the file."""
    file, name = place.split(":")
    return f"services/kb-service/src/{file if '.' in file else f'{file}.py'} {name}"


def write(tree: Path, places: str) -> None:
    """The files of `a:f=x b:g=x`: the function f with the code x in a, the function g with the same code in b. `a:=` is
    a file with no function in it, and a file that is not named is deleted."""
    folder = tree / "services/kb-service/src"
    for old in folder.glob("*.*"):
        old.unlink()
    put(tree, "services/kb-service/src/other.py", "")
    for place in places.split():
        where, code = place.split("=")
        file, name = where.split(":")
        with (folder / (file if "." in file else f"{file}.py")).open("a") as out:
            owner, _, own = name.rpartition(".")
            text = WRITTEN.get(code, CODE).format(name=own, code=code) if name else ""
            out.write(f"class {owner}:\n{textwrap.indent(text, '    ')}" if owner else text)


def listing(blocks: str) -> str:
    """The list for `a:f b:g / c:h d:h`, each block with its number as its reason."""
    parts = [b.split() for b in blocks.split("/")] if blocks else []
    return c.HEADER + "".join(f"\n# Reason {b[0]}\n" + "".join(f"{row(p)}\n" for p in b[1:]) for b in parts)


# What the list holds, the code now, the exit code, what is said, and the list after `--update`.
CHANGES = {
    "nothing changed": ("1 a:f b:g", "a:f=x b:g=x", 0, "", "1 a:f b:g"),
    "all edited alike": ("1 a:f b:g", "a:f=y b:g=y", 0, "", "1 a:f b:g"),
    "one of three deleted": ("1 a:f b:g c:h", "a:f=x b:g=x", 0, "gone c:h", "1 a:f b:g"),
    "one of three edited": ("1 a:f b:g c:h", "a:f=x b:g=x c:h=y", 0, "gone c:h", "1 a:f b:g"),
    "one of two deleted": ("1 a:f b:g", "a:f=x b:=", 0, "gone a:f, gone b:g", ""),
    "two of four deleted": ("1 a:f b:g c:h d:i", "a:f=x b:g=x", 0, "gone c:h, gone d:i", "1 a:f b:g"),
    "two of three deleted": ("1 a:f b:g c:h", "a:f=x", 0, "gone a:f, gone b:g, gone c:h", ""),
    "all edited apart": ("1 a:f b:g", "a:f=y b:g=z", 0, "gone a:f, gone b:g", ""),
    "two branches each dropped one": ("1 a:f", "a:f=x b:= c:=", 0, "gone a:f", ""),
    "two branches each dropped one and a new pair": (
        "1 b:g", "a:= b:g=x c:h=y d:i=y", 1,
        "gone b:g, new c:h, new d:i", "",
    ),
    "one of two equal rows": ("1 a:f a:f b:g", "a:f=x b:g=x", 0, "gone a:f", "1 a:f b:g"),
    "file moved": ("1 a:f b:g", "m:f=x b:g=x", 0, "moved a:f m:f", "1 m:f b:g"),
    "both files moved": ("1 a:f b:g", "m:f=x n:g=x", 0, "moved a:f m:f, moved b:g n:g", "1 m:f n:g"),
    "equal rows moved": ("1 a:f a:f b:g", "m:f=x m:f=x b:g=x", 0, "moved a:f m:f, moved a:f m:f", "1 m:f m:f b:g"),
    "a file of two blocks moved": (
        "1 a:f b:g / 2 a:h c:i", "m:f=x m:h=y b:g=x c:i=y", 0,
        "moved a:f m:f, moved a:h m:h", "1 m:f b:g / 2 m:h c:i",
    ),
    "all of two blocks with one function name moved": (
        "1 a:f b:f / 2 c:f d:f", "m:f=x n:f=x o:f=y p:f=y", 0,
        "moved a:f m:f, moved b:f n:f, moved c:f o:f, moved d:f p:f", "1 m:f n:f / 2 o:f p:f",
    ),
    "one moved and one dropped": ("1 a:f b:g c:h", "m:f=x b:g=x", 0, "moved a:f m:f, gone c:h", "1 m:f b:g"),
    "moved and edited": ("1 a:f b:g", "m:f=y b:g=x", 0, "gone a:f, gone b:g", ""),
    "moved to another file, the old one stays": (
        "1 a:f b:g c:h", "a:= m:f=x b:g=x c:h=x", 1,
        "gone a:f, new m:f", "1 b:g c:h",
    ),
    "renamed": ("1 a:f b:g", "a:k=x b:g=x", 0, "named a:f a:k", "1 a:k b:g"),
    "moved into a class": ("1 a:f b:g", "a:K.f=x b:g=x", 0, "named a:f a:K.f", "1 a:K.f b:g"),
    "all moved into classes": (
        "1 a:f b:g", "a:K.f=x b:L.g=x", 0,
        "named a:f a:K.f, named b:g b:L.g", "1 a:K.f b:L.g",
    ),
    "moved into a class, with a new copy in it": (
        "1 a:f b:g", "a:K.f=x a:K.h=x b:g=x", 1,
        "named a:f a:K.f, new a:K.h", "1 a:K.f b:g",
    ),
    "moved into a class of another file, the old one stays": (
        "1 a:f b:g", "a:= m:K.f=x b:g=x", 1,
        "gone a:f, new m:K.f", "1 b:g",
    ),
    "all renamed": ("1 a:f b:g", "a:k=x b:l=x", 0, "named a:f a:k, named b:g b:l", "1 a:k b:l"),
    "all renamed in one file": ("1 a:f a:g", "a:k=x a:l=x", 0, "named a:f a:k, named a:g a:l", "1 a:k a:l"),
    "all renamed, with a new copy": (
        "1 a:f b:g", "a:k=x b:l=x c:m=x", 1,
        "named a:f a:k, named b:g b:l, new c:m", "1 a:k b:l",
    ),
    "one renamed, one written elsewhere under a new name": (
        "1 a:f b:g", "m:k=x b:l=x", 1,
        "gone a:f, named b:g b:l, new m:k", "1 b:l",
    ),
    "edited, with a new copy beside it": ("1 a:f b:g", "a:f=y a:k=x b:g=x", 1, "gone a:f, new a:k", "1 b:g"),
    "cut short, with a new copy beside it": ("1 a:f b:g", "a:f=tiny a:k=x b:g=x", 1, "gone a:f, new a:k", "1 b:g"),
    "cut short in a script, with a new copy beside it": (
        "1 a.ts:A b.ts:B", "a.ts:A=small a.ts:K=script b.ts:B=script", 1,
        "gone a.ts:A, new a.ts:K", "1 b.ts:B",
    ),
    "one class edited, another with a new copy": (
        "1 a:K.f b:g", "a:K.f=y a:L.f=x b:g=x", 1,
        "gone a:K.f, new a:L.f", "1 b:g",
    ),
    "moved and renamed": ("1 a:f b:g", "m:k=x b:g=x", 1, "named a:f m:k", "1 m:k b:g"),
    "third copy": ("1 a:f b:g", "a:f=x b:g=x c:h=x", 1, "new c:h", "1 a:f b:g"),
    "third copy of a listed name": ("1 a:f b:g", "a:f=x a:f=x b:g=x", 1, "new a:f", "1 a:f b:g"),
    "moved with a new copy in it": ("1 a:f b:g", "m:f=x m:k=x b:g=x", 1, "moved a:f m:f, new m:k", "1 m:f b:g"),
    "moved with a new copy of the same name": (
        "1 a:f b:g", "m:f=x m:f=x b:g=x", 1,
        "moved a:f m:f, new m:f", "1 m:f b:g",
    ),
    "moved with a new copy elsewhere": ("1 a:f b:g", "m:f=x b:g=x c:h=x", 1, "moved a:f m:f, new c:h", "1 m:f b:g"),
    "moved with an unlisted code in it": (
        "1 a:f b:g", "m:f=x b:g=x m:k=y c:h=y", 1,
        "moved a:f m:f, new c:h, new m:k", "1 m:f b:g",
    ),
    "one deleted, one written elsewhere": (
        "1 a:f b:g c:h", "a:= b:g=x c:h=x d:i=x", 1,
        "gone a:f, new d:i", "1 b:g c:h",
    ),
    "split into two codes": ("1 a:f b:g c:h d:i", "a:f=x b:g=x c:h=y d:i=y", 0, "", "1 a:f b:g c:h d:i"),
    "one place joins another block": (
        "1 a:f b:g / 2 c:h d:i e:j", "a:f=y b:g=x c:h=y d:i=y e:j=y", 1,
        "gone a:f, gone b:g, new a:f", "2 c:h d:i e:j",
    ),
    "two blocks become one": (
        "1 a:f b:g / 2 c:h d:i e:j", "a:f=y b:g=y c:h=y d:i=y e:j=y", 1,
        "gone a:f, gone b:g, new a:f, new b:g", "2 c:h d:i e:j",
    ),
    "one row in two blocks": ("1 a:f b:g / 2 a:f c:h", "a:f=x a:f=y b:g=x c:h=y", 0, "", "1 a:f b:g / 2 a:f c:h"),
    "one block of a shared row is gone": (
        "1 a:f b:g / 2 a:f c:h", "a:f=y c:h=y b:=", 0,
        "gone a:f, gone b:g", "2 a:f c:h",
    ),
    "a function inside a listed one": ("1 a:f b:g", "a:f=nested b:g=nested", 0, "", "1 a:f b:g"),
    "short and long callbacks in place": (
        "", "a.ts:A=short b.ts:B=short c.ts:C=long d.ts:D=long", 1, "new c.ts:(unnamed), new d.ts:(unnamed)", "",
    ),
}  # fmt: skip


@pytest.mark.parametrize("change", CHANGES)
def test_a_listed_block_changes(tree: Path, capsys: pytest.CaptureFixture[str], change: str) -> None:
    """Nobody is stopped when no copy was added; a new copy stops, and `--update` lists none."""
    listed, now, code, said, left = CHANGES[change]
    write(tree, now)
    (tree / c.LIST).write_text(listing(listed))
    got, out = run(tree, capsys)
    lines = out.splitlines()
    heard = [f"gone {n.partition(' is no copy')[0]}" for n in lines if "is no copy of its block's code any more" in n]
    for old, new in re.findall(r"^(\S+ \S+) is now (\S+ \S+);", out, re.MULTILINE):
        heard.append(f"{'moved' if old.split()[1] == new.split()[1] else 'named'} {old} {new}")
    heard += [f"new {path} {name}" for path, name in re.findall(r"^  (\S+):\d+ `(\S+)`$", out, re.MULTILINE)]
    wanted = [" ".join([kind, *map(row, places)]) for kind, *places in (w.split() for w in said.split(", ") if w)]
    assert (got, sorted(heard)) == (code, sorted(wanted)), out
    assert ("--update" in out) == any(kind in said.split() for kind in ("gone", "moved", "named")), out
    # Lowered once, the list says no more than what is new, and a second time changes nothing.
    assert run(tree, capsys, "--update")[0] == ("new" in said), out
    assert (tree / c.LIST).read_text() == listing(left)
    got, out = run(tree, capsys, "--update")
    assert got == ("new" in said) and (tree / c.LIST).read_text() == listing(left), out


@pytest.fixture
def repo(tree: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The checkout as a repository, judged as a pull request that has no review."""
    for name in [n for n in os.environ if n.startswith("GIT_")]:  # a hook's own repository
        monkeypatch.delenv(name)
    monkeypatch.delenv("OPS_STANDARDS_BASE", raising=False)
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "required")
    git(tree, "init", "-q", "-b", "develop")
    return tree


def git(repo: Path, *args: str) -> str:
    named = ("-c", "user.name=t", "-c", "user.email=t@t")
    return subprocess.run(["git", *named, *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, *places: str, name: str = "read", reason: str = "") -> str:
    """Commits the files as they are, with a list of these places."""
    (repo / c.LIST).write_text(f"{c.HEADER}\n{reason}" + "".join(f"{p} {name}\n" for p in places))
    git(repo, "add", "scripts", "apps")
    git(repo, "commit", "-qm", "list")
    return git(repo, "rev-parse", "HEAD")


def test_a_commit_that_adds_a_row_needs_a_review_and_a_moved_file_does_not(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    put(repo, "apps/a.ts", "one\ntwo\nthree\n")
    began = commit(repo, "apps/a.ts", "apps/b.ts")
    (repo / "apps/a.ts").rename(repo / "apps/moved.ts")
    commit(repo, "apps/moved.ts", "apps/b.ts")
    assert c.main(["--commits"], repo, began) == 0, capsys.readouterr().out
    # A file that moves again, and one that comes back.
    (repo / "apps/moved.ts").rename(repo / "apps/übrig.ts")
    commit(repo, "apps/übrig.ts", "apps/b.ts")
    assert c.main(["--commits"], repo, began) == 0, capsys.readouterr().out
    (repo / "apps/übrig.ts").rename(repo / "apps/a.ts")
    commit(repo, "apps/a.ts", "apps/b.ts")
    assert c.main(["--commits"], repo, began) == 0, capsys.readouterr().out
    # A row is added with no reason: a review does not help, and the list's own header or an empty line is no reason.
    capsys.readouterr()
    for reason in ("", "#\n", c.HEADER.splitlines()[-1] + "\n"):
        commit(repo, "apps/a.ts", "apps/b.ts", "apps/other.ts", reason=reason)
        for review in ("approved", "deferred", "required"):
            monkeypatch.setenv("OPS_STANDARDS_REVIEW", review)
            assert c.main(["--commits"], repo, began) == 1
            said = capsys.readouterr().out
            assert "apps/other.ts read has no reason" in said and "a.ts read has no" not in said, said
    # The reason comes in a later commit, and the review decides again.
    commit(repo, "apps/a.ts", "apps/b.ts", "apps/other.ts", reason="# Why it stays.\n")
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "approved")
    assert c.main(["--commits"], repo, began) == 0, capsys.readouterr().out
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "required")
    capsys.readouterr()
    # The same function name in a file that did not move is another copy, though an old row left with it.
    commit(repo, "apps/a.ts", "apps/other.ts", reason="# Why it stays.\n")
    assert c.main(["--commits"], repo, began) == 1
    said = capsys.readouterr().out
    assert "apps/other.ts read" in said and "moved" not in said, said
    # Another copy in a listed file is a new row as well, though the file has as many as before.
    commit(repo, "apps/a.ts", "apps/b.ts", name="write", reason="# Why it stays.\n")
    assert c.main(["--commits"], repo, began) == 1
    assert "apps/a.ts write" in capsys.readouterr().out
    shallow = tmp_path_factory.mktemp("shallow") / "clone"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)], check=True)
    assert c.main(["--commits"], shallow, began) == 1
    assert "shallow" in capsys.readouterr().out


def test_a_first_row_put_back_needs_no_new_reason_and_any_other_does(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    put(repo, "apps/a.ts", "one\ntwo\nthree\n")
    began = commit(repo, "apps/a.ts", "apps/b.ts")
    base = land(repo, "apps/c.ts", "apps/d.ts")
    monkeypatch.setenv("OPS_STANDARDS_BASE", base)
    git(repo, "checkout", "-qb", "back")
    # A plain revert brings the rows as they stood, with no reason; it is a rise, so the review still decides.
    git(repo, "revert", "--no-edit", "-m", "1", base)
    for review, code in (("approved", 0), ("required", 1)):
        monkeypatch.setenv("OPS_STANDARDS_REVIEW", review)
        assert c.main(["--commits"], repo, began) == code
        said = capsys.readouterr().out
        assert "has no reason" not in said, said
    # One row more than the first list had of it, and a row the first list never had.
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "approved")
    for places, named in ((("apps/a.ts", "apps/a.ts", "apps/b.ts"), "a"), (("apps/a.ts", "apps/e.ts"), "e")):
        commit(repo, *places)
        assert c.main(["--commits"], repo, began) == 1
        said = capsys.readouterr().out
        assert f"apps/{named}.ts read has no reason" in said and said.count("has no reason") == 1, said
    # A second row of one that never left the list is not put back either, though the first one has its reason since.
    monkeypatch.setenv("OPS_STANDARDS_BASE", commit(repo, "apps/a.ts", "apps/b.ts", reason="# Why it stays.\n"))
    (repo / c.LIST).write_text((repo / c.LIST).read_text() + "\napps/a.ts read\n")
    git(repo, "commit", "-qam", "again")
    assert c.main(["--commits"], repo, began) == 1 and "a.ts read has no reason" in capsys.readouterr().out


def test_a_row_put_back_without_the_reason_it_had_needs_one(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    began = commit(repo, "apps/a.ts", "apps/b.ts")
    commit(repo, "apps/a.ts", "apps/b.ts", "apps/e.ts", reason="# Why it stays.\n")
    monkeypatch.setenv("OPS_STANDARDS_BASE", commit(repo, "apps/a.ts", "apps/b.ts"))
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "approved")
    commit(repo, "apps/a.ts", "apps/b.ts", "apps/e.ts")
    assert c.main(["--commits"], repo, began) == 1
    said = capsys.readouterr().out
    assert "apps/e.ts read has no reason" in said and said.count("has no reason") == 1, said


def test_a_row_put_back_after_the_list_followed_its_file_needs_no_new_reason(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    put(repo, "apps/a.ts", "one\ntwo\nthree\n")
    began = commit(repo, "apps/a.ts", "apps/b.ts")
    move(repo, "a", "m")
    land(repo, "apps/m.ts", "apps/b.ts")
    base = land(repo, "apps/c.ts", "apps/d.ts")
    monkeypatch.setenv("OPS_STANDARDS_BASE", base)
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "approved")
    git(repo, "revert", "--no-edit", "-m", "1", base)
    assert c.main(["--commits"], repo, began) == 0, capsys.readouterr().out


def test_a_history_that_cannot_be_read_is_told_from_one_that_is_not_there(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    # The export of one commit has nothing to read, says so and passes.
    commit(repo, "apps/a.ts")
    assert c.main(["--commits"], repo, "0" * 40) == 0
    assert "NOT CHECKED: this checkout holds one commit" in capsys.readouterr().out
    # With a history that lacks the commit it fails.
    commit(repo, "apps/a.ts", "apps/b.ts")
    assert c.main(["--commits"], repo, "0" * 40) == 1
    assert "its history was rewritten" in capsys.readouterr().out
    # A folder outside any repository is told apart from both.
    bare = tmp_path_factory.mktemp("folder")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(bare.parent))
    assert c.main(["--commits"], bare, "0" * 40) == 1
    said = capsys.readouterr().out
    assert "NOT CHECKED" in said and "not a git repository" in said and "rewritten" not in said, said


def land(repo: Path, *places: str) -> str:
    """One pull request, merged: the files as they are, with a list of these places."""
    git(repo, "checkout", "-qb", "change")
    commit(repo, *places)
    git(repo, "checkout", "-q", "develop")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge", "change")
    git(repo, "branch", "-qd", "change")
    return git(repo, "rev-parse", "HEAD")


def move(repo: Path, old: str, new: str) -> None:
    (repo / f"apps/{old}.ts").rename(repo / f"apps/{new}.ts")


@pytest.fixture
def moved(repo: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The commit the list began at. Since then `a` moved to `m` and on to `n` in two pull requests that left the list
    as it was, and a third pull request starts here."""
    put(repo, "apps/a.ts", "one\ntwo\nthree\n")
    began = commit(repo, "apps/a.ts", "apps/b.ts")
    for old, new in (("a", "m"), ("m", "n")):
        move(repo, old, new)
        monkeypatch.setenv("OPS_STANDARDS_BASE", land(repo, "apps/a.ts", "apps/b.ts"))
    return began


def test_a_list_updated_after_the_move_has_landed_needs_no_review(
    repo: Path, moved: str, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    base = os.environ["OPS_STANDARDS_BASE"]
    # The same pull request may put a new file at the old path once the list has followed.
    git(repo, "checkout", "-qb", "both")
    commit(repo, "apps/n.ts", "apps/b.ts")
    put(repo, "apps/a.ts", "export * from './n'\n")
    commit(repo, "apps/n.ts", "apps/b.ts", reason="# Why.\n")
    assert c.main(["--commits"], repo, moved) == 0, capsys.readouterr().out
    git(repo, "checkout", "-q", "develop")
    updated = land(repo, "apps/n.ts", "apps/b.ts")
    assert c.main(["--commits"], repo, moved) == 0, capsys.readouterr().out
    # Another pull request from the same base follows the file too and drops a row, and lands after the first.
    git(repo, "checkout", "-qb", "second", base)
    commit(repo, "apps/n.ts")
    git(repo, "merge", "-q", "-X", "ours", "-m", "merge", "develop")
    monkeypatch.setenv("OPS_STANDARDS_BASE", updated)
    assert c.main(["--commits"], repo, moved) == 0, capsys.readouterr().out
    monkeypatch.setenv("OPS_STANDARDS_BASE", base)
    git(repo, "checkout", "-q", "develop")
    # A clone that holds only a part of the history says so, however much of it is cut.
    for depth in range(1, 9):
        shallow = tmp_path_factory.mktemp("shallow") / "clone"
        git(repo, "clone", "-q", "--depth", str(depth), "--single-branch", f"file://{repo}", str(shallow))
        whole = git(shallow, "rev-parse", "--is-shallow-repository") == "false"
        capsys.readouterr()
        code = c.main(["--commits"], shallow, moved)
        said = capsys.readouterr().out
        assert code == 0 or ("NOT CHECKED" in said and "--unshallow" in said), (depth, said)
        assert not (whole and code), (depth, said)


def test_a_new_file_where_a_moved_one_stood_stops_nobody(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    put(repo, "apps/a.ts", "one\ntwo\nthree\n")
    began = commit(repo, "apps/a.ts", "apps/b.ts")
    # One pull request moves the file, with its list, and leaves a file at the old path that hands on to the new one.
    for old, new in (("a", "m"), ("m", "n")):
        move(repo, old, new)
        commit(repo, f"apps/{new}.ts", "apps/b.ts")
        put(repo, f"apps/{old}.ts", f"export * from './{new}'\n")
        commit(repo, f"apps/{new}.ts", "apps/b.ts", reason=f"# {new}\n")
    monkeypatch.setenv("OPS_STANDARDS_BASE", began)
    assert c.main(["--commits"], repo, began) == 0, capsys.readouterr().out
    # Once that has landed, a run that reads from the list's beginning has nothing to say either.
    monkeypatch.delenv("OPS_STANDARDS_BASE")
    monkeypatch.setenv("OPS_STANDARDS_REVIEW", "deferred")
    assert c.main(["--commits"], repo, began) == 0
    assert "no baseline rise" in capsys.readouterr().out


# What happened before the pull request, the list it starts from, and the row it writes instead of the first one.
ADDED = {
    "at the path a listed file left": ("+a", ("n", "b"), "a"),
    "at that path, the file as new as the row": ("list", ("n", "b"), "a"),
    "at a path on the way": ("+m", ("n", "b"), "m"),
    "at a path a file left and came back from": ("n>a +n", ("a", "b"), "n"),
    "in the moved file, taken from the new one at its old path": ("+a", ("a", "b"), "n"),
    "at the path of a moved file that was deleted": ("-n +n", ("a", "b"), "n"),
}  # fmt: skip


@pytest.mark.parametrize("where", ADDED)
def test_a_row_that_no_move_explains_needs_its_reason(
    repo: Path, moved: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], where: str
) -> None:
    happened, listed, written = ADDED[where]
    for step in happened.split():
        if ">" in step:
            move(repo, *step.split(">"))
        elif step[0] == "-":
            (repo / f"apps/{step[1:]}.ts").unlink()
        elif step[0] == "+":
            put(repo, f"apps/{step[1:]}.ts", f"another {step}\n")
        monkeypatch.setenv("OPS_STANDARDS_BASE", land(repo, *(f"apps/{p}.ts" for p in listed)))
    if not (repo / f"apps/{written}.ts").exists():
        put(repo, f"apps/{written}.ts", "another\n")
    commit(repo, f"apps/{written}.ts", "apps/b.ts")
    assert c.main(["--commits"], repo, moved) == 1
    said = capsys.readouterr().out
    assert f"apps/{written}.ts read has no reason" in said and "awaiting maintainer review" in said, said


def test_a_run_that_compared_nothing_fails_and_says_why(
    tree: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, said = run(tree, capsys)
    assert code == 1 and "nothing was compared" in said, said
    put(tree, "services/kb-service/src/a.py", FIRST)
    (tree / "sdk").rmdir()
    for flags in ((), ("--update",)):
        code, said = run(tree, capsys, *flags)
        assert code == 1 and "NOT CHECKED" in said and "sdk" in said, said
    (tree / "sdk").mkdir()
    (tree / c.LIST).write_text(f"{c.HEADER}<<<<<<< HEAD\n")
    code, said = run(tree, capsys)
    assert code == 1 and f"{c.LIST}:4 is not a" in said, said
    # A list that is not there would let every copy through.
    (tree / c.LIST).unlink()
    code, said = run(tree, capsys)
    assert code == 1 and "NOT CHECKED" in said and f"{c.LIST} is missing" in said, said
    (tree / c.LIST).write_text(c.HEADER)
    for path, text in (("services/kb-service/src/b.py", "def half(:\n"), ("apps/console/src/b.ts", "const half = {")):
        put(tree, path, text)
        code, said = run(tree, capsys)
        assert code == 1 and f"{path} cannot be read" in said, said
        (tree / path).unlink()
    (tree / "services/kb-service/src/.#b.py").symlink_to("nobody@here")  # an editor's lock file
    assert run(tree, capsys)[0] == 0
    # A checkout without its node packages cannot read TypeScript.
    put(tree, "apps/console/src/a.ts", "export const one = 1\n")
    put(tree, "scripts/second_copies.mjs", c.READER.read_text())
    monkeypatch.setattr(c, "READER", tree / "scripts/second_copies.mjs")
    code, said = run(tree, capsys)
    assert code == 1 and "pnpm install" in said, said
