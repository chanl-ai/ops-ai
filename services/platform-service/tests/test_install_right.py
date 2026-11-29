"""The install right and reserved tenant ids where accounts are made, by failure mode: an Owner outside the install's
own account holding `install.manage`, through its stored grid or the catalogue's seed when it has none (M5); and a
reserved tenant id taken by a seeded account or the bootstrap setting, so an account or a caller is served from the
install's shared scope (M8)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ops_platform import __main__ as platform_main
from ops_platform.seed import seed
from ops_platform.store.tables import role_permissions
from ops_platform.store.tenancy import TenantDb
from ops_platform.tenants import RESERVED_TENANT_ID
from ops_service_kit.errors import Unprocessable
from ops_service_kit.ids import new_id

from .conftest import DEMO_PASSWORD, Platform

PEOPLE = Path(__file__).parents[1] / "seed" / "people.json"


def _account(tmp_path: Path, tenant: str) -> tuple[Path, dict[str, Any]]:
    """The seed file as another account's, every id and address renamed so nothing else conflicts; returns its owner."""
    run = tenant.removeprefix("ten_")
    data = json.loads(PEOPLE.read_text())
    data["tenant"]["id"] = tenant
    for team in data["teams"]:
        team["id"] = f"{team['id']}_{run}"
    for person in data["people"]:
        person["id"] = f"{person['id']}_{run}"
        person["email"] = person["email"].replace("@", f"+{run}@")
        person["teams"] = {f"{t}_{run}": role for t, role in person["teams"].items()}
    data["owner"] = f"{data['owner']}_{run}"
    path = tmp_path / f"{tenant}.json"
    path.write_text(json.dumps(data))
    return path, next(p for p in data["people"] if p["id"] == data["owner"])


async def _holds_install(platform: Platform, owner: dict[str, Any]) -> bool:
    r = await platform.public.post("/v1/auth/sign-in", json={"email": owner["email"], "password": DEMO_PASSWORD})
    assert r.status_code == 200, r.text
    h = {"Authorization": f"Bearer {r.json()['data']['token']}"}
    held = (await platform.public.get("/v1/me/permissions", headers=h)).json()["data"]["workspace"]
    return ("install", "manage") in {(c["area"], c["action"]) for c in held}


async def test_only_the_install_accounts_owner_holds_install_manage(
    platform: Platform, database_url: str, tmp_path: Path
) -> None:
    install, other = new_id("ten"), new_id("ten")
    install_file, install_owner = _account(tmp_path, install)
    other_file, other_owner = _account(tmp_path, other)
    await seed(database_url, install_file, install=install)
    await seed(database_url, other_file, install=install)
    assert (await _holds_install(platform, install_owner), await _holds_install(platform, other_owner)) == (True, False)
    # With no stored grid the Owner reads as the catalogue's seed, which carries no install right either.
    db = TenantDb.open(database_url)
    async with db.tenant_tx(other) as c:
        await c.execute(role_permissions.delete().where(role_permissions.c.role_id == "owner"))
    await db.engine.dispose()
    assert not await _holds_install(platform, other_owner)


async def test_a_reserved_tenant_id_is_refused_where_an_account_is_made_or_named(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _ = _account(tmp_path, "ten_resv")
    data = json.loads(path.read_text())
    data["tenant"]["id"] = "_install"
    path.write_text(json.dumps(data))
    with pytest.raises(Unprocessable) as refused:
        await seed(database_url, path)
    assert (refused.value.status, refused.value.code) == (422, RESERVED_TENANT_ID)
    monkeypatch.setenv("OPS_BOOTSTRAP_TENANT_ID", "_install")
    with pytest.raises(SystemExit, match="bootstrap_tenant_id"):
        platform_main.main()
