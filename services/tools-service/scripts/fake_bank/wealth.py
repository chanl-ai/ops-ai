"""The bank's wealth portfolio system, for the client meeting prep and investment proposal demos: holdings, the target
mix of each client's risk profile, how far each asset class has drifted from it, the amounts that would move to get
back to it, and the fee for a year. The sums are made here, so no model has to do them.

It is its own small API with its own OpenAPI document at /wealth/openapi.json, mounted on the fake bank, so importing
it makes a separate tool module and the core banking module keeps its operations. It checks the bank's X-Api-Key, so
the secret a team already holds for the bank works here. Client and meeting facts live in the CRM (the Salesforce test
org); this system holds only the portfolio side, matched by the client's name.
"""

from __future__ import annotations

import os
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Security
from fastapi import Path as PathParam
from fastapi.security import APIKeyHeader
from pydantic import BaseModel

KEY = os.environ.get("FAKE_BANK_KEY", "dev-bank-key")
PUBLIC_URL = os.environ.get("FAKE_BANK_PUBLIC_URL", "https://api.bank.test")
# root_path_in_servers off: FastAPI would otherwise put a relative "/wealth" ahead of the absolute address, and the
# importer would make that the module's endpoint.
app = FastAPI(
    title="Harbor & Pine Wealth Portfolios",
    version="1.0.0",
    servers=[{"url": f"{PUBLIC_URL}/wealth"}],
    root_path_in_servers=False,
)

# Same scheme name as the core banking API, so an import reads the same {{BANK_API_KEY}} secret.
KEY_HEADER = APIKeyHeader(name="X-Api-Key", scheme_name="bank_api_key", auto_error=False)


def api_key(x_api_key: Annotated[str | None, Security(KEY_HEADER)] = None) -> None:
    if x_api_key != KEY:
        raise HTTPException(401, "missing or wrong X-Api-Key")


class Holding(BaseModel):
    name: str
    assetClass: str  # noqa: N815 - the API's field name
    value: float
    share: float


class Drift(BaseModel):
    assetClass: str  # noqa: N815 - the API's field name
    current: float
    target: float
    points: float


class PortfolioSummary(BaseModel):
    id: str
    client: str
    riskProfile: str  # noqa: N815 - the API's field name
    totalValue: float  # noqa: N815 - the API's field name


class Portfolio(PortfolioSummary):
    currency: str
    asOf: str  # noqa: N815 - the API's field name
    riskProfileReviewed: str  # noqa: N815 - the API's field name
    adviser: str
    firm: str
    reviewEvery: str  # noqa: N815 - the API's field name
    holdings: list[Holding]
    targetMix: dict[str, float]  # noqa: N815 - the API's field name
    currentMix: dict[str, float]  # noqa: N815 - the API's field name
    drift: list[Drift]


class PlanRow(BaseModel):
    """One line of a plan; the last one is the total."""

    part: str
    todayPercent: float  # noqa: N815 - the API's field name
    proposedPercent: float  # noqa: N815 - the API's field name
    todayAmount: float  # noqa: N815 - the API's field name
    proposedAmount: float  # noqa: N815 - the API's field name
    change: float


class YearlyFee(BaseModel):
    portfolioValue: float  # noqa: N815 - the API's field name
    feeForAYear: float  # noqa: N815 - the API's field name
    percentOfPortfolio: float  # noqa: N815 - the API's field name
    rates: str
    charged: str


# The target mix each risk profile follows, in percent of the portfolio.
TARGETS = {
    "Conservative": {"cash": 5, "equity": 30, "bonds": 65},
    "Balanced": {"cash": 5, "equity": 50, "bonds": 45},
    "Growth": {"cash": 3, "equity": 75, "bonds": 22},
}


PARTS = {"cash": "Cash", "equity": "Shares", "bonds": "Bonds"}
# The managed account fee: up to this value of the portfolio, this percent a year.
FEES = ((250_000, 1.50), (1_000_000, 1.25), (float("inf"), 0.95))


def portfolio(
    pid: str,
    client: str,
    profile: str,
    *,
    reviewed: str,
    holdings: list[tuple[str, str, float]],
    as_of: str = "2026-12-12",
) -> Portfolio:
    """Shares, the current mix and the drift are worked out from the holdings, so they always agree."""
    total = sum(v for _, _, v in holdings)
    rows = [Holding(name=n, assetClass=c, value=v, share=round(100 * v / total, 1)) for n, c, v in holdings]
    current = {c: round(sum(h.share for h in rows if h.assetClass == c), 1) for c in TARGETS[profile]}
    target = TARGETS[profile]
    drift = [
        Drift(assetClass=c, current=current[c], target=t, points=round(current[c] - t, 1)) for c, t in target.items()
    ]
    return Portfolio(
        id=pid,
        client=client,
        riskProfile=profile,
        totalValue=total,
        currency="USD",
        asOf=as_of,
        riskProfileReviewed=reviewed,
        adviser="Helena Brooks",
        firm="Harbor & Pine Bank",
        reviewEvery="12 months",
        holdings=rows,
        targetMix=dict(target),
        currentMix=current,
        drift=drift,
    )


