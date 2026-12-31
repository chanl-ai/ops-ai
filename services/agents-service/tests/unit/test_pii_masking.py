"""Masking personal data in what an agent's turn shows, by failure mode: an SSN, its last
four, a card or account number, an email or a phone reaches a reply, a stored message, a step's output or a citation;
a number streamed across two chunks shows its first half unmasked; an amount, a date or a case number is masked by
mistake; the model stops seeing the real value, so a turn cannot chain on it; the setting off still masks; a value
named as an SSN, account, card or tax id (ssnLast4 "4471", accountIds ["CHQ-1003"], a number-typed account) passes
because no pattern finds it in the value alone; a field that only mentions an account or a card (a count, a name, chat's
own cards) is masked by mistake."""

from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from typing import Any

import pytest

from ops_agent_kernel.contract import ModelEndpoint
from ops_agent_kernel.events import CitationsReady, KernelEvent, TextDelta, TextReplaced, ToolOutput, TurnFinished
from ops_agent_kernel.kernel import run_turn
from ops_agent_kernel.pii import StreamMasker, mask
from ops_agent_kernel.ports import KernelPorts, ToolOutcome
from ops_agent_kernel.testing import Answer, Reply, ToolCall
from ops_agent_kernel.types import AgentSettings, Passage, PromptFragment, ToolGrant, TurnRequest
from ops_pii import masked
from ops_service_kit.http import Json
from tests.conftest import model_on, returned

READ = ToolGrant(
    "get_customer",
    "Core banking",
    "Read a customer",
    "read",
    {"type": "object", "properties": {"id": {"type": "string"}}},
)
RECORD = {
    "name": "Ann Lee",
    "ssn": "123-45-6789",
    "email": "ann.lee@example.com",
    "account": "4401235567",
    # The fake bank's own field names: no pattern finds a last four or a lettered account id in the value alone.
    "ssnLast4": "4471",
    "accountIds": ["CHQ-1003", "BUS-7781"],
}
REPLY = "Ann Lee, SSN ending 6789, email ann.lee@example.com, phone (902) 555-0147, account 4401235567."


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("SSN 123-45-6789", "SSN [SSN]"),
        ("her SSN ending 6789", "her SSN ending ••••"),
        ("social security number 6789", "social security number ••••"),
        ("write to ann.lee@example.com today", "write to [email] today"),
        ("call (902) 555-0147 or +1 902-555-0147", "call [phone] or [phone]"),
        ("card 4111 1111 1111 1111", "card [card]"),
        ("card ending 4410", "card ending ••••"),
        ("account 4401235567", "account ••••"),
        ("ref 4401235567", "ref [account]"),
    ],
)
def test_each_kind_of_personal_data_is_masked(text: str, shown: str) -> None:
    assert mask(text) == shown


@pytest.mark.parametrize("text", ["%" * 50_000, "a" * 10_000], ids=["name-characters-no-at", "word-no-separator"])
def test_long_text_with_nothing_to_mask_is_read_in_linear_time(text: str) -> None:
    """User text reaches `mask`: a long run the email pattern or a field name could start from must not stall it."""
    started = time.perf_counter()
    assert mask(text) == text
    assert time.perf_counter() - started < 0.1


@pytest.mark.parametrize(
    "text",
    [
        "a levy of 3,250.00 CAD",
        "served 2026-10-14",
        "case NS-2026-GN-01187",
        # A Salesforce case number is eight digits; named as a case it read as "[account]" in a prep brief.
        "Case 00045120: Update the beneficiary",
        "case number 00045120",
        "Ticket #00045120 and order no. 1234567890",
        # The same number as a tool writes it: snake case in a worded call, camel case in JSON text.
        "get_case: case_number 00045120",
        '{"CaseNumber": "00045120", "Subject": "Update the beneficiary"}',
        "wire W-88213",
        "page 1 of 3, in 2026",
        # Ids carry digit runs glued to letters (uc-233: a run's file id came back as fil_13cf059e[account]...).
        "fil_13cf059e9367473281ca9d7d61f8d116",
        "wfrun_273808292bd7",
        "doc 4f1234567890123456ab",
        # Prose about a field, and a field with no value, are not values.
        "The account number is required before the card id can be checked.",
        '{"accountId": null, "cardNumber": true}',
        "1 of 12 items, total 1100",
        # A heading or a sentence naming an account or a card alone, then a word that is not its value.
        "| Customer | Account | Balance |",
        "Here is the account: it has three holds.",
    ],
)
def test_amounts_dates_case_numbers_and_ids_are_not_masked(text: str) -> None:
    assert mask(text) == text


