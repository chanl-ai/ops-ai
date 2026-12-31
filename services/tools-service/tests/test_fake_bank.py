"""The fake bank's levy operations, on its app in process: a person found by address or last-four SSN,
an SSN fragment that is not the whole last four finding nobody, a note landing on the customer, and a hold over the
available balance refused with 422, and one case's holds released without touching another's."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

APP = Path(__file__).resolve().parents[1] / "scripts" / "fake_bank" / "app.py"
KEY = {"X-Api-Key": "dev-bank-key"}


def fake_bank() -> ModuleType:
    """The fake's module, loaded fresh from the scripts folder so each test starts with the seeded state."""
    spec = importlib.util.spec_from_file_location("fake_bank_app", APP)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def client() -> TestClient:
    return TestClient(fake_bank().app)


def test_customers_are_found_by_name_address_or_the_whole_last_four() -> None:
    bank = client()
    by = {
        "bell": ["CUS-1001"],
        "lakeshore": ["CUS-1002"],
        "4471": ["CUS-1001"],
        "9032": ["CUS-1002"],
        "44": [],  # an SSN fragment is matched whole or not at all
        "whitfield": ["CUS-1003"],
        "5555": ["CUS-1003"],
        "ada@example.test": ["CUS-1004"],
        "   ": [],  # stripped before the length check
        " 12 ": [],  # a street number is not an address match
        "harbour street": ["CUS-1001"],
    }
    for query, expected in by.items():
        r = bank.get("/customers", params={"query": query}, headers=KEY)
        assert r.status_code == 200, r.text
        assert [c["id"] for c in r.json()] == expected, query
    assert bank.get("/customers", params={"query": "bell"}).status_code == 401


def test_a_note_is_written_on_the_customer_and_read_back() -> None:
    bank = client()
    r = bank.post("/customers/CUS-1002/notes", json={"text": "Levy notice: no hold", "author": "m.okafor"}, headers=KEY)
    assert r.status_code == 201, r.text
    note = r.json()
    assert (note["customerId"], note["text"]) == ("CUS-1002", "Levy notice: no hold")
    assert [n["id"] for n in bank.get("/customers/CUS-1002/notes", headers=KEY).json()] == [note["id"]]
    assert bank.post("/customers/CUS-9999/notes", json={"text": "x"}, headers=KEY).status_code == 404


def test_a_hold_over_the_available_balance_is_refused() -> None:
    bank = client()
    ok = bank.post("/accounts/CHQ-2219/holds", json={"amount": 2000, "reason": "levy"}, headers=KEY)
    assert ok.status_code == 201, ok.text
    # 2140.55 on the account, 2000 held: 150 more exceeds what is available.
    over = bank.post("/accounts/CHQ-2219/holds", json={"amount": 150, "reason": "levy"}, headers=KEY)
    assert over.status_code == 422 and "available balance" in over.json()["detail"]
    assert len(bank.get("/accounts/CHQ-2219", headers=KEY).json()["holds"]) == 1


def test_releasing_a_cases_holds_frees_its_money_and_leaves_the_other_cases_alone() -> None:
    """A demo that runs again needs the money its last run held. The release needs the bank's key and is no operation
    of the bank's document, so an import never offers it to an agent."""
    bank = client()
    for amount, case in ((1500, "CASE-1"), (400, "CASE-1"), (100, "CASE-2")):
        placed = bank.post("/accounts/CHQ-2219/holds", json={"amount": amount, "reason": case}, headers=KEY)
        assert placed.status_code == 201, placed.text
    assert bank.delete("/holds", params={"reason": "CASE-1"}).status_code == 401
    released = bank.delete("/holds", params={"reason": "CASE-1"}, headers=KEY)
    assert (released.status_code, released.json()) == (200, {"released": 2})
    left = bank.get("/accounts/CHQ-2219", headers=KEY).json()["holds"]
    assert [(h["amount"], h["reason"]) for h in left] == [(100, "CASE-2")]
    again = bank.post("/accounts/CHQ-2219/holds", json={"amount": 2000, "reason": "CASE-1"}, headers=KEY)
    assert again.status_code == 201, again.text
    assert "/holds" not in bank.get("/openapi.json").json()["paths"]


def test_the_document_names_the_levy_operations() -> None:
    ops = {o["operationId"] for p in client().get("/openapi.json").json()["paths"].values() for o in p.values()}
    assert {"search_customers", "add_customer_note", "place_hold"} <= ops


