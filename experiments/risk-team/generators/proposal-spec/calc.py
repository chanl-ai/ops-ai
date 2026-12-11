"""Loan arithmetic in one place. Deck, letter and HTML print these values; the workbook recomputes them with formulas
(PMT, ROUND, IF) so `prove.py` can compare two independent calculations of the same numbers.

Rounding is fixed so both sides agree to the cent: the payment is rounded to cents, each month's interest is rounded
to cents, and the last payment clears the balance."""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, getcontext

getcontext().prec = 34
CENT = Decimal("0.01")


def d(x) -> Decimal:
    return Decimal(str(x))


def cents(x: Decimal) -> Decimal:
    return x.quantize(CENT, ROUND_HALF_UP)


def payment(amount, rate, months) -> Decimal:
    amount, r, n = d(amount), d(rate) / 12, int(months)
    return cents(amount / n if r == 0 else amount * r / (1 - (1 + r) ** -n))


def schedule(amount, rate, months) -> list[dict]:
    pay, bal, rows = payment(amount, rate, months), d(amount), []
    for k in range(1, int(months) + 1):
        interest = cents(bal * d(rate) / 12)
        this = bal + interest if k == int(months) else pay
        principal = this - interest
        rows.append({"k": k, "open": bal, "payment": this, "interest": interest, "principal": principal, "close": bal - principal})
        bal -= principal
    return rows


def add_months(iso: str, months: int) -> str:
    y, m, day = map(int, iso.split("-"))
    t = m - 1 + months
    y, m = y + t // 12, t % 12 + 1
    dim = [31, 29 if (y % 4 == 0 and (y % 100 or y % 400 == 0)) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return date(y, m, min(day, dim)).isoformat()


def yearly(rows: list[dict]) -> list[dict]:
    out = []
    for y in range(0, len(rows), 12):
        part = rows[y : y + 12]
        out.append({"year": y // 12 + 1, "payments": sum(r["payment"] for r in part), "interest": sum(r["interest"] for r in part),
                    "principal": sum(r["principal"] for r in part), "close": part[-1]["close"]})  # fmt: skip
    return out


COVENANT_METRICS = {
    "dscr": "Pro forma EBITDA divided by existing plus new annual debt service",
    "leverage": "Existing plus new debt divided by net worth",
    "liquidity": "Cash on hand",
}
OPS = {">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, "<": lambda a, b: a < b}


def derive(customer: dict) -> dict:
    """`calc.*` values. Whatever cannot be computed from the data is left out, so a reference to it is reported as missing."""
    out: dict = {}
    f, fin = customer.get("facility") or {}, customer.get("financials") or {}
    try:
        amount, rate, n = f["amount"], f["rate"], f["term_months"]
        pay = payment(amount, rate, n)
        rows = schedule(amount, rate, n)
        out.update(payment=pay, annual_debt_service=pay * 12, total_interest=sum(r["interest"] for r in rows),
                   total_paid=sum(r["payment"] for r in rows), final_payment=rows[-1]["payment"])  # fmt: skip
        if f.get("first_payment_date"):
            out["maturity_date"] = add_months(f["first_payment_date"], int(n) - 1)
        if f.get("origination_fee") is not None:
            out["fee"] = cents(d(amount) * d(f["origination_fee"]))
        if all(k in fin for k in ("ebitda", "existing_debt_service")):
            out["dscr"] = d(fin["ebitda"]) / (d(fin["existing_debt_service"]) + pay * 12)
        if all(k in fin for k in ("total_debt", "net_worth")):
            out["leverage"] = (d(fin["total_debt"]) + d(amount)) / d(fin["net_worth"])
        if "cash" in fin:
            out["liquidity"] = d(fin["cash"])
    except (KeyError, TypeError, ValueError, ArithmeticError):
        pass
    return out


def covenant_rows(customer: dict, calc: dict) -> list[dict]:
    rows = []
    for c in customer.get("covenants") or []:
        actual = calc.get(c.get("metric"))
        thr = d(c["threshold"]) if c.get("threshold") is not None else None
        ok = None if actual is None or thr is None or c.get("op") not in OPS else OPS[c["op"]](actual, thr)
        # Headroom: how far the result sits inside the limit, as a share of the limit. Negative means a breach.
        room = None if ok is None or not thr else ((actual - thr) / thr if c["op"] in (">=", ">") else (thr - actual) / thr)
        rows.append({**c, "actual": actual, "passes": ok, "headroom": room})
    return rows
