"""compute_loan_payment, the loan demo's code tool: the level monthly payment of a fixed-rate loan, what it costs in
all and where it stands at the end of each year. It runs on runner-service and calls no other tool.

Input: {amount, annualRatePercent, months}. Output: {monthlyPayment, finalPayment, totalInterest, totalRepaid,
years: [{year, paidOffSoFar, leftToRepay, inYear: {payments, interest, paidOff}}]}, a year being twelve payments and the
last one what is left. The chat draws a list of numbers as a chart and leaves nested objects out, so what rises and
falls over the loan stands beside the year and one year's own figures, far smaller, stand in `inYear`.
Interest is charged each month on the balance and rounded to the cent, halves up, and the final payment takes up what
the rounding leaves, so totalRepaid is always the amount plus totalInterest. A loan whose final payment would be far
from the others is refused."""

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

UNEVEN = (
    "This loan cannot be repaid in even monthly payments: rounded to the cent, the last payment would be far from the "
    "others. Ask for a shorter term or a larger amount."
)


def main(input: dict[str, Any]) -> dict[str, Any]:
    amount = Decimal(str(input["amount"]))
    rate = Decimal(str(input["annualRatePercent"])) / 1200
    term = Decimal(str(input["months"]))
    if term != term.to_integral_value():
        raise ValueError("The term is a whole number of months.")
    months = int(term)
    if amount <= 0 or rate < 0 or not 1 <= months <= 600:
        raise ValueError("amount is above 0, the rate is 0 or more and months is from 1 to 600")

    def cents(value: Decimal) -> Decimal:
        return value.quantize(Decimal("0.01"), ROUND_HALF_UP)

    if rate:
        growth = (1 + rate) ** months
        monthly = cents(amount * rate * growth / (growth - 1))
    else:
        monthly = cents(amount / months)

    balance, interest = amount, Decimal(0)
    years: list[dict[str, Any]] = []
    paid = charged_in_year = Decimal(0)
    payment = monthly
    for month in range(1, months + 1):
        charged = cents(balance * rate)
        if month == months:
            payment = balance + charged
        interest += charged
        charged_in_year += charged
        paid += payment
        balance += charged - payment
        if month % 12 == 0 or month == months:
            years.append(
                {
                    "year": len(years) + 1,
                    "paidOffSoFar": float(amount - balance),
                    "leftToRepay": float(balance),
                    "inYear": {
                        "payments": float(paid),
                        "interest": float(charged_in_year),
                        "paidOff": float(paid - charged_in_year),
                    },
                }
            )
            paid = charged_in_year = Decimal(0)
    # Rounding leaves the last payment a few cents off. More than a tenth of a payment off is no level schedule.
    if monthly <= 0 or payment <= 0 or abs(payment - monthly) > monthly / 10:
        raise ValueError(UNEVEN)
    return {
        "monthlyPayment": float(monthly),
        "finalPayment": float(payment),
        "totalInterest": float(interest),
        "totalRepaid": float(amount + interest),
        "years": years,
    }