def test_a_wealth_portfolio_is_found_by_name_and_read_with_its_drift() -> None:
    bank = client()
    found = bank.get("/wealth/portfolios", params={"query": "okafor"}, headers=KEY)
    assert found.status_code == 200, found.text
    assert [p["id"] for p in found.json()] == ["PF-2041"]
    portfolio = bank.get("/wealth/portfolios/PF-2041", headers=KEY).json()
    drift = {d["assetClass"]: d["points"] for d in portfolio["drift"]}
    # Cash 18 against a 5 target; equity 46 against 50; bonds 36 against 45.
    assert drift == {"cash": 13, "equity": -4, "bonds": -9}
    assert portfolio["riskProfileReviewed"] == "2025-10-14"
    assert (portfolio["adviser"], portfolio["reviewEvery"]) == ("Helena Brooks", "12 months")
    assert bank.get("/wealth/portfolios/PF-2041").status_code == 401
    assert bank.get("/wealth/portfolios/PF-9999", headers=KEY).status_code == 404
    # Its own document, so it imports as its own module and the bank's operations stay as they are.
    wealth = {o["operationId"] for p in bank.get("/wealth/openapi.json").json()["paths"].values() for o in p.values()}
    assert wealth == {"search_portfolios", "get_portfolio", "get_rebalance_plan", "get_yearly_fee"}
    assert not any(p.startswith("/wealth") for p in bank.get("/openapi.json").json()["paths"])


def test_a_wealth_plan_adds_up_and_the_fee_follows_its_steps() -> None:
    """A proposal prints these figures as they come, so a sum that is off would stand in front of the client."""
    bank = client()
    found = bank.get("/wealth/portfolios", params={"query": "Arun Rajendran"}, headers=KEY).json()
    assert [p["id"] for p in found] == ["PF-1187"], "held as Rajendran, Arun"
    *rows, total = bank.get("/wealth/portfolios/PF-2041/plan", headers=KEY).json()
    assert [(r["part"], r["proposedPercent"], r["change"]) for r in rows] == [
        ("Cash", 5, -161_200),
        ("Shares", 50, 49_600),
        ("Bonds", 45, 111_600),
    ]
    for column in ("todayAmount", "proposedAmount", "todayPercent", "proposedPercent", "change"):
        assert sum(r[column] for r in rows) == total[column], column
    # 1.50% of 250,000, 1.25% of 750,000 and 0.95% of 240,000.
    fee = bank.get("/wealth/portfolios/PF-2041/fee", headers=KEY).json()
    assert (fee["feeForAYear"], fee["percentOfPortfolio"]) == (15_405, 1.24)
    assert bank.get("/wealth/portfolios/PF-1187/fee", headers=KEY).json()["feeForAYear"] == 5_625
    assert bank.get("/wealth/portfolios/PF-2041/plan").status_code == 401
    assert bank.get("/wealth/portfolios/PF-9999/fee", headers=KEY).status_code == 404


def test_the_next_workdays_meeting_and_the_clients_email_are_found_whatever_day_it_runs() -> None:
    bank = client()
    day = datetime.now(UTC).date() + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    tomorrow = day.isoformat()
    found = bank.get("/workplace/meetings", params={"start": tomorrow}, headers=KEY)
    assert found.status_code == 200, found.text
    assert [m["client"] for m in found.json()] == ["Okafor Family Trust", "Rajendran, Arun"]
    assert bank.get("/workplace/meetings/MTG-501", headers=KEY).json()["start"].startswith(tomorrow)
    for query in ("okafor", "Okafor Family Trust"):
        found = bank.get("/workplace/messages", params={"query": query}, headers=KEY).json()
        assert [m["id"] for m in found] == ["MSG-7731"], query
    assert bank.get("/workplace/meetings", params={"start": tomorrow}).status_code == 401
    ops = {o["operationId"] for p in bank.get("/workplace/openapi.json").json()["paths"].values() for o in p.values()}
    assert ops == {"list_meetings", "get_meeting", "search_mail"}
    assert not any(p.startswith("/workplace") for p in bank.get("/openapi.json").json()["paths"])


