"""The sample team's installer: the manifest is checked before anything is made, a second team's ids never meet
the first team's, `--no-levy` leaves the levy story to staging's walk, and the first admin's password is made once."""

from __future__ import annotations

import json
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sample-team"))
import add_lending_tools  # pyright: ignore[reportMissingImports]
import dev_admin
import sample_team


def manifest() -> dict[str, Any]:
    return json.loads(sample_team.MANIFEST.read_text())


def test_the_manifest_has_exactly_the_sections_the_installer_runs() -> None:
    sample_team.check_manifest(manifest())


def test_an_unknown_section_is_refused_before_anything_is_made() -> None:
    with pytest.raises(SystemExit, match="unknown sections \\['chats'\\]"):
        sample_team.check_manifest(manifest() | {"chats": []})


def test_no_levy_leaves_out_every_workflow_the_levy_walk_makes() -> None:
    team = manifest()
    kept = {w["key"] for w in sample_team.team_workflows(team, no_levy=True)}
    assert kept == {"dispute"}, kept


def test_a_named_team_reads_its_own_document_type_and_starts_its_own_workflows() -> None:
    """Workflow and document type ids belong to the first team that makes them, so `--name` prefixes both, and each
    reply workflow names the copies under the same prefix."""
    team = manifest()
    sample_team.prefixed(team, sample_team.prefix_of("Northfield Ops"))
    kinds = {k["id"] for k in team["documentTypes"]}
    assert kinds == {"northfield_ops_legal_notice"}, kinds
    names = {"agent:levy": "ag_levy_northfield"} | sample_team.ids_by_key(team)
    copy = sample_team.definition_of(
        next(w for w in team["workflows"] if w["key"] == "levy_reply_document"), names, None
    )
    params = {n["id"]: n["parameters"] for n in copy["nodes"]}
    assert copy["id"] == "northfield_ops_levy_reply_document"
    assert params["read"]["documentType"]["id"] == "northfield_ops_legal_notice"
    assert params["each"]["workflow"] == "northfield_ops_levy_reply_debtor"
    intake = sample_team.definition_of(next(w for w in team["workflows"] if w["key"] == "levy_mail"), names, "a@b.test")
    starts = [n["parameters"]["workflow"] for n in intake["nodes"] if n["type"] == "ops.action.workflow"]
    assert starts == ["northfield_ops_levy_reply_document"], starts


def test_a_type_id_another_team_holds_is_copied_under_the_team_prefix() -> None:
    created: list[str] = []

    class Taken:
        """documents-service as another team's holder of the id: the create conflicts, the read is 404, a prefixed
        id is this team's."""

        def post(self, *_: object, **kwargs: object) -> httpx.Response:
            body = kwargs.get("json") or {}
            assert isinstance(body, dict)
            created.append(str(body.get("id")))
            if body.get("id") == "legal_notice":
                return httpx.Response(409, json={"success": False})
            return httpx.Response(201, json={"success": True, "data": {"id": body.get("id")}})

        def get(self, *_: object, **__: object) -> httpx.Response:
            return httpx.Response(404, json={"success": False})

    spec = manifest()
    sample_team.FAILED.clear()
    sample_team.ensure_document_types(lambda _service: Taken(), spec)  # pyright: ignore[reportArgumentType]
    assert sample_team.FAILED == []
    assert spec["documentTypes"][0]["id"] == "customer_operations_legal_notice"
    assert created == ["legal_notice", "customer_operations_legal_notice"]
    mapped = next(w for w in spec["workflows"] if w.get("documentTypes"))
    assert "customer_operations_legal_notice" in mapped["documentTypes"].values()


async def _no_database(_env: dict[str, str]) -> None:
    return None


def test_the_first_admins_password_is_made_once_kept_private_and_never_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []

    def bootstrap(_cmd: list[str], *, env: dict[str, str], check: bool) -> subprocess.CompletedProcess[str]:
        seen.append(env["OPS_BOOTSTRAP_ADMIN_PASSWORD"])
        return subprocess.CompletedProcess(_cmd, 0)

    monkeypatch.setattr(dev_admin, "ENV_FILE", tmp_path / "dev-admin.env")
    monkeypatch.setattr(dev_admin, "RUN_DIR", tmp_path)
    monkeypatch.setattr(dev_admin.subprocess, "run", bootstrap)
    monkeypatch.setattr(dev_admin, "keep_seed_name", _no_database)
    assert dev_admin.main() == 0
    assert dev_admin.main() == 0
    assert len(seen) == 2 and seen[0] == seen[1] and len(seen[0]) >= 12
    assert stat.S_IMODE((tmp_path / "dev-admin.env").stat().st_mode) == 0o600
    assert seen[0] not in capsys.readouterr().out