@pytest.mark.parametrize(
    ("key", "value", "shown"),
    [
        ("ssnLast4", "4471", "[SSN]"),
        ("ssn_last4", 4471, "[SSN]"),
        ("SSN", 123456789, "[SSN]"),
        ("accountId", "BUS-7781", "[account]"),
        ("account_id", 77810042, "[account]"),
        ("accountIds", ["CHQ-1003", 4410], ["[account]", "[account]"]),
        ("accountNumber", 4401235567.0, "[account]"),
        ("account_number", "4401235567", "[account]"),
        ("cardLast4", "5521", "[card]"),
        ("card_last4", 5521, "[card]"),
        ("cardNumber", 4111111111111111, "[card]"),
        ("taxId", "98-7654321", "[tax ID]"),
        ("tax_id", 987654321, "[tax ID]"),
        ("taxpayerIdLast4", "4321", "[tax ID]"),
        # Named by the account or card alone, or by a reference word, and in lower case with no word break.
        ("account", "CHQ-2219", "[account]"),
        ("bankAccount", 4401235567, "[account]"),
        ("debitCard", "5521", "[card]"),
        ("iban", "GB33BUKB20201555555555", "[account]"),
        ("accountRef", "ACME", "[account]"),
        ("card_token", "tok_9f2a", "[card]"),
        ("accountid", "SAVINGS-2219", "[account]"),
        ("ssnlast4", "4471", "[SSN]"),
        # Which account a connection uses (team, own) is readable only under the bare name: an id is still an id.
        ("accountId", "team", "[account]"),
        ("account", "SAVINGS", "[account]"),
    ],
)
def test_a_value_is_masked_by_its_field_name_whatever_its_type(key: str, value: Any, shown: Any) -> None:
    assert masked({"customer": {key: value}}) == {"customer": {key: shown}}
    # A field drawn as a labelled row ({label, value}) is named by its label.
    label = " ".join(key.replace("_", " ").split())
    assert masked([{"label": label, "value": value}]) == [{"label": label, "value": shown}]


def test_a_salesforce_case_keeps_its_record_ids_and_case_number_and_masks_its_contact() -> None:
    """A case card and the next call's input read its ids as they are: an eight digit case number and a Salesforce
    record id under AccountId came back as [account], and the model passed that on as the id. Contact details on the
    same record stay masked."""
    case = {
        "Id": "5003000000D8cuIAAR",
        "CaseNumber": "00044817",
        "AccountId": "001300000000ACMEAA",
        "ContactId": "0033000000AbCdEAAV",
        "SuppliedPhone": "(415) 555-0134",
        "SuppliedEmail": "dana@acme.example",
    }
    assert masked(case) == {**case, "SuppliedPhone": "[phone]", "SuppliedEmail": "[email]"}


ACCOUNT_ID = "001300000000ACMEAA"


@pytest.mark.parametrize(
    ("record", "written_as_text"),
    [
        ({"AccountId": ACCOUNT_ID, "CaseNumber": "00044817"}, True),
        # An Account under its own name: the key is "Account", its id is "Id".
        ({"Account": {"Id": ACCOUNT_ID, "Name": "Acme Lending"}}, True),
        # A card's field is a {label, value} row, not a key.
        (
            [
                {"label": "AccountId", "value": ACCOUNT_ID},
                {"label": "Account Id", "value": ACCOUNT_ID},
                {"label": "Case Number", "value": "00044817"},
            ],
            False,
        ),
    ],
    ids=["fields", "nested-account", "label-value-rows"],
)
def test_a_record_number_and_an_account_id_are_kept_in_every_shape_a_record_is_written(
    record: Any, written_as_text: bool
) -> None:
    """The next tool call needs the case number and the Account id as they are, whether the record reaches the screen as
    keys, as an object under `Account`, or as the rows of a card."""
    assert masked(record) == record
    if written_as_text:
        assert json.loads(mask(json.dumps(record))) == record


