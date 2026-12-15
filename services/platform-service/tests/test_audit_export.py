"""Exporting the audit log as a file, by failure mode: a role that cannot read the audit exports it, the file holds
another team's entries or stops at one page, a filter the page applies is not applied to the file, an export past the
limit runs anyway, and a name a person typed runs as a formula when the file opens in a spreadsheet."""

from __future__ import annotations

import csv
import io
import json

import pytest

from ops_platform.store.audit import record

from .conftest import Platform
from .test_members import as_admin, bearer, invite_one, join, team_of


async def _sign_ins(platform: Platform, tenant_id: str, team_id: str, actor: str, n: int) -> None:
    async with platform.engine.begin() as c:
        for i in range(n):
            await record(
                c,
                tenant_id=tenant_id,
                team_id=team_id,
                actor=actor,
                action="auth.sign_in",
                target_kind="session",
                target_id=f"ses_{i}",
                request_id=f"req_{i}",
                detail={},
            )


async def test_only_a_role_that_reads_the_audit_exports_it(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    viewer = await join(platform, admin, "viewer")
    head = {**(await bearer(platform, viewer)), "X-Team-Id": h["X-Team-Id"]}
    r = await platform.public.get("/v1/audit/export", headers=head, params={"format": "csv"})
    assert r.status_code == 403, r.text


async def test_the_file_holds_every_matching_entry_of_the_team_past_one_page(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    await _sign_ins(platform, admin.tenant_id, h["X-Team-Id"], admin.user_id, 120)
    await invite_one(platform, h, "kept@bank.test")
    neighbour = await platform.person(roles=("admin",), tenant_id=admin.tenant_id)
    await invite_one(platform, {**(await bearer(platform, neighbour)), "X-Team-Id": team_of(neighbour)}, "x@bank.test")

    r = await platform.public.get("/v1/audit/export", headers=h, params={"format": "csv", "view": "sign_ins"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"].startswith('attachment; filename="audit-log-')
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert len(rows) == 120 and {row["action"] for row in rows} == {"auth.sign_in"}, len(rows)
    assert {row["team"] for row in rows} <= {rows[0]["team"]}

    lines = await platform.public.get(
        "/v1/audit/export", headers=h, params={"format": "jsonl", "action": "member.invite"}
    )
    assert lines.status_code == 200, lines.text
    assert lines.headers["content-disposition"].endswith('.jsonl"')
    entries = [json.loads(x) for x in lines.text.splitlines()]
    assert [(e["action"], e["targetName"]) for e in entries] == [("member.invite", "kept@bank.test")], entries


async def test_an_export_past_the_limit_is_refused_and_says_the_limit(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin, h = await as_admin(platform)
    await _sign_ins(platform, admin.tenant_id, h["X-Team-Id"], admin.user_id, 3)
    monkeypatch.setattr("ops_platform.audit_log.EXPORT_LIMIT", 2, raising=False)
    r = await platform.public.get("/v1/audit/export", headers=h, params={"format": "csv", "view": "sign_ins"})
    assert r.status_code == 422, r.text
    error = r.json()["error"]
    assert error["code"] == "export_too_large" and "2" in error["message"], error


async def test_a_typed_name_never_runs_as_a_formula_in_the_csv(platform: Platform) -> None:
    # Another service's entry carries its own line, made from names people typed (a project name here).
    admin, h = await as_admin(platform)
    async with platform.engine.begin() as c:
        await record(
            c,
            tenant_id=admin.tenant_id,
            team_id=h["X-Team-Id"],
            actor=admin.user_id,
            action="risk_project.created",
            target_kind="risk_project",
            target_id="rp_formula",
            request_id="req_formula",
            detail={"summary": '=HYPERLINK("http://x.test","open")'},
        )
    r = await platform.public.get(
        "/v1/audit/export", headers=h, params={"format": "csv", "action": "risk_project.created"}
    )
    assert r.status_code == 200, r.text
    [row] = list(csv.DictReader(io.StringIO(r.text)))
    assert row["summary"] == '\'=HYPERLINK("http://x.test","open")', row


async def test_each_export_is_recorded_with_who_the_filters_and_the_count(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    await _sign_ins(platform, admin.tenant_id, h["X-Team-Id"], admin.user_id, 3)
    params = {"format": "jsonl", "view": "sign_ins", "from": "2000-01-01T00:00:00.000Z"}
    r = await platform.public.get("/v1/audit/export", headers=h, params=params)
    assert r.status_code == 200, r.text
    assert len(r.text.splitlines()) == 3, "the file holds what matched before its own entry was written"
    page = await platform.public.get("/v1/audit", headers=h, params={"action": "audit.export"})
    [entry] = page.json()["data"]["data"]
    assert entry["actor"] == admin.user_id, entry
    assert entry["detail"]["format"] == "jsonl" and entry["detail"]["rows"] == 3, entry["detail"]
    assert entry["detail"]["filters"] == {"view": "sign_ins", "from": "2000-01-01T00:00:00.000Z"}, entry["detail"]
    assert entry["summary"] == "Exported 3 audit entries as JSON lines", entry["summary"]