def test_the_bank_secret_is_made_before_the_bank_module() -> None:
    text = (Path(sample_team.__file__)).read_text()
    assert text.index("ensure_fakes(admin, lead") < text.index("ensure_bank_module(builder, admin)")


def test_a_team_secret_is_posted_to_the_tools_api_for_that_team(monkeypatch: pytest.MonkeyPatch) -> None:
    """BANK_API_KEY is created the way a person does: POST /v1/secrets with teamId, by a Security admin."""
    posted: list[tuple[str, Any]] = []

    class Tools:
        def get(self, path: str, **_: object) -> httpx.Response:
            assert "teamId=team_demo" in path
            return httpx.Response(200, json={"success": True, "data": []})

        def post(self, path: str, **kwargs: object) -> httpx.Response:
            posted.append((path, kwargs["json"]))
            return httpx.Response(201, json={"success": True, "data": {"name": "BANK_API_KEY"}})

    class Platform:
        def get(self, path: str, **_: object) -> httpx.Response:
            assert path == "/v1/settings/workspace-teams"
            return httpx.Response(200, json={"success": True, "data": {"securityTeam": "team_security"}})

    class Admin:
        def __init__(self) -> None:
            self.urls = {"platform": "http://platform", "tools": "http://tools"}
            self.email, self.password = "admin@example.com", "x"

        def __call__(self, service: str) -> object:
            return {"platform": Platform(), "tools": Tools()}[service]

    def fake_sign_in(_urls: object, _email: str, _password: str, team: str | None = None) -> Admin:
        assert team == "team_security"
        return Admin()

    monkeypatch.setattr(sample_team, "sign_in", fake_sign_in)
    sample_team.FAILED.clear()
    sample_team.ensure_team_secret(Admin(), "team_demo", "BANK_API_KEY", "dev-bank-key")  # pyright: ignore[reportArgumentType]
    assert posted == [("/v1/secrets", {"name": "BANK_API_KEY", "value": "dev-bank-key", "teamId": "team_demo"})]
    assert sample_team.FAILED == []


def test_a_team_secret_past_the_first_page_is_found_and_not_made_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """The secrets list answers one page. A team with more secrets than a page holds still has its own found, by
    name, so the installer does not post a secret that is already there."""
    posted: list[str] = []
    others = [{"name": f"OTHER_KEY_{n:02}"} for n in range(20)]

    class Tools:
        def get(self, path: str, **kwargs: object) -> httpx.Response:
            asked = httpx.URL(path).params.merge(kwargs.get("params"))  # pyright: ignore[reportArgumentType]
            rows = [{"name": "BANK_API_KEY"}] if asked.get("search") == "BANK_API_KEY" else others
            page = {
                "page": 1,
                "pageSize": 20,
                "total": 21,
                "totalPages": 2,
                "hasNext": len(rows) == 20,
                "hasPrev": False,
            }
            return httpx.Response(200, json={"success": True, "data": {"data": rows, "pagination": page}})

        def post(self, path: str, **_: object) -> httpx.Response:
            posted.append(path)
            return httpx.Response(201, json={"success": True, "data": {"name": "BANK_API_KEY"}})

    class Platform:
        def get(self, _path: str, **_: object) -> httpx.Response:
            return httpx.Response(200, json={"success": True, "data": {"securityTeam": "team_security"}})

    class Admin:
        def __init__(self) -> None:
            self.urls = {"platform": "http://platform", "tools": "http://tools"}
            self.email, self.password = "admin@example.com", "x"

        def __call__(self, service: str) -> object:
            return {"platform": Platform(), "tools": Tools()}[service]

    monkeypatch.setattr(sample_team, "sign_in", lambda *_a, **_k: Admin())  # pyright: ignore[reportUnknownLambdaType]
    sample_team.ensure_team_secret(Admin(), "team_demo", "BANK_API_KEY", "dev-bank-key")  # pyright: ignore[reportArgumentType]
    assert posted == []