@pytest.mark.parametrize(
    ("record", "shown"),
    [
        # The Account id's shape under a name that holds a bank account's number is a number someone may have typed.
        ({"accountNumber": "001300000000ACM"}, {"accountNumber": "[account]"}),
        ({"bankAccount": ACCOUNT_ID}, {"bankAccount": "[account]"}),
        (
            {"Account": {"Number": "001300000000ACM", "Id": "CHQ-2219"}},
            {"Account": {"Number": "[account]", "Id": "[account]"}},
        ),
        ({"AccountId": "123456789"}, {"AccountId": "[account]"}),
        # Under the Account id's own name, a value without the Account key prefix is some other account's number.
        ({"AccountId": "CHQAB0123456789XYZ"}, {"AccountId": "[account]"}),
        (
            [{"label": "Account number", "value": "001300000000ACM"}],
            [{"label": "Account number", "value": "[account]"}],
        ),
    ],
    ids=[
        "account-number",
        "bank-account",
        "nested-number-and-lettered-id",
        "digits-only",
        "no-account-prefix",
        "label-value-row",
    ],
)
def test_a_value_shaped_as_an_account_id_is_masked_under_any_other_name(record: Any, shown: Any) -> None:
    assert masked(record) == shown


@pytest.mark.parametrize(
    ("row", "shown"),
    [
        ({"label": "SSN", "key": "CaseNumber", "value": "123456789"}, "[SSN]"),
        ({"label": "SSN", "name": "CaseNumber", "value": 123456789}, "[SSN]"),
        # The personal data name may come after the record name.
        ({"label": "Case Number", "key": "SSN", "value": "123456789"}, "[SSN]"),
        ({"label": "Case Number", "field": "Account number", "value": "00044817"}, "[account]"),
        ({"label": "Case Number", "key": "AccountId", "value": "00044817"}, "[account]"),
    ],
    ids=["label-then-key", "label-then-name", "record-then-key", "record-then-field", "record-then-account-id"],
)
def test_a_personal_data_name_anywhere_in_a_row_wins_over_a_record_number_name(row: dict[str, Any], shown: str) -> None:
    """A row is named by more than one of its label, name, key and field. A record's number is shown as it is only when
    no name in the row says the value is personal data."""
    assert masked([row]) == [{**row, "value": shown}]


def test_a_number_under_an_id_field_is_masked_as_the_same_digits_are_in_text() -> None:
    """A JSON number is not text, so the walk returned it as it was while the text reader masked the same digits: a
    memberId of 123456789 showed on a card and in a log line."""
    ids = {"memberId": 123456789, "Id": 987654321, "customer_id": 4410882271, "callerId": 4155550134}
    assert masked(ids) == dict.fromkeys(ids, "[account]")
    # A record's own number and a short id are not account numbers.
    readable = {"order_no": 1234567890, "id": 4417}
    assert masked(readable) == readable


