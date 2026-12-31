"""The bank's loan application system, for the loan proposal demo: applications with the applicant's figures, and the
rate sheet. Read only.

It is its own small API with its own OpenAPI document at /lending/openapi.json, mounted on the fake bank, so importing
it makes a separate tool module. It checks the bank's X-Api-Key. Every reply is flat, because a tool's description
drops nested shapes. The tax id is served whole, under the field name the platform knows it by; its prefix, 00, is
one the IRS gives to nobody. Every name and figure is invented.
"""

from __future__ import annotations

import os
from datetime import date
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Security
from fastapi import Path as PathParam
from fastapi.security import APIKeyHeader
from pydantic import BaseModel

KEY = os.environ.get("FAKE_BANK_KEY", "dev-bank-key")
PUBLIC_URL = os.environ.get("FAKE_BANK_PUBLIC_URL", "https://api.bank.test")
# root_path_in_servers off: FastAPI would otherwise put a relative "/lending" ahead of the absolute address, and the
# importer would make that the module's endpoint.
app = FastAPI(
    title="Harbor & Pine Loan Applications",
    version="1.0.0",
    servers=[{"url": f"{PUBLIC_URL}/lending"}],
    root_path_in_servers=False,
)

# Same scheme name as the core banking API, so an import reads the same {{BANK_API_KEY}} secret.
KEY_HEADER = APIKeyHeader(name="X-Api-Key", scheme_name="bank_api_key", auto_error=False)


def api_key(x_api_key: Annotated[str | None, Security(KEY_HEADER)] = None) -> None:
    if x_api_key != KEY:
        raise HTTPException(401, "missing or wrong X-Api-Key")


class ApplicationSummary(BaseModel):
    id: str
    business: str
    applicant: str
    amount: float
    currency: str
    status: str


class Application(ApplicationSummary):
    product: str
    applicantEmail: str  # noqa: N815 - the API's field name
    ownershipPercent: int  # noqa: N815 - the API's field name
    termMonths: int  # noqa: N815 - the API's field name
    repayment: str
    purpose: str
    security: str
    taxReturnYears: int  # noqa: N815 - the API's field name
    bankStatementMonths: int  # noqa: N815 - the API's field name
    personalGuarantee: str  # noqa: N815 - the API's field name
    personalCreditScore: int  # noqa: N815 - the API's field name
    taxId: str  # noqa: N815 - the API's field name
    projectCost: float  # noqa: N815 - the API's field name
    costFitOut: float  # noqa: N815 - the API's field name
    costEquipment: float  # noqa: N815 - the API's field name
    costStock: float  # noqa: N815 - the API's field name
    ownMoney: float  # noqa: N815 - the API's field name
    ownMoneyPaysFor: str  # noqa: N815 - the API's field name
    firstPaymentDate: date  # noqa: N815 - the API's field name
    salesTwoYearsAgo: float  # noqa: N815 - the API's field name
    salesLastYear: float  # noqa: N815 - the API's field name
    salesThisYear: float  # noqa: N815 - the API's field name
    moneyLeftTwoYearsAgo: float  # noqa: N815 - the API's field name
    moneyLeftLastYear: float  # noqa: N815 - the API's field name
    moneyLeftThisYear: float  # noqa: N815 - the API's field name


class Rate(BaseModel):
    product: str
    termMonthsFrom: int  # noqa: N815 - the API's field name
    termMonthsTo: int  # noqa: N815 - the API's field name
    annualRatePercent: float  # noqa: N815 - the API's field name
    rateType: str  # noqa: N815 - the API's field name
    arrangementFeePercent: float  # noqa: N815 - the API's field name
    effectiveFrom: date  # noqa: N815 - the API's field name
    offersOpenUntil: date  # noqa: N815 - the API's field name


