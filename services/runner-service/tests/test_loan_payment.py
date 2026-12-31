"""scripts/sample-team/code/compute_loan_payment.py run as the saved tool: the figures a loan proposal prints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ops_runner.domain import CallReply, Limits
from ops_runner.wasm import WasmPython
from ops_service_kit.http import JsonValue

PAYMENT = Path(__file__).resolve().parents[3] / "scripts" / "sample-team" / "code" / "compute_loan_payment.py"

# (amount, rate, months) -> (monthly, final, total interest)
TABLE = {
    (480000, 7.25, 84): (7303.29, 7303.15, 133476.22),
    # The last payment takes up the cent the rounding leaves over.
    (1000, 0, 3): (333.33, 333.34, 0.0),
    (12000, 0, 12): (1000.0, 1000.0, 0.0),
    (10000, 12, 1): (10100.0, 10100.0, 100.0),
}


# The first loan's years: (paid, interest, paid off the loan, balance at the end), as the sample proposal prints them.
YEARS = [
    (87639.48, 33008.35, 54631.13, 425368.87),
    (87639.48, 28913.29, 58726.19, 366642.68),
    (87639.48, 24511.27, 63128.21, 303514.47),
    (87639.48, 19779.28, 67860.2, 235654.27),
    (87639.48, 14692.6, 72946.88, 162707.39),
    (87639.48, 9224.64, 78414.84, 84292.55),
    (87639.34, 3346.79, 84292.55, 0.0),
]

# (amount, rate, months) -> what the refusal says
REFUSED = {
    (100000, 7.25, 12.9): "whole number of months",
    # The rounded payment pays the loan off early and leaves a last payment below nothing.
    (100, 0, 600): "cannot be repaid in even monthly payments",
    # The payment rounds to nothing.
    (1, 0, 600): "cannot be repaid in even monthly payments",
    # The cent the payment rounds by grows to many times the payment.
    (100000, 24, 600): "cannot be repaid in even monthly payments",
}


def _run(runtime: WasmPython, amount: float, rate: float, months: float) -> Any:
    def none(tool: str, args: dict[str, JsonValue]) -> CallReply:
        return {"ok": False, "error": {"code": "binding_forbidden", "message": tool}}

    loan: JsonValue = {"amount": amount, "annualRatePercent": rate, "months": months}
    return runtime.run(PAYMENT.read_text(), "main", loan, Limits(time_s=5), none)


def test_the_payment_the_interest_and_the_last_cent_match_the_table(runtime: WasmPython) -> None:
    for (amount, rate, months), (monthly, final, interest) in TABLE.items():
        ran = _run(runtime, amount, rate, months)
        assert ran.ok, ran
        figures = {k: v for k, v in ran.output.items() if k != "years"}
        assert figures == {
            "monthlyPayment": monthly,
            "finalPayment": final,
            "totalInterest": interest,
            "totalRepaid": amount + interest,
        }, ran
    years = _run(runtime, 480000, 7.25, 84).output["years"]
    assert years == [
        {
            "year": n,
            "paidOffSoFar": round(480000 - left, 2),
            "leftToRepay": left,
            "inYear": {"payments": paid, "interest": charged, "paidOff": off},
        }
        for n, (paid, charged, off, left) in enumerate(YEARS, 1)
    ], years


def test_a_term_or_a_schedule_the_bank_could_not_offer_is_refused_in_words(runtime: WasmPython) -> None:
    for (amount, rate, months), said in REFUSED.items():
        ran = _run(runtime, amount, rate, months)
        assert not ran.ok and said in str(ran), ((amount, rate, months), ran)