def test_on_a_friday_the_next_meeting_is_on_monday_and_the_email_names_no_weekday(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bank = client()
    friday = datetime(2026, 12, 18, tzinfo=UTC).date()
    monkeypatch.setattr(sys.modules["workplace"], "_today", lambda: friday, raising=False)
    review = bank.get("/workplace/meetings/MTG-501", headers=KEY).json()
    assert review["start"] == "2026-12-21T10:00", review["start"]
    found = bank.get("/workplace/messages", params={"query": "okafor"}, headers=KEY).json()
    days = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    assert not [d for d in days if d in found[0]["body"]], found[0]["body"]


def test_the_document_declares_the_shapes_chat_draws() -> None:
    paths = client().get("/openapi.json").json()["paths"]
    shapes = {
        o["operationId"]: next(r for code, r in o["responses"].items() if code.startswith("2")).get("x-ops-shape")
        for p in paths.values()
        for o in p.values()
    }
    assert shapes["get_customer"] == "record" and shapes["list_accounts"] == "rows"
    assert shapes["list_transactions"] == "rows" and shapes["place_hold"] is None


def test_a_customers_accounts_list_as_rows() -> None:
    bank = client()
    rows = bank.get("/customers/CUS-1001/accounts", headers=KEY).json()
    # The levy story holds on the first account listed, chequing at 2,140.55 (levy_case `hold`).
    assert [(r["id"], r["type"]) for r in rows] == [
        ("CHQ-2219", "chequing"),
        ("SAV-4410", "savings"),
        ("VISA-5521", "credit card"),
    ]
    assert rows[0]["balance"] == 2140.55
    assert bank.get("/customers/CUS-9999/accounts", headers=KEY).status_code == 404


def test_the_statement_takes_its_key_in_the_query_and_repeats_its_url() -> None:
    bank = client()
    assert bank.get("/accounts/CHQ-2219/statement").status_code == 401
    assert bank.get("/accounts/CHQ-2219/statement", headers=KEY).status_code == 401, "the header key is not this one"
    got = bank.get("/accounts/CHQ-2219/statement", params={"api_key": "dev-bank-key"}).json()
    assert got["period"] == "2026-09" and "api_key=dev-bank-key" in got["requestedUrl"]


def charges(bank: TestClient, account: str, merchant: str) -> list[tuple[str, float]]:
    rows = bank.get(f"/accounts/{account}/transactions", headers=KEY).json()
    return [(t["date"], t["amount"]) for t in rows if merchant in t["description"].upper()]


def test_each_seeded_dispute_finds_its_charge_at_the_bank() -> None:
    """scripts/demo/team.json's dispute runs and chats name these charges; an agent asked about one finds it."""
    bank = client()
    assert charges(bank, "VISA-5521", "COASTAL AIR") == [("2026-10-16", -1240.0)]
    assert charges(bank, "CHQ-1003", "NORTHLINE ELECTRONICS") == [("2026-10-11", -482.1)]
    assert charges(bank, "BUS-7781", "LAKESHORE STREAMING") == [("2026-09-03", -64.99), ("2026-10-03", -64.99)]


def test_a_dispute_opens_on_the_coastal_air_charge() -> None:
    bank = client()
    txn = next(
        t["id"]
        for t in bank.get("/accounts/VISA-5521/transactions", headers=KEY).json()
        if "COASTAL" in t["description"]
    )
    r = bank.post(
        "/disputes", json={"accountId": "VISA-5521", "transactionId": txn, "reason": "wrong amount"}, headers=KEY
    )
    assert r.status_code == 201, r.text


def entry_point() -> ModuleType:
    """`python -m fake_bank`'s module, loaded from the scripts folder."""
    main = Path(__file__).resolve().parents[1] / "scripts" / "fake_bank" / "__main__.py"
    spec = importlib.util.spec_from_file_location("fake_bank_main", main)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_compose_sidecar_listens_on_all_interfaces(monkeypatch: pytest.MonkeyPatch) -> None:
    """FAKE_BANK_BIND=0.0.0.0 is the compose sidecar; loopback would be refused on egress."""
    monkeypatch.setenv("FAKE_BANK_BIND", "0.0.0.0")
    assert entry_point().listen_address() == "0.0.0.0"


def write_certificate(folder: Path, *, valid_days: int) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api.bank.test")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=40))
        .not_valid_after(now + timedelta(days=valid_days))
        .sign(key, hashes.SHA256())
    )
    (folder / "bank.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "bank.key").write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )


def start_bank(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`python -m fake_bank <folder>` up to the point where it would serve."""
    module = entry_point()
    monkeypatch.setattr(sys, "argv", ["fake_bank", str(folder)])
    monkeypatch.setattr(module, "listen_address", lambda: "0.0.0.0")

    def serve(app: str, **settings: object) -> None:
        """Stands in for uvicorn.run, which would block on the bank's port."""

    monkeypatch.setattr(module.uvicorn, "run", serve)
    module.main()


def test_a_certificate_left_from_an_earlier_run_is_replaced_once_it_has_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A box keeps .run/fake-bank across resets and the certificate lasts 30 days. The bank went on serving the expired
    one, tools-service refused it as the CA, and the sample team's bank module failed to import
    ("api.bank.test could not be reached (ConnectError)")."""
    write_certificate(tmp_path, valid_days=-10)
    start_bank(tmp_path, monkeypatch)
    cert = x509.load_pem_x509_certificate((tmp_path / "bank.crt").read_bytes())
    assert cert.not_valid_after_utc > datetime.now(UTC) + timedelta(days=7), cert.not_valid_after_utc


def test_a_certificate_still_in_date_is_left_for_the_stack_that_trusts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tools-service reads the CA file once, at boot. A bank started on its own (after a sleep, a lone restart, the
    devcontainer) that swapped a certificate with days left would serve one that the running tools-service rejects.
    Renewing ahead of the end is box-setup.sh's job, which restarts the stack with it."""
    write_certificate(tmp_path, valid_days=3)
    before = (tmp_path / "bank.crt").read_bytes()
    start_bank(tmp_path, monkeypatch)
    assert (tmp_path / "bank.crt").read_bytes() == before