@pytest.mark.parametrize(
    ("key", "value"),
    [
        # A digit run under a plain id field is an account number to every reader of the text: nine digits are an SSN
        # without its dashes, ten to twelve a bank account.
        ("customer_id", "4410882271"),
        ("member_id", "441088227100"),
        ("memberId", "123456789"),
        ("callerId", "4155550134"),
        ("id", "123456789"),
        ("Id", "987654321"),
        ("ContactId", "30045120"),
        # A lettered account number of a Salesforce id's length, under a field that names a number, not an id.
        ("accountNumber", "ACCT00123456789"),
        ("accountNumber", "001300000000ACM"),
        ("account_number", ACCOUNT_ID),
        ("acct_no", "ACCT00123456789"),
        ("bankAccount", "CHQAB0123456789XYZ"),
    ],
)
def test_an_id_shaped_number_is_masked_as_it_is_in_text(key: str, value: str) -> None:
    """Keeping a case's ids as they are must not show a number any id field may hold: a value is shown whole only
    when its field names a record's own number (CaseNumber) or its Account's id (AccountId), never because it is
    id-shaped. Both readers agree: a field's value and the same field written in text."""
    field = {key: value}
    assert masked(field) == {key: "[account]"}
    assert json.loads(mask(json.dumps(field))) == {key: "[account]"}


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ('{"ssnLast4": "4471", "name": "Ann"}', '{"ssnLast4": "[SSN]", "name": "Ann"}'),
        ("{'accountId': 'BUS-7781', 'document': 'ID'}", "{'accountId': '[account]', 'document': 'ID'}"),
        ('{"accountNumber": 4401, "card_last4": 5521}', '{"accountNumber": "[account]", "card_last4": "[card]"}'),
        ("Account id BUS-7781; Document proof", "Account id [account]; Document proof"),
        ('{"accountIds": ["CHQ-1003", "BUS-7781"]}', '{"accountIds": ["[account]", "[account]"]}'),
        ("Tax ID 98-7654321 was filed", "Tax ID [tax ID] was filed"),
        ("SSN: 123-45-6789 on file", "SSN: [SSN] on file"),
        ("accountId=BUS-7781 card_number: 4111 1111 1111 1111", "accountId=[account] card_number: [card]"),
        # A value with more than six letters, with no digit at all, or after a field name with no separator.
        ("Account ID: SAVINGS-2219 on file", "Account ID: [account] on file"),
        ("accountId: ABCDEFG", "accountId: [account]"),
        ("place_hold: account_id CHQ-2219, reason fraud", "place_hold: account_id [account], reason fraud"),
        # A table, a tab, an arrow, XML and a quoted name with a space in it.
        ("| Account ID | SAVINGS-2219 |", "| Account ID | [account] |"),
        ("Account ID\tSAVINGS-2219", "Account ID\t[account]"),
        ("accountId -> BUS-7781", "accountId -> [account]"),
        ("<accountId>BUS-7781</accountId>", "<accountId>[account]</accountId>"),
        ('{"Account ID": "SAVINGS-2219"}', '{"Account ID": "[account]"}'),
        # A record's own number and its Account's id are shown whole in XML and under a worded label; the same shape
        # under a name that holds an account number, or a digit run under a plain id, is masked.
        ("<AccountId>001300000000ACMEAA</AccountId>", "<AccountId>001300000000ACMEAA</AccountId>"),
        ("<CaseNumber>00044817</CaseNumber>", "<CaseNumber>00044817</CaseNumber>"),
        ("Account Id: 001300000000ACMEAA", "Account Id: 001300000000ACMEAA"),
        ("<accountNumber>001300000000ACM</accountNumber>", "<accountNumber>[account]</accountNumber>"),
        ("Account number: 001300000000ACM", "Account number: [account]"),
        ("<memberId>123456789</memberId>", "<memberId>[account]</memberId>"),
    ],
)
def test_a_field_named_in_text_is_shown_or_masked_by_its_name(text: str, shown: str) -> None:
    assert mask(text) == shown
    # Streamed after more than HOLD characters, the name and its value are released together wherever it is cut.
    said = f"The bank returned this for the customer: {text} and nothing else was on file today."
    for cut in range(1, len(said)):
        stream = StreamMasker()
        assert stream.push(said[:cut]) + stream.push(said[cut:]) + stream.flush() == mask(said), cut
    assert mask(said) == f"The bank returned this for the customer: {shown} and nothing else was on file today."


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("accountName", "Acme Lending"),
        ("account_holder", "Ann Lee"),
        ("accountCount", 3),
        ("accounts", 2),
        ("tax", 13.0),
        ("card_limit", 5000),
        ("ssnVerified", True),
        ("ssnLast4", None),
        ("amount", 1250000),
        ("cards", [{"type": "case", "id": "cas_0001"}]),
        # tools-service's word for which account a connection signs in with.
        ("account", "team"),
        ("account", "own"),
    ],
)
def test_fields_that_name_no_identifier_are_kept(key: str, value: Any) -> None:
    assert masked({key: value}) == {key: value}
    assert masked([{"label": key, "value": value}]) == [{"label": key, "value": value}]
    assert mask(json.dumps({key: value})) == json.dumps({key: value})


