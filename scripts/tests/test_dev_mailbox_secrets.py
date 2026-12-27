"""`make up` gives each seeded mailbox the secrets it signs in with, so mail to it starts its workflow on a fresh stack.

By failure mode: a fresh stack has no secret, so the one the seeded mailboxes name is wanted once for their team even
though four mailboxes and two uses name it; a secret already there (set by a person) is not wanted again, so it is never
overwritten; the same name held by another team does not serve this team's mailboxes."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dev_mailbox_secrets import missing_secrets, secret_names  # pyright: ignore[reportMissingImports]

SEED = json.loads((Path(__file__).resolve().parents[2] / "services/agents-service/seed/mailboxes.json").read_text())


def test_a_fresh_stack_wants_the_seeded_password_secret_once_for_the_mailboxes_team() -> None:
    assert missing_secrets(SEED, {}) == [("team_ops", "DEV_IMAP_PASSWORD")]


def test_a_secret_the_team_already_has_is_kept_and_another_teams_does_not_count() -> None:
    assert missing_secrets(SEED, {"team_ops": {"DEV_IMAP_PASSWORD", "OTHER"}}) == []
    assert missing_secrets(SEED, {"team_security": {"DEV_IMAP_PASSWORD"}}) == [("team_ops", "DEV_IMAP_PASSWORD")]


def test_a_secret_on_a_later_page_of_the_list_is_seen_so_it_is_not_added_again() -> None:
    pages = {
        1: {"data": [{"name": "OTHER"}], "totalPages": 2},
        2: {"data": [{"name": "DEV_IMAP_PASSWORD"}], "totalPages": 2},
    }
    assert secret_names(lambda page: pages[page]) == {"OTHER", "DEV_IMAP_PASSWORD"}
