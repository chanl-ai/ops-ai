"""The kb migrations that move rows, by failure mode: on SQL Server a security policy hides every tenant's rows from the
migrator, so a backfill run under it moves nothing; a piece with a long title and section fails the copy into units;
a base set to keyword search on purpose is moved to both lanes with the defaults; and the downgrade leaves moved bases
on both lanes."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parents[1]
MSSQL_OFFLINE = "mssql+aioodbc://offline:offline@localhost:1/offline"
TENANT = "t_kb_backfill"


@contextlib.contextmanager
def _in_service() -> Generator[None]:
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        yield
    finally:
        os.chdir(cwd)


def _mssql(span: str, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("OPS_DATABASE_URL", MSSQL_OFFLINE)
    out = io.StringIO()
    with _in_service(), contextlib.redirect_stdout(out):
        command.upgrade(Config(str(ROOT / "alembic.ini")), span, sql=True)
    return out.getvalue()


@pytest.mark.parametrize(
    ("span", "table", "write"),
    [
        ("kb_0015:kb_0016", "kb_chunks", "INSERT INTO kb_units"),
        ("kb_0020:kb_0021", "kb_bases", "UPDATE kb_bases"),
        ("20261206_1100_item_cards:20261207_0900_card_step", "kb_sources", "UPDATE kb_sources"),
        ("20261207_1200_item_page_readers:20261207_1300_card_digest", "kb_item_cards", "UPDATE kb_item_cards"),
        # The update reads kb_items too, whose policy would hide every item from it.
        ("20261207_1200_item_page_readers:20261207_1300_card_digest", "kb_items", "UPDATE kb_item_cards"),
        # With the documents hidden, this one would delete every card.
        ("20261227_2300_mssql_vectors:20261228_0900_claims_no_key", "kb_items", "DELETE FROM kb_item_cards"),
    ],
)
def test_a_sql_server_backfill_runs_with_the_table_s_policy_off(
    span: str, table: str, write: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sql = _mssql(span, monkeypatch)
    drop = sql.find(f"DROP SECURITY POLICY ops_security.{table}_isolation")
    moved = sql.find(write)
    back = sql.find(f"CREATE SECURITY POLICY ops_security.{table}_isolation")
    assert -1 < drop < moved < back, sql


async def _sql(url: str, *statements: str) -> list[Any]:
    engine = create_async_engine(url)
    rows: list[Any] = []
    async with engine.begin() as c:
        for text in statements:
            result = await c.execute(sa.text(text))
            if result.returns_rows:
                rows += list(result)
    await engine.dispose()
    return rows


def test_a_long_title_and_section_are_cut_to_the_unit_heading(database_url: str) -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    command.downgrade(cfg, "kb_0015")
    try:
        asyncio.run(
            _sql(
                database_url,
                # The piece alone is what the copy reads; its item is not.
                "SET LOCAL session_replication_role = replica",
                "INSERT INTO kb_chunks (tenant_id, team_id, id, item_id, version, position, title, section, tokens, "  # noqa: S608
                f"text) VALUES ('{TENANT}', 'team_a', 'chk_long', 'itm_x', 1, 0, '{'T' * 400}', '{'S' * 400}', 3, "
                "'the text')",
            )
        )
        command.upgrade(cfg, "kb_0016")
        (heading,) = asyncio.run(_sql(database_url, f"SELECT heading FROM kb_units WHERE tenant_id = '{TENANT}'"))[0]  # noqa: S608
        assert heading == ("T" * 400 + " " + "S" * 400)[:800]
    finally:
        asyncio.run(_sql(database_url, f"DELETE FROM kb_chunks WHERE tenant_id = '{TENANT}'"))  # noqa: S608
        command.upgrade(cfg, "head")


OLD_BALANCED: dict[str, Any] = {
    "searchMode": "keyword",
    "hybridWeight": 0.6,
    "rerank": False,
    "reranker": "hosted",
    "chunkLimit": 8,
    "threshold": 0.5,
    "asOf": "",
    "rewrite": "off",
    "expandCount": 3,
    "rewriteInstructions": "",
    "scopeSourceIds": [],
    "answerShape": "answer_with_citations",
    "model": "bank-standard",
    "temperature": 0.1,
    "maxTokens": 800,
    "instructions": "Answer only from the provided context. If the context does not contain the answer, say so.",
    "citationStyle": "inline",
    "includeChunks": True,
    "noAnswerMessage": "I could not find that in the knowledge base.",
    "filters": {"match": "all", "conditions": []},
    "tagsInclude": [],
    "tagsExclude": [],
    "includeUntagged": True,
    "structuredTables": False,
}


def _base(kb_id: str, retrieval: dict[str, Any]) -> str:
    text = json.dumps(retrieval).replace("'", "''")
    return (
        "INSERT INTO kb_bases (tenant_id, id, team_id, name, slug, description, color, owner, collections, retrieval, "  # noqa: S608
        f"created_by, created_at) VALUES ('{TENANT}', '{kb_id}', 'team_a', '{kb_id}', '{kb_id}', '', 'gray', 'o@x', "
        f"CAST('[]' AS json), CAST('{text}' AS json), 'o@x', now())"
    )


def _modes(url: str) -> dict[str, str]:
    rows = asyncio.run(_sql(url, f"SELECT id, CAST(retrieval AS TEXT) FROM kb_bases WHERE tenant_id = '{TENANT}'"))  # noqa: S608
    return {kb_id: json.loads(text)["searchMode"] for kb_id, text in rows}


def test_only_bases_still_on_the_old_default_move_to_both_lanes_and_back(database_url: str) -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    command.downgrade(cfg, "kb_0020")
    try:
        asyncio.run(
            _sql(
                database_url,
                _base("kb_default", OLD_BALANCED),
                _base("kb_chosen", {**OLD_BALANCED, "temperature": 0.3}),
            )
        )
        command.upgrade(cfg, "kb_0021")
        assert _modes(database_url) == {"kb_default": "hybrid", "kb_chosen": "keyword"}
        command.downgrade(cfg, "kb_0020")
        assert _modes(database_url) == {"kb_default": "keyword", "kb_chosen": "keyword"}
        (text,) = asyncio.run(
            _sql(database_url, "SELECT CAST(retrieval AS TEXT) FROM kb_bases WHERE id = 'kb_default'")
        )[0]
        assert text == json.dumps(OLD_BALANCED)
    finally:
        asyncio.run(_sql(database_url, f"DELETE FROM kb_bases WHERE tenant_id = '{TENANT}'"))  # noqa: S608
        command.upgrade(cfg, "head")


def _source(source_id: str, strategies: list[str], status: str, approved: list[str]) -> str:
    settings = {"ingest": {"strategies": strategies, "approval": {"status": status, "approvedSteps": approved}}}
    text = json.dumps(settings)
    return (
        "INSERT INTO kb_sources (tenant_id, id, team_id, type, name, collection, owner, sensitivity, status, tags, "  # noqa: S608
        f"file_ids, settings, created_by, created_at) VALUES ('{TENANT}', '{source_id}', 'team_a', 'file', "
        f"'{source_id}', 'c', 'o@x', 'internal', 'active', CAST('[]' AS json), CAST('[]' AS json), "
        f"CAST('{text}' AS json), 'o@x', now())"
    )


def _steps(url: str) -> dict[str, tuple[list[str], list[str]]]:
    rows = asyncio.run(_sql(url, f"SELECT id, CAST(settings AS TEXT) FROM kb_sources WHERE tenant_id = '{TENANT}'"))  # noqa: S608
    out: dict[str, tuple[list[str], list[str]]] = {}
    for source_id, text in rows:
        ingest = json.loads(text)["ingest"]
        out[source_id] = (ingest["strategies"], ingest["approval"]["approvedSteps"])
    return out


def test_a_source_that_wrote_cards_keeps_the_card_step_and_no_other_source_gains_it(database_url: str) -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    command.downgrade(cfg, "20261206_1100_item_cards")
    try:
        asyncio.run(
            _sql(
                database_url,
                _source("src_approved", ["structure", "faq"], "approved", ["faq"]),
                _source("src_waiting", ["structure", "faq"], "pending", []),
                _source("src_plain", ["structure"], "not_needed", []),
            )
        )
        command.upgrade(cfg, "20261207_0900_card_step")
        assert _steps(database_url) == {
            "src_approved": (["structure", "faq", "card"], ["faq", "card"]),
            "src_waiting": (["structure", "faq"], []),
            "src_plain": (["structure"], []),
        }
        command.downgrade(cfg, "20261206_1100_item_cards")
        assert _steps(database_url)["src_approved"] == (["structure", "faq"], ["faq"])
    finally:
        asyncio.run(_sql(database_url, f"DELETE FROM kb_sources WHERE tenant_id = '{TENANT}'"))  # noqa: S608
        command.upgrade(cfg, "head")


def _item_with_card(item_id: str, item_version: int, card_version: int) -> list[str]:
    return [
        "INSERT INTO kb_items (tenant_id, team_id, id, source_id, path, title, mime, size, file_id, digest, version, "  # noqa: S608
        f"status, chunk_count, owner, verified, created_at, content_digest) VALUES ('{TENANT}', 'team_a', '{item_id}', "
        f"'src_x', '{item_id}', 't', 'application/pdf', 1, 'fil_x', 'd', {item_version}, 'indexed', 1, 'o@x', false, "
        f"now(), 'text_of_{item_id}')",
        "INSERT INTO kb_item_cards (tenant_id, team_id, item_id, version, type, author, doc_date, summary, claims, "  # noqa: S608
        f"created_at) VALUES ('{TENANT}', 'team_a', '{item_id}', {card_version}, 'Memo', '', '', 'S.', "
        "CAST('[]' AS json), now())",
    ]


def test_a_card_is_given_its_items_digest_when_current_and_is_deleted_when_its_item_is_gone(
    database_url: str,
) -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    command.downgrade(cfg, "20261207_1200_item_page_readers")
    try:
        source = _source("src_x", ["structure", "card"], "approved", ["card"])
        asyncio.run(_sql(database_url, source, *_item_with_card("itm_now", 2, 2), *_item_with_card("itm_old", 3, 1)))
        command.upgrade(cfg, "20261207_1300_card_digest")
        rows = asyncio.run(
            _sql(database_url, f"SELECT item_id, content_digest FROM kb_item_cards WHERE tenant_id = '{TENANT}'")  # noqa: S608
        )
        assert dict(rows) == {"itm_now": "text_of_itm_now", "itm_old": None}, rows
        asyncio.run(_sql(database_url, f"DELETE FROM kb_items WHERE id = 'itm_old' AND tenant_id = '{TENANT}'"))  # noqa: S608
        command.upgrade(cfg, "head")
        left = asyncio.run(_sql(database_url, f"SELECT item_id FROM kb_item_cards WHERE tenant_id = '{TENANT}'"))  # noqa: S608
        assert [item_id for (item_id,) in left] == ["itm_now"]
    finally:
        asyncio.run(
            _sql(
                database_url,
                f"DELETE FROM kb_item_cards WHERE tenant_id = '{TENANT}'",  # noqa: S608
                f"DELETE FROM kb_items WHERE tenant_id = '{TENANT}'",  # noqa: S608
                f"DELETE FROM kb_sources WHERE tenant_id = '{TENANT}'",  # noqa: S608
            )
        )
        command.upgrade(cfg, "head")
