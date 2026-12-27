"""The cells a key may never hold (`KEY_NEVER`), by failure mode: a cell named that the grid does not have, so the
list guards nothing; one of the privileged, team-settings or secret-write cells left out, so a key could later be
given it; and the list living in code with no row on the access register."""

from __future__ import annotations

from pathlib import Path

from ops_access import catalogue

REGISTER = Path(__file__).resolve().parents[3] / "docs/architecture/roles-and-permissions.md"


def test_key_never_names_real_cells_holds_the_privileged_team_and_secret_writes_and_is_on_the_register() -> None:
    never = getattr(catalogue, "KEY_NEVER", None)
    assert never is not None, "catalogue has no KEY_NEVER"
    unknown = sorted((a, x) for a, x in never if a not in catalogue.AREAS or x not in catalogue.ACTIONS)
    assert not unknown, f"cells the grid does not have: {unknown}"
    must = catalogue.PRIVILEGED | {("team", "manage")} | catalogue.SECRET_WRITES
    assert must <= set(never), f"left out: {sorted(must - set(never))}"
    assert "KEY_NEVER" in REGISTER.read_text(), "the register has no row for KEY_NEVER"