def test_an_object_under_a_personal_data_field_has_its_identifiers_masked() -> None:
    # account.{id, number} is the shape a workflow's definition reads; ssn.{last4}; ids keyed by the account's kind.
    value = {
        "account": {"id": "CHQ-2219", "number": 4401235567, "name": "Acme Lending", "balance": 1250.5},
        "ssn": {"last4": "4471"},
        "accountIds": {"checking": "CHQ-1003", "savings": 7781},
    }
    assert masked(value) == {
        "account": {"id": "[account]", "number": "[account]", "name": "Acme Lending", "balance": 1250.5},
        "ssn": {"last4": "[SSN]"},
        "accountIds": {"checking": "[account]", "savings": "[account]"},
    }


# A CRM custom field: Salesforce ends its name in __c (a person account's in __pc, a relation's in __r) and may start it
# with a package's namespace. The suffix is not a word of the name, so "Tax_ID__c" names a tax id.
_CUSTOM_FIELDS = [
    ("Tax_ID__c", "98-7654321", "[tax ID]"),
    ("Account_Number__c", "CHQ-2219", "[account]"),
    ("IBAN__c", "GB33BUKB20201555555555", "[account]"),
    ("Tax_ID__pc", "98-7654321", "[tax ID]"),
    ("acme__Tax_ID__c", "98-7654321", "[tax ID]"),
    ("Bank_Account__c", "SAVINGS-2219", "[account]"),
    ("TAX_ID__C", "98-7654321", "[tax ID]"),
    ("Tax_ID__C", "98-7654321", "[tax ID]"),
    ("SSN__Last4__c", "6789", "[SSN]"),
    ("Account__r.Tax_ID__c", "98-7654321", "[tax ID]"),
    # A reviewer reads the key worded by review_text.humanize: the suffix is left as a word of its own ("Tax id c" as a
    # row's label, "tax id c" in the sentence), which no longer says the name holds an identifier.
    ("Tax id c", "98-7654321", "[tax ID]"),
    ("tax id c", "98-7654321", "[tax ID]"),
    ("Tax id pc", "98-7654321", "[tax ID]"),
    ("Tax id r", "98-7654321", "[tax ID]"),
]


@pytest.mark.parametrize(("key", "value", "shown"), _CUSTOM_FIELDS)
def test_a_crm_custom_field_is_masked_by_its_name_as_a_key(key: str, value: str, shown: str) -> None:
    assert masked({"record": {key: value}}) == {"record": {key: shown}}


@pytest.mark.parametrize(("key", "value", "shown"), _CUSTOM_FIELDS)
def test_a_crm_custom_field_is_masked_by_its_name_as_a_labelled_row(key: str, value: str, shown: str) -> None:
    assert masked([{"label": key, "value": value}]) == [{"label": key, "value": shown}]


@pytest.mark.parametrize(("key", "value", "shown"), _CUSTOM_FIELDS)
def test_a_crm_custom_field_is_masked_by_its_name_in_text(key: str, value: str, shown: str) -> None:
    assert mask(f"{key}: {value}") == f"{key}: {shown}"
    assert mask(json.dumps({key: value})) == json.dumps({key: shown})


@pytest.mark.parametrize(("key", "value", "shown"), _CUSTOM_FIELDS)
def test_a_crm_custom_field_is_masked_when_its_value_follows_with_no_separator(
    key: str, value: str, shown: str
) -> None:
    assert mask(f"{key} {value}") == f"{key} {shown}"


def test_a_crm_custom_field_split_across_streamed_chunks_is_masked() -> None:
    masker = StreamMasker()
    text = "The record reads as follows for the customer " + "Account__r.Tax_ID__c 98-7654321 and nothing more here."
    cut = text.index("98-")
    out = masker.push(text[:cut]) + masker.push(text[cut:]) + masker.flush()
    assert "98-7654321" not in out
    assert "[tax ID]" in out