APPLICATIONS = {
    a.id: a
    for a in (
        Application(
            id="LA-3107",
            business="Alder Street Bakery LLC",
            applicant="Marisol Quintero",
            applicantEmail="marisol@alderstreet.example",
            ownershipPercent=100,
            product="Equipment loan",
            amount=480000,
            currency="USD",
            termMonths=84,
            repayment="monthly",
            purpose="Ovens and fit-out for a second shop",
            security="The ovens and equipment, and a personal guarantee from Marisol Quintero",
            taxReturnYears=2,
            bankStatementMonths=3,
            personalGuarantee="not yet signed",
            personalCreditScore=742,
            taxId="00-0004417",
            status="ready for a proposal",
            projectCost=540000,
            costFitOut=310000,
            costEquipment=170000,
            costStock=60000,
            ownMoney=60000,
            ownMoneyPaysFor="The opening stock",
            firstPaymentDate=date(2027, 4, 1),
            salesTwoYearsAgo=1182000,
            salesLastYear=1314000,
            salesThisYear=1468000,
            moneyLeftTwoYearsAgo=118400,
            moneyLeftLastYear=131900,
            moneyLeftThisYear=149600,
        ),
        Application(
            id="LA-3112",
            business="Northline Cycles LLC",
            applicant="Devon Hartley",
            applicantEmail="devon@northlinecycles.example",
            ownershipPercent=60,
            product="Line of credit",
            amount=75000,
            currency="USD",
            termMonths=12,
            repayment="monthly",
            purpose="Stock ahead of the spring season",
            security="Stock",
            taxReturnYears=1,
            bankStatementMonths=3,
            personalGuarantee="signed",
            personalCreditScore=688,
            taxId="00-0008052",
            status="waiting on documents",
            projectCost=90000,
            costFitOut=0,
            costEquipment=0,
            costStock=90000,
            ownMoney=15000,
            ownMoneyPaysFor="Part of the stock",
            firstPaymentDate=date(2027, 3, 1),
            salesTwoYearsAgo=612000,
            salesLastYear=655000,
            salesThisYear=701000,
            moneyLeftTwoYearsAgo=41300,
            moneyLeftLastYear=44800,
            moneyLeftThisYear=52100,
        ),
        # Shares a word with the one above, so a search by "Northline" finds two.
        Application(
            id="LA-3118",
            business="Northline Kayaks LLC",
            applicant="Ingrid Solberg",
            applicantEmail="ingrid@northlinekayaks.example",
            ownershipPercent=100,
            product="Equipment loan",
            amount=120000,
            currency="USD",
            termMonths=60,
            repayment="monthly",
            purpose="Moulds and a larger workshop",
            security="The moulds",
            taxReturnYears=2,
            bankStatementMonths=3,
            personalGuarantee="signed",
            personalCreditScore=711,
            taxId="00-0009136",
            status="ready for a proposal",
            projectCost=150000,
            costFitOut=45000,
            costEquipment=90000,
            costStock=15000,
            ownMoney=30000,
            ownMoneyPaysFor="The stock and part of the fit-out",
            firstPaymentDate=date(2027, 4, 1),
            salesTwoYearsAgo=488000,
            salesLastYear=531000,
            salesThisYear=590000,
            moneyLeftTwoYearsAgo=52600,
            moneyLeftLastYear=58900,
            moneyLeftThisYear=66200,
        ),
    )
}


def _rate(product: str, months: tuple[int, int], percent: float, fee: float) -> Rate:
    return Rate(
        product=product,
        termMonthsFrom=months[0],
        termMonthsTo=months[1],
        annualRatePercent=percent,
        rateType="fixed",
        arrangementFeePercent=fee,
        effectiveFrom=date(2027, 1, 1),
        offersOpenUntil=date(2027, 1, 29),
    )


RATES = [
    _rate("Equipment loan", (12, 60), 6.95, 1.0),
    _rate("Equipment loan", (61, 84), 7.25, 1.0),
    _rate("Line of credit", (12, 12), 8.5, 0.5),
]

# `x-ops-shape` on a success response tells the tools service's importer how a result draws in chat (record, rows).
RECORD: dict[int | str, dict[str, Any]] = {200: {"description": "One record", "x-ops-shape": "record"}}
ROWS: dict[int | str, dict[str, Any]] = {200: {"description": "Rows", "x-ops-shape": "rows"}}

QUERY = "The business name, the applicant's name, their whole email address or the application's id"
APPLICATION_ID = "The application's id, such as LA-3107, as find_loan_applications returns it; never a name"


@app.get(
    "/applications",
    operation_id="find_loan_applications",
    summary="Find loan applications by business, applicant, email address or application id",
    dependencies=[Depends(api_key)],
    responses=ROWS,
)
def find_loan_applications(query: Annotated[str, Query(description=QUERY)]) -> list[ApplicationSummary]:
    q = query.strip().lower()
    if len(q) < 2:
        return []
    return [
        ApplicationSummary.model_validate(a.model_dump())
        for a in APPLICATIONS.values()
        if q in a.business.lower() or q in a.applicant.lower() or q in (a.applicantEmail, a.id.lower())
    ]


@app.get(
    "/applications/{application_id}",
    operation_id="get_loan_application",
    summary="One loan application with the applicant's figures, by its LA- id; find the id first",
    dependencies=[Depends(api_key)],
    responses=RECORD,
)
def get_loan_application(application_id: Annotated[str, PathParam(description=APPLICATION_ID)]) -> Application:
    if application_id not in APPLICATIONS:
        raise HTTPException(404, "no such application")
    return APPLICATIONS[application_id]


@app.get(
    "/rates",
    operation_id="get_rate_sheet",
    summary="The current rate sheet: the rate and fee for each product and term",
    dependencies=[Depends(api_key)],
    responses=ROWS,
)
def get_rate_sheet() -> list[Rate]:
    return RATES
