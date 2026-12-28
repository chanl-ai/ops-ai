"""A team's plugin binding with a long setting is saved, saved again and read back whole, on PostgreSQL and SQL Server.
The failure mode: SQL Server refuses the settings' JSON text once the driver sends it as NTEXT, so a team cannot turn
the plugin on."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.store.plugin_bindings import PluginBindings


async def test_a_binding_with_long_settings_is_kept_whole(both_engine: AsyncEngine, tenant: str) -> None:
    store = PluginBindings(both_engine)
    for text in ("Straße " * 500, "Überweisung " * 5_000):
        await store.put(
            tenant, "team_cards", "desk", enabled=True, connection_id=None, settings={"greeting": text}, by="t"
        )
        kept = await store.get(tenant, "team_cards", "desk")
        assert kept is not None and kept.settings == {"greeting": text}