# A Salesforce record id (key prefix 001, 18 characters with a valid checksum) under a CRM lookup: the next call needs
# it as it is. The same id with a wrong checksum is not one.
_ACCOUNT_RECORD = "001300000000ACMAA2"
_BAD_CHECKSUM = "001300000000ACMEAA"


@pytest.mark.parametrize(
    "key",
    [
        "Account__c", "Parent_Account__c", "Account__r.Id", "Account_Id__c", "ACCOUNT__C", "Customer_Account__c",
        "Billing_Account__c",
    ],
)  # fmt: skip
def test_a_crm_account_lookup_keeps_the_account_record_id(key: str) -> None:
    assert masked({key: _ACCOUNT_RECORD}) == {key: _ACCOUNT_RECORD}
    assert mask(json.dumps({key: _ACCOUNT_RECORD})) == json.dumps({key: _ACCOUNT_RECORD})
    assert mask(f"{key}: {_ACCOUNT_RECORD}") == f"{key}: {_ACCOUNT_RECORD}"


def test_a_crm_account_relation_keeps_its_record_id() -> None:
    record = {"Account__r": {"Id": _ACCOUNT_RECORD, "Name": "Acme"}}
    assert masked(record) == record


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("Bank_Account__c", _BAD_CHECKSUM),
        ("Account__c", _BAD_CHECKSUM),
        ("Account__c", "4401235567"),
        ("Parent_Account__c", "GB33BUKB20201555555555"),
        ("Account__c", "CHQ-2219"),
    ],
)
def test_a_bank_number_in_a_crm_account_field_stays_masked(key: str, value: str) -> None:
    assert masked({key: value}) == {key: "[account]"}
    assert mask(f"{key}: {value}") == f"{key}: [account]"


# Decided 2026-12-18: a field named for an account number, IBAN, tax id or SSN is masked whatever its value looks like;
# the record-id shape keeps a value only under other CRM fields.
@pytest.mark.parametrize(
    ("key", "shown"),
    [
        ("Account_Number__c", "[account]"),
        ("AccountNumber__c", "[account]"),
        ("IBAN__c", "[account]"),
        ("Bank_Account__c", "[account]"),
        ("Tax_ID__c", "[tax ID]"),
        ("SSN__c", "[SSN]"),
    ],
)
@pytest.mark.parametrize("value", ["001300000000ACM", _ACCOUNT_RECORD])
def test_a_crm_field_named_for_a_number_masks_a_record_shaped_value(key: str, shown: str, value: str) -> None:
    assert masked({key: value}) == {key: shown}
    assert mask(f"{key}: {value}") == f"{key}: {shown}"


# Decided 2026-12-18: an IBAN is masked whole under any name, a member id included, and in prose.
@pytest.mark.parametrize(
    "text",
    [
        "member_id: DE89370400440532013000",
        "memberId DE89 3704 0044 0532 0130 00",
        "Member_ID__c: GB82WEST12345698765432",
        "IBAN DE89370400440532013000",
        "the IBAN is GB82 WEST 1234 5698 7654 32 for payroll",
        "Bank account DE89370400440532013000",
    ],
)
def test_an_iban_is_masked_whole_under_any_name_and_in_prose(text: str) -> None:
    out = mask(text)
    assert "[account]" in out
    assert "DE89" not in out and "GB82" not in out
    assert not re.search(r"\d{4}", out)
    # Streamed, a spaced IBAN is cut at its own spaces; none of its groups may be released before the rest arrives.
    said = f"The bank returned this for the customer: {text} and nothing else was on file today."
    for cut in range(1, len(said)):
        stream = StreamMasker()
        assert stream.push(said[:cut]) + stream.push(said[cut:]) + stream.flush() == mask(said), cut


@pytest.mark.parametrize("key", ["member_id", "Member_ID__c", "memberId"])
def test_an_iban_under_a_member_id_key_is_masked(key: str) -> None:
    assert masked({key: "DE89370400440532013000"}) == {key: "[account]"}


