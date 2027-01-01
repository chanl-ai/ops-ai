"""The stand-in bank's loan routes, on its app in process: the drawing's application and rate, read only, behind the
bank's key, in a document of their own, with flat replies."""

from __future__ import annotations

from tests.test_fake_bank import KEY, client


def test_the_loan_application_and_its_rate_are_read_from_their_own_document() -> None:
    bank = client()
    found = bank.get("/lending/applications", params={"query": "alder street"}, headers=KEY)
    assert found.status_code == 200, found.text
    [row] = found.json()
    application = bank.get(f"/lending/applications/{row['id']}", headers=KEY).json()
    facts = ("applicant", "amount", "currency", "termMonths", "taxId")
    assert [application[k] for k in facts] == ["Marisol Quintero", 480000, "USD", 84, "00-0004417"]
    [rate] = [
        r
        for r in bank.get("/lending/rates", headers=KEY).json()
        if r["product"] == application["product"] and r["termMonthsFrom"] <= 84 <= r["termMonthsTo"]
    ]
    assert (rate["annualRatePercent"], rate["offersOpenUntil"]) == (7.25, "2027-01-29"), rate
    assert application["amount"] * rate["arrangementFeePercent"] / 100 == 4800
    # The bank's lending policy asks for at least 650.
    assert application["personalCreditScore"] == 742
    assert not [v for v in application.values() if isinstance(v, (dict, list))], application
    # The proposal's costs table and its three-year table add up from what the application holds.
    costs = [application[f"cost{part}"] for part in ("FitOut", "Equipment", "Stock")]
    assert sum(costs) == application["projectCost"] == application["amount"] + application["ownMoney"], application
    assert application["salesThisYear"] - application["moneyLeftThisYear"] == 1318400
    assert bank.get("/lending/rates").status_code == 401
    assert bank.get("/lending/applications/LA-9999", headers=KEY).status_code == 404

    paths = bank.get("/lending/openapi.json").json()["paths"]
    assert {o["operationId"] for p in paths.values() for o in p.values()} == {
        "find_loan_applications",
        "get_loan_application",
        "get_rate_sheet",
    }
    assert {method for p in paths.values() for method in p} == {"get"}
    assert not any(p.startswith("/lending") for p in bank.get("/openapi.json").json()["paths"])


def test_a_search_finds_one_by_email_two_by_a_shared_name_and_none_by_an_unknown_one() -> None:
    bank = client()

    def found(query: str) -> list[str]:
        rows = bank.get("/lending/applications", params={"query": query}, headers=KEY)
        return [row["business"] for row in rows.json()]

    assert found(" Marisol@AlderStreet.example ") == ["Alder Street Bakery LLC"]
    assert found("northline") == ["Northline Cycles LLC", "Northline Kayaks LLC"]
    # Part of an address names nobody: every applicant's ends the same way.
    assert found("nobody@alderstreet.example") == found(".example") == []