def test_a_member_named_by_address_alone_joins_with_a_readable_name(monkeypatch: pytest.MonkeyPatch) -> None:
    joined: list[str] = []

    def platform(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/invite"):
            return httpx.Response(200, json={"data": {"invites": [{"token": "t1"}]}})
        return httpx.Response(200, json={"data": []})

    def accept(_url: str, *, json: dict[str, Any], **_: object) -> httpx.Response:
        joined.append(json["name"])
        return httpx.Response(200, json={"data": {}})

    client = httpx.Client(base_url="http://platform.test", transport=httpx.MockTransport(platform))
    monkeypatch.setattr(sample_team.Session, "__call__", lambda *_: client)  # pyright: ignore[reportUnknownLambdaType]
    monkeypatch.setattr(sample_team.httpx, "post", accept)
    admin = sample_team.Session({"platform": "http://platform.test"}, "token", "admin@bank.test")
    sample_team.ensure_members(admin, "team_1", [("noor.haddad@bank.test", "viewer")], "not-used")
    assert joined == ["Noor Haddad"]


def test_a_changed_function_is_published_again_and_an_unchanged_one_is_left() -> None:
    """A second run kept the function a team got first, so an edit to the file never reached it."""
    [spec] = json.loads((sample_team.SAMPLE / "lending-tools.json").read_text())["codeModules"]
    source = (sample_team.CODE / spec["function"]["code"]["file"]).read_text()
    held = {"id": "op_1", "name": spec["function"]["name"], "description": spec["function"]["description"]}
    module = {"id": "mod_1", "name": spec["name"], "status": "published", "pendingReview": None}
    module["operations"] = [held | {"code": {"source": "def main(input): return {}"}}]
    sent: list[tuple[str, str, Any]] = []

    class Tools:
        def get(self, path: str, **_: object) -> httpx.Response:
            return httpx.Response(200, json={"data": module if path.endswith("/mod_1") else [module]})

        def patch(self, path: str, **kwargs: Any) -> httpx.Response:
            sent.append(("PATCH", path, kwargs["json"]["code"]["source"]))
            module["operations"] = [held | {"code": kwargs["json"]["code"]}]
            return httpx.Response(200, json={"data": module})

        def post(self, path: str, **kwargs: Any) -> httpx.Response:
            sent.append(("POST", path, bool(kwargs["json"]["note"])))
            return httpx.Response(200, json={"data": module})

    def session(_: str) -> Tools:
        return Tools()

    for _ in range(2):
        sample_team.ensure_code_modules(session, session, [spec])  # pyright: ignore[reportArgumentType]
    assert sent == [
        ("PATCH", "/v1/tool-modules/mod_1/operations/op_1", source),
        ("POST", "/v1/tool-modules/mod_1/versions", True),
    ]


def test_a_changed_skill_with_steps_is_published_again_and_an_unchanged_one_is_left() -> None:
    """A second run kept the steps a team got first, so an edit to the file never reached its assistant."""
    skill = json.loads(add_lending_tools.DATA.read_text())["skills"][0]
    # As the service stores it: who judges each check is added, which is no change.
    kept = json.loads(json.dumps(skill))
    for step in kept["steps"]:
        step["check"]["by"] = "model"
    kept["steps"][1]["do"] = "An older question."
    row = {"id": "sk_1", "name": skill["name"], "version": 1, "publishedVersion": 1, "digest": "d1", "content": kept}
    sent: list[tuple[str, Any]] = []

    class Agents:
        def get(self, path: str, **_: object) -> httpx.Response:
            page = {"data": [row], "pagination": {"page": 1, "pageSize": 100, "total": 1, "hasNext": False}}
            return httpx.Response(200, json={"data": row if path.endswith("/sk_1") else page})

        def put(self, path: str, **kwargs: Any) -> httpx.Response:
            body = kwargs["json"]
            sent.append((path, (body["baseVersion"], body["baseDigest"])))
            row.update(version=2, digest="d2", content={k: body[k] for k in skill})
            return httpx.Response(200, json={"data": row})

        def post(self, path: str, **_: object) -> httpx.Response:
            sent.append((path, None))
            row["publishedVersion"] = 2
            return httpx.Response(201, json={"data": row})

    def session(_: str) -> Agents:
        return Agents()

    for _ in range(2):
        assert sample_team.ensure_skills(session, session, [skill]) == {skill["name"]: "sk_1"}  # pyright: ignore[reportArgumentType]
    assert sent == [("/v1/skills/sk_1/draft", (1, "d1")), ("/v1/skills/sk_1/publish-requests", None)]


def test_a_named_team_has_its_own_skill_names_and_mailbox_and_its_agents_pin_them() -> None:
    """A skill's slug and a mailbox address are unique in the workspace, so a second team that reused the first team's
    was refused at its skills (name_taken) and its mailbox (address_taken)."""
    team = manifest()
    first = {s["name"] for s in team["skills"]}, team["mailbox"]["address"]
    sample_team.named(team, "Probe Team")
    skills = {s["name"] for s in team["skills"]}
    assert not skills & first[0] and team["mailbox"]["address"] == f"probe-team-{first[1]}"
    pinned = {n for a in team["agents"] for n in a["skills"]} | {n for a in team["agents"] for n in a["guardrails"]}
    assert pinned <= skills | {g["name"] for g in team["guardrails"]}


def test_an_upload_goes_to_the_address_the_seed_already_calls_unless_it_is_signed_storage() -> None:
    """On a cloud box files-service builds its ticket on the public address, whose gate refused the stack's own seed
    ("Open this box from its link"). The content route goes where the ticket was asked for; a signed address is not
    files-service's and is used as given."""
    sent: list[str] = []
    ticket = ["https://box.example/api/files/v1/files/uploads/file_1/content", "https://store.example/c/f?sig=s"]

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            sent.append(str(request.url))
            return httpx.Response(403 if request.url.host == "box.example" else 204)
        if request.url.path.endswith("/complete"):
            return httpx.Response(200, json={"success": True, "data": {"file": {"id": "file_1"}}})
        return httpx.Response(200, json={"success": True, "data": {"fileId": "file_1", "uploadUrl": ticket.pop(0)}})

    with httpx.Client(base_url="http://127.0.0.1:8750", transport=httpx.MockTransport(answer)) as files:
        for body in (b"one", b"two"):
            sample_team.upload(lambda _: files, "a.txt", body, "text/plain", "knowledge")  # pyright: ignore[reportArgumentType]
    assert sent == ["http://127.0.0.1:8750/v1/files/uploads/file_1/content", "https://store.example/c/f?sig=s"]


def test_no_script_of_the_stack_sends_bytes_to_a_ticket_address_as_it_comes() -> None:
    """Every seed and use case helper has the same public-address fault. The use case scripts that upload on their
    own are not covered."""
    root = Path(__file__).resolve().parents[2]
    files = [*root.glob("scripts/*.py"), *root.glob("services/*/scripts/*.py"), *root.glob("docs/usecases/lib/*.py")]
    raw = re.compile(r"\.put\(\s*\w+\[\"uploadUrl\"\]")
    assert [str(f.relative_to(root)) for f in files if raw.search(f.read_text())] == []


@pytest.mark.parametrize("file", ["lending-tools.json", "wealth-tools.json"])
def test_the_proposal_assistant_is_told_only_of_tools_and_a_template_it_has(file: str) -> None:
    """Its instructions name each tool: one renamed in the bank's module, or left off its list, would be asked for in
    vain."""
    spec = json.loads((sample_team.SAMPLE / file).read_text())
    [agent] = spec["agents"]
    added = {o["name"] for m in spec["toolModules"] for o in m["operations"]}
    added |= {m["function"]["name"] for m in spec["codeModules"]}
    built_in = {"find_templates", "create_document", "view_document", "edit_document"}
    assert set(agent["tools"]) == added | built_in
    assert agent["skills"] == [s["name"] for s in spec["skills"]]
    rules = [s["instructions"] for s in spec["skills"]]
    steps = [step["do"] for s in spec["skills"] for step in s["steps"]]
    told = set(re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", " ".join([agent["instructions"], *rules, *steps])))
    exits = {name for s in spec["skills"] for name in s.get("exit", {})}
    assert told - {"ask_person", "switch_skill", "step_done"} - exits <= set(agent["tools"]), told
    [template] = [json.loads((add_lending_tools.TEMPLATES / t).read_text()) for t in spec["templates"]]
    for text in rules:
        values = re.search(r"Named values go in `values`: (.*?)\. ", text)
        assert values is not None
        named = set(re.sub(r" \(.*?\)", "", values[1]).split(", "))
        assert named == {n["name"] for n in template["needs"]}


def test_the_lending_tools_touch_nothing_without_a_yes_that_names_the_team(monkeypatch: pytest.MonkeyPatch) -> None:
    """An address on this machine can be a tunnel to another install, and the script adds a person with a known
    password."""
    touched: list[object] = []
    for name in ("service_urls", "admin_login", "sign_in"):
        monkeypatch.setattr(add_lending_tools, name, lambda *a: touched.append(a))
    team = json.loads(add_lending_tools.DATA.read_text())["team"]["name"]
    for argv, said in (
        ([], "--yes-add-to"),
        (["--yes-add-to", "Customer Operations"], "--yes-add-to"),
        (["--yes-add-to", team, "--origin", "https://bank.example"], "on this machine"),
    ):
        monkeypatch.setattr(sys, "argv", ["add_lending_tools", *argv])
        with pytest.raises(SystemExit, match=said):
            add_lending_tools.main()
    assert touched == []