def test_a_code_shaped_as_an_iban_that_fails_its_check_is_kept() -> None:
    assert mask("ref DE00370400440532013000") == "ref DE00370400440532013000"


@pytest.mark.parametrize(
    ("given", "shown"),
    [
        ("EIN: 12-3456789", "EIN: [tax ID]"),
        ("EIN 12-3456789", "EIN [tax ID]"),
        ("TIN__c: 12-3456789", "TIN__c: [tax ID]"),
        (json.dumps({"EIN__c": "12-3456789"}), json.dumps({"EIN__c": "[tax ID]"})),
    ],
)
def test_an_ein_or_tin_is_masked_as_a_tax_id(given: str, shown: str) -> None:
    assert mask(given) == shown


@pytest.mark.parametrize("key", ["EIN__c", "TIN__c"])
def test_an_ein_or_tin_key_is_masked_as_a_tax_id(key: str) -> None:
    assert masked({key: "12-3456789"}) == {key: "[tax ID]"}


# Decided 2026-12-18: case, ticket, order and invoice numbers stay readable, in every form a record is written.
@pytest.mark.parametrize("key", ["Case_Number__c", "Order_Number__c", "CASE_NUMBER__C", "Case number c"])
def test_a_crm_record_number_is_kept_in_every_form(key: str) -> None:
    assert masked({key: "00045120"}) == {key: "00045120"}
    assert mask(json.dumps({key: "00045120"})) == json.dumps({key: "00045120"})
    assert mask(f"{key}: 00045120") == f"{key}: 00045120"
    assert mask(f"{key} 00045120") == f"{key} 00045120"


@pytest.mark.parametrize("name", ["label", "name", "key", "field"])
def test_a_row_is_named_by_its_name_key_or_field(name: str) -> None:
    rows = [{name: "accountId", "value": "BUS-7781"}, {name: "Customer", "value": "Ann Lee"}]
    assert masked(rows) == [{name: "accountId", "value": "[account]"}, {name: "Customer", "value": "Ann Lee"}]


def test_a_short_value_is_masked_under_its_field_and_not_wherever_its_digits_appear() -> None:
    # A value 1 turned "1 of 12 items, total 1100" into "[account] of [account]2 items, total [account][account]00".
    read = {"accountId": {"value": 1, "citation": {"page": 1, "quote": "1 of 12 items, total 1100"}}}
    assert masked(read) == {
        "accountId": {"value": "[account]", "citation": {"page": 1, "quote": "1 of 12 items, total 1100"}}
    }
    # A quote that is the value itself is still masked.
    assert masked({"accountId": {"value": "BUS-7781", "quote": "BUS-7781"}})["accountId"]["quote"] == "[account]"


@pytest.mark.parametrize("cut", range(1, len(REPLY)))
def test_a_number_split_across_chunks_is_never_shown_in_part(cut: int) -> None:
    stream = StreamMasker()
    shown = stream.push(REPLY[:cut]) + stream.push(REPLY[cut:]) + stream.flush()
    assert shown == mask(REPLY)
    assert "6789" not in shown and "ann.lee" not in shown and "4401235567" not in shown and "555-0147" not in shown


@pytest.mark.parametrize(
    "written",
    [
        "+1 416 555 0143",
        "4111 1111 1111 1111",
        '{"ssn": "123 45 6789"}',
        '"The number that the customer gave us over the phone for the bank account number": "BUS-7781"',
        '{"account": "Chequing 4410 at the branch on Main Street, opened by the customer"}',
        "40590 4 4 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1 97164 88 02 68 0735 21168 1716 9137898170151",
    ],
)
def test_a_value_written_with_spaces_is_masked_wherever_the_reply_is_cut(written: str) -> None:
    said = f"Customer on file.\n- Reach them on {written}\n- Products: Mortgage LN-0048213, Chequing CHQ-1182."
    assert mask(said) != said
    for chunks in (re.findall(r"\S+\s*", said), *([said[:i], said[i:]] for i in range(1, len(said)))):
        stream = StreamMasker()
        assert "".join(stream.push(chunk) for chunk in chunks) + stream.flush() == mask(said), chunks