PORTFOLIOS = {
    p.id: p
    for p in (
        portfolio(
            "PF-2041",
            "Okafor Family Trust",
            "Balanced",
            reviewed="2025-10-14",
            holdings=[
                ("Cash and money market", "cash", 223_200),
                ("US large-cap equity index fund", "equity", 434_000),
                ("International equity index fund", "equity", 136_400),
                ("Investment-grade bond fund", "bonds", 322_400),
                ("Municipal bonds", "bonds", 124_000),
            ],
        ),
        portfolio(
            "PF-1187",
            "Rajendran, Arun",
            "Growth",
            reviewed="2026-08-02",
            holdings=[
                ("Cash and money market", "cash", 9_600),
                ("US total market index fund", "equity", 236_800),
                ("International equity index fund", "equity", 80_000),
                ("Short-term bond fund", "bonds", 73_600),
            ],
        ),
        portfolio(
            "PF-3302",
            "Whitfield Household",
            "Conservative",
            reviewed="2026-03-19",
            holdings=[
                ("Cash and money market", "cash", 31_000),
                ("Dividend equity fund", "equity", 186_000),
                ("Treasury bond ladder", "bonds", 403_000),
            ],
        ),
    )
}


@app.get(
    "/portfolios",
    operation_id="search_portfolios",
    summary="Find a client's portfolio by the client's name; returns the portfolio id get_portfolio takes",
    dependencies=[Depends(api_key)],
    responses={200: {"description": "Rows", "x-ops-shape": "rows"}},
)
def search_portfolios(
    query: Annotated[str, Query(description="Part of the client's name, such as Okafor")],
) -> list[PortfolioSummary]:
    q = query.strip().lower().replace("[demo]", "").strip()
    if len(q) < 3:
        return []
    fields = {"id", "client", "riskProfile", "totalValue"}
    # Word by word: a person's portfolio is held under the family name first.
    found = [p for p in PORTFOLIOS.values() if all(word in p.client.lower() for word in q.split())]
    return [PortfolioSummary(**p.model_dump(include=fields)) for p in found]


@app.get(
    "/portfolios/{portfolio_id}",
    operation_id="get_portfolio",
    summary=(
        "A portfolio's holdings, target mix, drift from target in points, when the risk profile was last reviewed, "
        "its adviser and firm, and how often it is reviewed"
    ),
    dependencies=[Depends(api_key)],
    responses={200: {"description": "One record", "x-ops-shape": "record"}},
)
def get_portfolio(
    portfolio_id: Annotated[
        str, PathParam(description="The portfolio id, such as PF-2041, as search_portfolios returns it")
    ],
) -> Portfolio:
    if portfolio_id not in PORTFOLIOS:
        raise HTTPException(404, "no such portfolio")
    return PORTFOLIOS[portfolio_id]


PORTFOLIO_ID = "The portfolio id, such as PF-2041, as search_portfolios returns it; never a name"


@app.get(
    "/portfolios/{portfolio_id}/plan",
    operation_id="get_rebalance_plan",
    summary="What would move to bring a portfolio back to its risk profile: percent and amount by part, and the total",
    dependencies=[Depends(api_key)],
    responses={200: {"description": "Rows", "x-ops-shape": "rows"}},
)
def get_rebalance_plan(portfolio_id: Annotated[str, PathParam(description=PORTFOLIO_ID)]) -> list[PlanRow]:
    held = get_portfolio(portfolio_id)
    rows: list[PlanRow] = []
    for name, target in held.targetMix.items():
        today = sum(h.value for h in held.holdings if h.assetClass == name)
        proposed = round(held.totalValue * target / 100, 2)
        rows.append(
            PlanRow(
                part=PARTS[name],
                todayPercent=held.currentMix[name],
                proposedPercent=target,
                todayAmount=today,
                proposedAmount=proposed,
                change=round(proposed - today, 2),
            )
        )
    total = held.totalValue
    return [
        *rows,
        PlanRow(part="Total", todayPercent=100, proposedPercent=100, todayAmount=total, proposedAmount=total, change=0),
    ]


@app.get(
    "/portfolios/{portfolio_id}/fee",
    operation_id="get_yearly_fee",
    summary="The fee for a year of looking after a portfolio at its value today, the rates and when it is charged",
    dependencies=[Depends(api_key)],
    responses={200: {"description": "One record", "x-ops-shape": "record"}},
)
def get_yearly_fee(portfolio_id: Annotated[str, PathParam(description=PORTFOLIO_ID)]) -> YearlyFee:
    value = get_portfolio(portfolio_id).totalValue
    fee, below = 0.0, 0.0
    for upto, percent in FEES:
        fee += max(0.0, min(value, upto) - below) * percent / 100
        below = upto
    return YearlyFee(
        portfolioValue=value,
        feeForAYear=round(fee, 2),
        percentOfPortfolio=round(100 * fee / value, 2),
        rates="1.50% on the first $250,000, 1.25% on the next $750,000 and 0.95% above $1,000,000",
        charged="every three months, at the end of the quarter",
    )