CASE_REPLY = "Grace has an open request about the trust account, see Case 00045120: Update the beneficiary today."


@pytest.mark.parametrize("cut", range(1, len(CASE_REPLY)))
def test_a_case_number_streamed_apart_from_its_word_stays_readable(cut: int) -> None:
    stream = StreamMasker()
    shown = stream.push(CASE_REPLY[:cut]) + stream.push(CASE_REPLY[cut:]) + stream.flush()
    assert shown == CASE_REPLY


class Tools:
    async def execute(
        self, tool: str, arguments: dict[str, Any], *, key: str, approval_token: str | None
    ) -> ToolOutcome:
        return ToolOutcome(True, RECORD)


def turn_model(seen: list[str]) -> ModelEndpoint:
    """Reads the customer, then answers with what it read; `seen` keeps every tool result the model was given."""

    def reply(messages: list[Json], tools: list[Json]) -> Answer:
        results = returned(messages, every=True)
        if not results:
            return Reply(tool_calls=[ToolCall("get_customer", {"id": "C-1001"})])
        seen.extend(json.dumps(r) for r in results)
        return REPLY

    # Small chunks, so numbers and the email arrive split.
    return model_on(reply, chunk=5)


async def turn(redact: bool) -> tuple[list[KernelEvent], list[str]]:
    seen: list[str] = []
    settings = replace(AgentSettings("ag_x", 1, [PromptFragment("You help.")], "test-model"), redact_pii=redact)
    req = TurnRequest("t1", "th1", settings, [READ], user_turn="Who is C-1001?")
    events = [e async for e in run_turn(req, KernelPorts(model=turn_model(seen), tools=Tools(), knowledge=None))]  # type: ignore[arg-type]
    return events, seen


async def test_what_a_turn_shows_is_masked_while_the_model_reads_the_real_values() -> None:
    events, seen = await turn(redact=True)
    streamed = "".join(e.delta for e in events if isinstance(e, TextDelta))
    [output] = [e.call.output for e in events if isinstance(e, ToolOutput)]
    finished = events[-1]
    assert isinstance(finished, TurnFinished)
    assert streamed == mask(REPLY) == finished.result.text
    assert output == {
        "name": "Ann Lee",
        "ssn": "[SSN]",
        "email": "[email]",
        "account": "[account]",
        "ssnLast4": "[SSN]",
        "accountIds": ["[account]", "[account]"],
    }
    assert finished.result.tool_calls[0].output == output
    # The model was given the record as it is, so it can chain on the account id.
    assert any("123-45-6789" in s and "4401235567" in s for s in seen)
    assert not any(isinstance(e, TextReplaced) for e in events)


async def test_with_the_setting_off_nothing_is_masked() -> None:
    events, _ = await turn(redact=False)
    finished = events[-1]
    assert isinstance(finished, TurnFinished) and finished.result.text == REPLY


class Knowledge:
    async def search(self, query: str, kb_ids: list[str]) -> list[Passage]:
        return [
            Passage("doc_1", "Customer notes", "Contact", "1", "Ann Lee, SSN 123-45-6789, ann.lee@example.com.", "kb_1")
        ]


async def test_a_cited_passage_is_masked_where_people_see_it() -> None:
    """Citations carried the passage text unmasked, in the stream and in the stored answer."""

    settings = replace(AgentSettings("ag_x", 1, [PromptFragment("You help.")], "test-model"), redact_pii=True)
    req = TurnRequest("t2", "th2", settings, [], user_turn="Who is Ann?", kb_ids=["kb_1"])
    cited = model_on(lambda messages, tools: "Ann's details are on file [1].", chunk=100)
    ports = KernelPorts(model=cited, tools=Tools(), knowledge=Knowledge())  # type: ignore[arg-type]
    events = [e async for e in run_turn(req, ports)]
    [ready] = [e for e in events if isinstance(e, CitationsReady)]
    finished = events[-1]
    assert isinstance(finished, TurnFinished)
    for cited in (ready.citations, finished.result.citations):
        assert [c.passage.text for c in cited] == ["Ann Lee, SSN [SSN], [email]."], cited
