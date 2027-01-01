"""Personal data masked in what people see: SSNs and their last four, card and account
numbers, emails and phone numbers. Names are not masked: no pattern finds them without a model call. A caller decides
what is shown; the real value stays wherever it is kept or sent on (an agent's model, a document type's examples).

A value is also masked by the name of its field, whatever it holds, a number included (`field_kind` says which names
count): a last four ("4471") or a lettered account id ("BUS-7781") matches no pattern on its own. The name is a JSON key
(an object under it has its identifiers masked), the label, name, key or field of a {label, value} row, or a key
written in text: JSON, a repr, key=value, an arrow, a table cell, a tab, XML, or a call worded "account_id CHQ-2219".

A record's own number is not personal data and is never masked (`_shown_as_is`): a case or ticket number under
CaseNumber or ticket_id, a record number after its words in text, and a Salesforce Account's id under AccountId. It is
kept the same in every shape a record is written. Any other value under an id is masked as it is in text.

A pattern is masked whole, never a part of it: streamed text is held back by HOLD characters and cut only at
whitespace, so a number arriving across two chunks is masked as one, and an email is never cut.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Mapping
from functools import lru_cache
from itertools import pairwise
from typing import Any, cast

# Longer than the longest pattern that may contain a space: a spaced IBAN, up to 34 characters in groups of four.
HOLD = 48

# Every part is bounded so the search stays linear in long text with no address in it: the name before the @ reads up to
# 64 characters (the longest a mailbox name may be), each domain label up to 63, at most 8 labels and a top level of 24
# letters, and the whole domain at most 255 characters (RFC 5321, RFC 1035).
_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]{1,64}@(?=[A-Za-z0-9.-]{1,255}(?![A-Za-z0-9.-]))(?:[A-Za-z0-9-]{1,63}\.){1,8}[A-Za-z]{2,24}"
)
_SSN = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_CARD = re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")
_PHONE = re.compile(r"(?<![\d+])(?:\+\d{1,3}[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?!\d)")
# A digit run long enough to be an account number and too long to be an amount, a year or a date. A run glued to letters
# or an underscore is part of an id (fil_13cf059e9367473281ca9d...), never a number on its own: ids are not masked.
_ACCOUNT = re.compile(r"(?<![\w,.])\d{8,17}(?![\w,.])")
# An IBAN (ISO 13616): a country, two check digits and 11 to 30 letters or digits, written whole or in groups of four.
# Masked whole under any name, a member id included, when its mod-97 check holds, so a code of the same shape is kept.
_IBAN = re.compile(r"(?<![\w-])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?(?![\w-])")
# The digits after an SSN, card or account word ("SSN ending 6789", "account no. 4410", "card ****4410").
_WORDS = r"(?i)\b(ssn|social security(?: number)?|account|acct|card)\b"
_BETWEEN = r"((?:\s+(?:number|no\.?|#|ending|ends|in|with))*\s*[:#]?\s*\**)"
_TAIL = re.compile(_WORDS + _BETWEEN + r"(\d{4,17})\b")
# A record's number named as one ("Case 00045120", "order no. 1234567890"), also as a tool writes the name
# ("case_number 00045120", "CaseNumber": "00045120", <CaseNumber>00045120</CaseNumber>): eight digits is a Salesforce
# case number, not an account, so the digits after these words are left as they are.
_RECORD_WORDS = (
    r"(?i)\b(?:case|ticket|order|invoice)(?:[\s_-]{0,3}(?:number|num|no\.?|id))?(?:__p?c| p?c\b)?"
    r"[\"']?\s*(?:[:=#>]|->|=>)?\s*[\"']?"
)
_RECORD = re.compile(_RECORD_WORDS + r"(?=\d)")
_OPEN_RECORD = re.compile(_RECORD_WORDS + r"$")
# The same words still waiting for their digits at the end of released text: a cut must come before them.
_OPEN_TAIL = re.compile(_WORDS + _BETWEEN + r"$")
# A field name still waiting for its value at the end of released text ("ssnLast4": , Tax ID ).
# A bare field name reads up to 64 characters: an unbounded \w* is tried from every letter of a long word with no
# separator after it, which takes time that grows with the square of its length.
# An unquoted value after a field name: a dashed SSN, a lettered id, or digits in groups as a card number is written.
_BARE = r"-?[A-Za-z]{0,6}-?\d[\w.-]*(?: \d[\d-]*)*"
_OPEN_KEYED = re.compile(
    r"""(?:(["'])([A-Za-z][\w .]*?)\1|()([A-Za-z]\w{0,63}))(?:\s*(?:[:=|]|->|=>|→)\s*|\t+)"""
    r"""(?:["']?|\[[^\[\]{}\n]*|""" + _BARE + r""" ?|[A-Za-z][\w.-]* ?)$"""
)
# A field's name written in words or as a field before its value ("Account id", "Tax_ID__c", "Account__r.Tax_ID__c",
# "SSN__Last4__c"): up to seven runs of letters and digits split by spaces, underscores or dots. What it names is read
# by `_words`, the reader every other route uses. The name holds a kind word (account, tax, ssn...), with only
# underscores or dots before it, so a word of prose with none is refused within its own letters: logging masks long
# texts. Each run is bounded and must end at a split.
# The kind word starts its run or a capital after a small letter or digit (TaxId, bankAccount), as `_name_words` splits.
_KIND_RUN = (
    r"(?=[A-Za-z])(?:[A-Za-z0-9]{1,63}?(?<=[a-z0-9])(?=[A-Z]))?(?i:ssn|social|account|acct|iban|card|tax|ein|tin)"
    r"[A-Za-z0-9]{0,64}+"
)
# Runs are possessive: a run of letters ends only at a split, so giving letters back never finds a match.
_LABEL_NAME = (
    r"(?:[A-Za-z][A-Za-z0-9]{0,63}+[_.]{1,4}){0,6}"
    + _KIND_RUN
    + r"(?:[\s_.]{1,4}[A-Za-z0-9]{1,64}+){0,6}?(?![A-Za-z0-9])"
)
_LABEL_SEP = r"(\.?\s*(?:[:#|]|->|=>|→)?\s*)"
_OPEN_LABELLED = re.compile(r"\b(" + _LABEL_NAME.replace("{0,6}?", "{0,6}") + r")" + _LABEL_SEP + r"$")


def _name_words(name: str) -> list[str]:
    """The words of a field's name: camelCase, snake_case, spaced or upper case ("ssnLast4", "account_id", "Account
    id", "IBANNumber" as IBAN and Number). One pass over the name: a regex with a run of capitals before a lookahead
    backtracks over every capital, quadratic in a name of many."""
    out: list[str] = []
    i, n = 0, len(name)
    while i < n:
        c = name[i]
        j = i + 1
        if c.isdecimal():
            while j < n and name[j].isdecimal():
                j += 1
        elif "A" <= c <= "Z":
            while j < n and "A" <= name[j] <= "Z":
                j += 1
            if j < n and "a" <= name[j] <= "z":
                if j - i > 1:
                    # The last capital starts the next word ("IBANNumber").
                    out.append(name[i : j - 1])
                    i = j - 1
                    continue
                while j < n and "a" <= name[j] <= "z":
                    j += 1
        elif "a" <= c <= "z":
            while j < n and "a" <= name[j] <= "z":
                j += 1
        else:
            i = j
            continue
        out.append(name[i:j])
        i = j
    return out


# The word a name starts its identifier with, and what is shown in place of the value.
_KINDS = {
    "account": "[account]", "acct": "[account]", "iban": "[account]", "card": "[card]", "tax": "[tax ID]",
    "taxpayer": "[tax ID]", "ein": "[tax ID]", "tin": "[tax ID]",
}  # fmt: skip
# Kinds that name the identifier on their own (account, bankAccount, debitCard, iban, EIN); a bare "tax" is an amount.
_ALONE = frozenset({"account", "acct", "iban", "card", "ein", "tin"})
# The words that may follow it: the name says the value identifies the account, card or taxpayer.
_ID_WORDS = frozenset(
    {
        "id", "ids", "number", "numbers", "num", "no", "nr", "last", "4", "four", "digits", "ein", "tin", "ref",
        "reference", "code", "key", "token",
    }
)  # fmt: skip
# What a bare `account` says when it names which account a connection signs in with, not an identifier: tools-service's
# "account": "team" or "own" (a connection's health, a reconnect refusal). Under an identifier word it is still masked.
_ACCOUNT_SORTS = frozenset({"team", "own"})
# Plural identifier words: an object under such a name (accountIds: {checking: ...}) holds only identifiers.
_PLURAL = frozenset({"ids", "numbers"})
# The words a lower case name with no break is read as ("accountid", "ssnlast4"), longest first.
_GLUED = sorted({"ssn", *_KINDS, *_ID_WORDS}, key=len, reverse=True)
# A key written in text with its value: JSON ("ssnLast4": "4471"), a Python repr ('accountId': 'BUS-7781'), key=value,
# an arrow, a table cell or a tab. An unquoted value is taken whole (_BARE), so a dashed SSN or a spaced card number is
# never masked in part; one with no digit is taken only as a word after a separator, never a null, true or false.
_SEP = r"(?:\s*(?:[:=|]|->|=>|→)\s*|\t+)"
_WORD_VALUE = r"(?!(?i:null|none|true|false|undefined)\b)[A-Za-z][\w.-]*"
_KEYED = re.compile(
    r"""(?:(["'])([A-Za-z][\w .]*?)\1|()([A-Za-z]\w{0,63}))("""
    + _SEP
    + r""")(?:(["'])([^"'\n]*)\6|("""
    + _BARE
    + r"|"
    + _WORD_VALUE
    + r""")|\[([^\[\]{}\n]*)\])"""
)
# XML: <accountId>BUS-7781</accountId>.
_XML = re.compile(r"<([A-Za-z][\w.-]*)(\s[^<>]*)?>([^<>]*)</\1>")
_OPEN_NAME = re.compile(r"""["']([A-Za-z][\w .]*)["']?\s*$|\b([A-Za-z]\w*)\s*$""")
# A tag still open, inside its attributes or before its closing tag.
_OPEN_XML = re.compile(r"<([A-Za-z][\w.-]*)(?:\s[^<>]*)?(?:>[^<>]*)?$")
# A quoted value still open after its key: it may hold spaces ("ssn": "123 45 6789").
_OPEN_QUOTED = re.compile(r"""(?:(["'])([A-Za-z][\w .]*?)\1|()([A-Za-z]\w{0,63}))""" + _SEP + r"""["'][^"'\n]*$""")
# A quoted text still open, which may become a key: a key may start with other words than its kind ("Bank Account
# Number").
_OPEN_QUOTE = re.compile(r"""(?<!\w)["'][A-Za-z][\w .]*$""")
# Where streamed text may be cut: after whitespace, never between two groups of digits, which may be one number.
_CUTS = re.compile(r"(?<=\s)(?=[\s\S])(?!(?<=[\d)] )[\d+(])")
# One item of a list written in text: a quoted text or a number.
_ITEM = re.compile(r"""(["'])[^"'\n]*\1|-?\d[\d.]*""")
# The name in words before the value, as a field is labelled in a sentence ("Account id BUS-7781", "Tax ID 98-7654321")
# or a call is worded ("place_hold: account_id CHQ-2219", "Tax_ID__c 98-7654321"); the value holds a digit, so prose
# about the field is kept. Which names count is `_labels`.
_LABELLED = re.compile(r"\b(" + _LABEL_NAME + r")" + _LABEL_SEP + r"([A-Za-z]{0,12}-?\d[\w-]*)")


# A CRM custom field's suffix: Salesforce ends a field's name in __c (a person account's in __pc, a relation in __r, in
# any case), also inside a dotted path (Account__r.Tax_ID__c). It is not a word of the name: read as one, the "c"
# follows the identifier word and the name no longer says it holds one, so Tax_ID__c showed in full. A package's
# namespace (acme__Tax_ID__c, SSN__Last4__c) stays a word: the kind is found at any word, and dropping the part before
# "__" would drop SSN from SSN__Last4__c.
_CRM_SUFFIX = re.compile(r"(?i)__(?:c|pc|r)(?=$|[._])")
# The same suffix as a task's review words the field ("Tax id c", "tax id c 98-7654321"): a last word of its own after
# the name. It still marks a custom field, so "Account c" keeps an Account's record id as Account__c does.
_SPOKEN_CRM_SUFFIX = re.compile(r"(?i)(?<=[a-z0-9]) (?:c|pc|r)$")


def _crm_field(name: str) -> bool:
    return _CRM_SUFFIX.search(name) is not None or _SPOKEN_CRM_SUFFIX.search(name) is not None


def _words(name: str) -> list[str]:
    """The words of a field name, a lower case word with no break read by the words it is made of ("accountid")."""
    return list(_word_tuple(name))


# Cached: logging masks long texts in which the same few field names come back thousands of times.
@lru_cache(maxsize=4096)
def _word_tuple(name: str) -> tuple[str, ...]:
    name = _SPOKEN_CRM_SUFFIX.sub("", _CRM_SUFFIX.sub("_", name))
    words: list[str] = []
    for word in (w.lower() for w in _name_words(name)):
        parts: list[str] = []
        rest = word
        while rest:
            part = next((g for g in _GLUED if rest.startswith(g)), None)
            if part is None:
                break
            parts.append(part)
            rest = rest[len(part) :]
        words.extend(parts if not rest and len(parts) > 1 else [word])
    return tuple(words)


def field_kind(name: str) -> str | None:
    """What a value under the field `name` is shown as when the name says it is personal data: [SSN], [account],
    [card] or [tax ID]; None for any other name. A name says so when it holds "ssn", or "account", "acct", "iban",
    "card", "tax" or "taxpayer" followed only by identifier words (id, ids, number, no, last 4, ref, code, key, token),
    or account, acct, iban or card alone: ssnLast4, accountIds, account_number, accountid, bankAccount, debitCard,
    card_token, taxId. A name that only mentions one (accountName, accountCount, cards, card_limit, tax) does not, so
    chat's cards and a tax amount stay readable. In text, a value with no digit is taken as the value only after a
    separator, so prose about a field is kept."""
    words = _words(name)
    if "ssn" in words or ("social", "security") in pairwise(words):
        return "[SSN]"
    for i, word in enumerate(words):
        rest = words[i + 1 :]
        if word in _KINDS and (rest or word in _ALONE) and all(w in _ID_WORDS for w in rest):
            return _KINDS[word]
    return None


def says_which_account(name: str, value: object) -> bool:
    """Whether `value` under the field `name` names which account is used (team, own) rather than identifying one: a
    bare account name with one of those words."""
    return isinstance(value, str) and value.lower() in _ACCOUNT_SORTS and _words(name) in (["account"], ["acct"])


# A Salesforce Account's id: the key prefix 001 every Account has, 15 characters with a 0 reserved in the sixth place,
# or 18 with a checksum in A-Z0-5. An `AccountId` names the CRM record, not a bank account, and the next call needs it
# as it is. A number with no letter is an account number, and an IBAN or a lettered account number does not start 001.
_ACCOUNT_RECORD_ID = re.compile(r"001[A-Za-z0-9]{2}0[A-Za-z0-9]{9}(?:[A-Z0-5]{3})?")
# A value shaped as an id: one run of letters, digits, dots, dashes and underscores.
_ID_SHAPED = re.compile(r"[A-Za-z0-9][\w.-]{0,127}")
# The record words a field's name may start with when it holds that record's number or id (CaseNumber, ticket_id).
_RECORD_NAMES = frozenset({"case", "ticket", "order", "invoice"})


# A Salesforce record id of any object: 15 characters with a 0 reserved in the sixth place, or 18 with the checksum
# Salesforce adds (each five characters give one letter of A-Z0-5, a bit per capital).
_SALESFORCE_ID = re.compile(r"[A-Za-z0-9]{5}0[A-Za-z0-9]{9}")
_CHECKSUM_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ012345"


def _is_salesforce_id(value: str) -> bool:
    if len(value) not in (15, 18) or value.isdecimal() or _SALESFORCE_ID.fullmatch(value[:15]) is None:
        return False
    check = "".join(
        _CHECKSUM_LETTERS[sum(1 << i for i, c in enumerate(value[k : k + 5]) if "A" <= c <= "Z")] for k in (0, 5, 10)
    )
    return len(value) == 15 or value[15:] == check


# A CRM field named for a number (Account_Number__c, Bank_Account__c, IBAN__c, Tax_ID__c) holds that number even when
# it has the shape of a record id, so only other CRM fields keep a record id.
_NAMES_A_NUMBER = frozenset(
    {"number", "num", "no", "nr", "iban", "bank", "tax", "taxpayer", "ein", "tin", "ssn", "social", "routing", "card"}
)


def _is_account_record_id(name: str, value: object) -> bool:
    """Whether `value` is a CRM record's own id, which the next call needs as it is: a Salesforce record id under a
    custom field or relation (Account__c, Customer_Account__c, Account__r.Id), or an Account's id under AccountId. Any
    other value under those names (a bank number, an IBAN, an id with a wrong checksum) is masked; under
    accountNumber or acct_no the same shape is a number a bank account may hold."""
    if not isinstance(value, str) or value.isdecimal():
        return False
    if _crm_field(name):
        return _is_salesforce_id(value) and not _NAMES_A_NUMBER.intersection(_words(name))
    return _ACCOUNT_RECORD_ID.fullmatch(value) is not None and _words(name) in (["account", "id"], ["acct", "id"])


def _names_a_record_number(name: str) -> bool:
    """Whether the field `name` holds a record's own number: a record word with identifier words after it (CaseNumber,
    ticket_id, orderNo). A plain id (id, customer_id, ContactId) does not say so: a digit run under it is as likely an
    account number as a record's, and is masked as it is in text."""
    words = _words(name)
    if not words or field_kind(name) is not None:
        return False
    return any(
        w in _RECORD_NAMES and words[i + 1 :] and all(x in _ID_WORDS for x in words[i + 1 :])
        for i, w in enumerate(words)
    )


def _kept_id(value: object) -> bool:
    """Whether `value`, under a field that names a record's number, is shown as it is: one id-shaped run that no
    pattern reads as an SSN, card, phone or email."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        return False
    text = str(value)
    return _ID_SHAPED.fullmatch(text) is not None and not any(p.fullmatch(text) for p in (_SSN, _CARD, _PHONE, _EMAIL))


def _shown_as_is(name: str, value: object) -> bool:
    """Whether `value` under the field `name` is a record's own id or number, and so shown whole: an Account's id under
    AccountId, a case or ticket number under CaseNumber. Every route that masks (a key, a {label, value} row, an object
    under Account, XML, a labelled text) asks this, so they cannot disagree."""
    return _is_account_record_id(name, value) or (_names_a_record_number(name) and _kept_id(value))


def names_an_id(name: str) -> bool:
    """Whether the field `name` ends in an identifier word (memberId, caller_id, orderRef)."""
    words = _words(name)
    return bool(words) and words[-1] in _ID_WORDS


# The words that say a number under the name may be an account, card, tax or social security number.
_KIND_WORDS = frozenset({*_KINDS, "ssn", "social"})


def may_name_an_account(name: str) -> bool:
    """Whether the field `name` holds a word for an account, card, tax or social security number, whatever its other
    words are ("Account holder and number", "IBAN/BIC code"), and is not a record's own number ("Tax invoice
    number"). Wider than `field_kind`, which says the whole value is one."""
    return not _KIND_WORDS.isdisjoint(_words(name)) and not _names_a_record_number(name)


def _keyed(m: re.Match[str]) -> str:
    key = m.group(2) if m.group(2) is not None else m.group(4)
    shown = field_kind(key)
    if shown is None:
        return m.group(0)
    if _shown_as_is(key, m.group(7) or m.group(8)):
        return m.group(0)
    quote_key = m.group(1) or ""
    name = f"{quote_key}{key}{quote_key}{m.group(5)}"
    if m.group(9) is not None:
        items = _ITEM.sub(lambda i: f"{i.group(1)}{shown}{i.group(1)}" if i.group(1) else f'"{shown}"', m.group(9))
        return f"{name}[{items}]"
    if not (m.group(7) or m.group(8)) or says_which_account(key, m.group(7) or m.group(8)):
        return m.group(0)
    quote = m.group(6) or quote_key
    return f"{name}{quote}{shown}{quote}"


def _keyed_values(text: str) -> str:
    """`text` with each value written after a personal data field name replaced (`_keyed`). A match under any other
    name gives back only its name, so a field written as its value ("customer: accountId: ABCDEFG") is still read."""
    out: list[str] = []
    pos = 0
    while (m := _KEYED.search(text, pos)) is not None:
        key = m.group(2) if m.group(2) is not None else m.group(4)
        loose = (m.group(8) is not None and not re.search(r"\d", m.group(8))) or "|" in m.group(5) or "\t" in m.group(5)
        # A word with no digit, or a table cell or a tab after the name, is its value only when the name says it is an
        # identifier (accountId: ABCDEFG); after a name alone it is prose or a heading ("the account: it has").
        if field_kind(key) is None or (loose and not any(w in _ID_WORDS for w in _words(key))):
            out.append(text[pos : m.end(5)])
            pos = m.end(5)
            continue
        out.append(text[pos : m.start()] + _keyed(m))
        pos = m.end()
    return "".join(out) + text[pos:]


def _xml(m: re.Match[str]) -> str:
    shown = field_kind(m.group(1))
    if shown is None or not m.group(3).strip() or _shown_as_is(m.group(1), m.group(3).strip()):
        return m.group(0)
    return f"<{m.group(1)}{m.group(2) or ''}>{shown}</{m.group(1)}>"


def _labels(name: str, sep: str) -> bool:
    """Whether `name`, written before a value with `sep` between, labels it: the name says personal data
    (`field_kind`) and ends in an identifier word ("account id"), is a CRM custom field (Bank_Account__c), or is
    followed by "#". A kind word alone in a sentence ("the card 2 days ago") does not."""
    words = _words(name)
    return bool(words) and (words[-1] in _ID_WORDS or _crm_field(name) or "#" in sep)


def _labelled(m: re.Match[str]) -> str:
    shown = field_kind(m.group(1))
    if shown is None or not _labels(m.group(1), m.group(2)) or _shown_as_is(m.group(1), m.group(3)):
        return m.group(0)
    return f"{m.group(1)}{m.group(2)}{shown}"


# The words a name may still be completed from into a label: a kind word, an SSN's words.
_LABEL_STARTS = frozenset({*_KINDS, "ssn", "social", "security"})


def _may_label(name: str) -> bool:
    """Whether `name`, at the end of released text, may be a label whose value has not arrived: its last kind word is
    followed only by identifier words ("Tax", "Tax_ID__c", "account number")."""
    words = _words(name)
    last = max((i for i, w in enumerate(words) if w in _LABEL_STARTS), default=None)
    return last is not None and all(w in _ID_WORDS for w in words[last + 1 :])


def _iban(m: re.Match[str]) -> str:
    code = m.group(0).replace(" ", "")
    if not 15 <= len(code) <= 34:
        return m.group(0)
    digits = "".join(str(int(c, 36)) for c in code[4:] + code[:4])
    return "[account]" if int(digits) % 97 == 1 else m.group(0)


def mask(text: str) -> str:
    """`text` with each pattern replaced by what it is: [email], [SSN], [card], [phone], [account], or the digits after
    an SSN, account or card word as ••••; a value written after a field name that names personal data is replaced
    whole ([tax ID] for a taxpayer's)."""
    text = _keyed_values(text)
    text = _XML.sub(_xml, text)
    text = _IBAN.sub(_iban, text)
    text = _EMAIL.sub("[email]", text)
    text = _SSN.sub("[SSN]", text)
    text = _CARD.sub("[card]", text)
    text = _PHONE.sub("[phone]", text)
    text = _TAIL.sub(lambda m: f"{m.group(1)}{m.group(2)}••••", text)
    kept = {m.end() for m in _RECORD.finditer(text)}
    text = _ACCOUNT.sub(lambda m: m.group(0) if m.start() in kept else "[account]", text)
    # Last, so a number the patterns above mask whole (a spaced card number) is not cut at its first space.
    return _LABELLED.sub(_labelled, text)


# The names a row ({label, value}) is named by: a form's label, a record's name, key or field.
_ROW_NAMES = ("label", "name", "key", "field")


def _row_name(row: dict[Any, Any]) -> str | None:
    """What a {label, value} row's value is shown as, by the first of its names that names personal data."""
    if "value" not in row or _row_keeps_value(row):
        return None
    for k in _ROW_NAMES:
        if isinstance(name := row.get(k), str) and (shown := field_kind(name)) is not None:
            return None if says_which_account(name, row["value"]) else shown
    return None


def _row_keeps_value(row: dict[Any, Any]) -> bool:
    """Whether a {label, value} row is a record's own id or number (AccountId, Case Number), as a card's fields are.
    A row carries up to four names, and a name that says the value is personal data (an SSN label over a CaseNumber
    key) wins: the value is kept only when no name in the row says so."""
    if "value" not in row:
        return False
    names = [n for k in _ROW_NAMES if isinstance(n := row.get(k), str)]
    return any(_shown_as_is(n, row["value"]) for n in names) and not any(
        field_kind(n) is not None and not _shown_as_is(n, row["value"]) for n in names
    )


def masked(
    value: Any,
    key: str | None = None,
    *,
    keep: frozenset[str] = frozenset(),
    text: Callable[[str], str] = mask,
    hidden: Callable[[str, Any], Any] | None = None,
) -> Any:
    """A JSON value as people see it: every string in it masked (`text`, `mask` by default), and every value under a
    field whose name names personal data (`field_kind`) replaced whole, a number included; `key` is the name of the
    field `value` sits under. A {label, value} row is named by its label (or its name, key or field). A true or false,
    a null and an empty text are left: they say nothing. This is the one walk of JSON by key: every reader that masks
    one calls it.

    `keep` names the fields of the top object whose text is shown as it is (a task's ids and state); below the top it
    names nothing, so a tool input's own `id` or `status` is masked like any other value. `hidden`, given a field name
    and its value, returns what is shown in its place (a log's secrets) or None to mask it as usual."""
    return _walk(value, key, keep, text, hidden)


def _walk(
    value: Any,
    key: str | None,
    keep: frozenset[str],
    text: Callable[[str], str],
    hidden: Callable[[str, Any], Any] | None,
) -> Any:
    if key and _shown_as_is(key, value):
        return value
    shown = field_kind(key) if key else None
    if shown is not None and not says_which_account(key or "", value):
        return _whole(value, shown, key or "", text, hidden)
    if shown is not None:
        return value
    if isinstance(value, str):
        return text(value)
    if isinstance(value, int) and not isinstance(value, bool) and key and names_an_id(key):
        # A JSON number is not text, but the text reader masks its digits: a memberId of 123456789 is an account number.
        read = text(str(value))
        return value if read == str(value) else read
    if isinstance(value, list | tuple | set | frozenset):
        return [_walk(v, key, frozenset(), text, hidden) for v in cast(list[Any], value)]
    if isinstance(value, Mapping):
        row = cast(dict[Any, Any], value)
        named = _row_name(row)
        record_id = _row_keeps_value(row)
        out: dict[Any, Any] = {}
        for k, v in row.items():
            name = str(k)
            if hidden is not None and (instead := hidden(name, v)) is not None:
                out[k] = instead
            elif (name in keep and not isinstance(v, Mapping | list)) or (record_id and k == "value"):
                out[k] = v
            elif named is not None and k == "value":
                out[k] = _whole(v, named, name, text)
            else:
                out[k] = _walk(v, name, frozenset(), text, hidden)
        if isinstance(out.get("quote"), str):
            out["quote"] = _row_quote(row, out["quote"], None)
        return out
    return value


class _Hidden:
    """What `hidden` shows in place of a field inside a personal data field's object, kept apart from its masking."""

    def __init__(self, shown: Any) -> None:
        self.shown = shown


# Where an object under a personal data field holds that field's value: a field as a document read records it.
_CELL_VALUES = ("value", "extractedValue")
# What each reader read, and what the judge chose, when the readers disagreed on a field (a document read's `reads`).
_READ_SIDES = ("first", "second", "judge")
# The fewest characters a value has to have to be looked for inside a longer text (a cell's reason, a row's quote).
# A shorter one is any number, and cutting it out of "1 of 12 items" would unmake the text.
_INSIDE_MIN = 4


def _scalar(value: Any) -> bool:
    return isinstance(value, str | int | float) and not isinstance(value, bool) and str(value).strip() != ""


def _reals(cell: Mapping[Any, Any]) -> set[str]:
    """Every real value a document read's field holds: the value, the value read, what each reader read, and each
    value the page shows crossed out (`struck`), which was the field's value before."""
    sides = cell.get("reads")
    held = [cell.get(k) for k in _CELL_VALUES]
    if isinstance(struck := cell.get("struck"), list):
        held += cast("list[Any]", struck)
    if isinstance(sides, Mapping):
        side_map = cast("Mapping[Any, Any]", sides)
        held += [side_map.get(k) for k in _READ_SIDES]
    return {str(v).strip() for v in held if _scalar(v)}


def _inside(text: str, real: set[str], shown: str) -> str:
    """`text` with each of `real` of `_INSIDE_MIN` characters or more that stands alone in it (no letter or digit
    against it) replaced by `shown`: the reason a reader gave, or the line a row was read from, names the value."""
    for one in sorted((r for r in real if len(r) >= _INSIDE_MIN), key=len, reverse=True):
        text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(one)}(?![A-Za-z0-9])", lambda _: shown, text)
    return text


def _row_quote(row: Mapping[Any, Any], quote: str, whole: str | None) -> str:
    """A list row's quote (the line its cells were read from) without the real values of its personal data cells:
    those under a name `field_kind` says so for, or every cell when the list is `whole`ly personal data."""
    cells = row.get("cells")
    if not isinstance(cells, Mapping):
        return quote
    for name, cell in cast(Mapping[Any, Any], cells).items():
        kind = whole or field_kind(str(name))
        if kind is not None and isinstance(cell, Mapping):
            quote = _inside(quote, _reals(cast(Mapping[Any, Any], cell)), kind)
    return quote


def _read_sides(
    reads: Mapping[Any, Any],
    real: set[str],
    shown: str,
    text: Callable[[str], str],
    hidden: Callable[[str, Any], Any] | None,
) -> dict[Any, Any]:
    """A personal data field's `reads`: each reader's value replaced whole, and the doubts (text about this field) with
    its real values taken out."""
    out: dict[Any, Any] = {}
    for k, v in reads.items():
        if k in _READ_SIDES:
            out[k] = shown if _scalar(v) else v
        elif isinstance(v, list):
            out[k] = [
                _inside(_walk(d, str(k), frozenset(), text, hidden), real, shown) if isinstance(d, str) else d
                for d in cast("list[Any]", v)
            ]
        else:
            out[k] = _walk(v, str(k), frozenset(), text, hidden)
    return out


def _listed(
    rows: list[Any], shown: str, key: str, text: Callable[[str], str], hidden: Callable[[str, Any], Any] | None
) -> list[Any]:
    """The rows of a list read under a personal data field: every cell is masked as the field's own object is, and a
    row's quote has the real values of its cells taken out."""
    out: list[Any] = []
    for one in rows:
        if not isinstance(one, Mapping):
            out.append(_walk(one, "rows", frozenset(), text, hidden))
            continue
        row = cast(dict[Any, Any], one)
        shown_row = {
            k: _whole(v, shown, key, text, hidden)
            if k == "cells" and isinstance(v, Mapping)
            else _walk(v, str(k), frozenset(), text, hidden)
            for k, v in row.items()
        }
        if isinstance(shown_row.get("quote"), str):
            shown_row["quote"] = _row_quote(row, shown_row["quote"], shown)
        out.append(shown_row)
    return out


def _whole(
    value: Any,
    shown: str,
    key: str,
    text: Callable[[str], str] = mask,
    hidden: Callable[[str, Any], Any] | None = None,
) -> Any:
    """A personal data field's value with each scalar in it replaced by `shown`. An object in it keeps what is not an
    identifier (a list of accounts holds names and balances too): a field named by identifier words alone (account.id,
    ssn.last4) is masked as the field, and under a plural name (accountIds) every field is. An object holding the
    field's value under `value` (a document read's field: its value, the value read, its confidence and the page quote)
    has that value replaced, and a text in it that is the value itself (a quote of it alone); the value is never
    replaced as a part of a longer text, where it may be any number. The exceptions are the texts that are about this
    field alone: its `reason`, `reads.doubts` and `citation.quote` lose any real value of `_INSIDE_MIN` characters or
    more that stands alone in them, each value the page shows crossed out (`struck`) is replaced whole, each reader's
    value in `reads` is replaced whole, and a group's `fields` and a list's `rows` are
    masked as an object under the field is."""
    if value is None or isinstance(value, bool) or value == "":
        return value
    if isinstance(value, str | int | float):
        return shown
    if isinstance(value, list | tuple | set | frozenset):
        return [_whole(v, shown, key, text, hidden) for v in cast(list[Any], value)]
    row = cast(dict[Any, Any], value)
    if hidden is not None:
        row = {k: v if (instead := hidden(str(k), v)) is None else _Hidden(instead) for k, v in row.items()}
    if "value" not in row:
        every = bool(_PLURAL & set(_words(key)))
        return {
            k: v.shown
            if isinstance(v, _Hidden)
            # The object's own name and the field's make the name a record is written under (Account.Id is AccountId).
            else v
            if _shown_as_is(f"{key}_{k}", v)
            else _whole(v, shown, key, text, hidden)
            if every or all(w in _ID_WORDS for w in _words(str(k)))
            else _walk(v, str(k), frozenset(), text, hidden)
            for k, v in row.items()
        }
    real = _reals(row)
    out: dict[Any, Any] = {}
    for k, v in row.items():
        if isinstance(v, _Hidden):
            out[k] = v.shown
        elif k in _CELL_VALUES:
            out[k] = _whole(v, shown, key, text, hidden)
        elif k == "reads" and isinstance(v, Mapping):
            out[k] = _read_sides(cast(Mapping[Any, Any], v), real, shown, text, hidden)
        elif k == "reason" and isinstance(v, str):
            out[k] = _inside(_walk(v, str(k), frozenset(), text, hidden), real, shown)
        elif k == "struck" and isinstance(v, list):
            out[k] = [shown if _scalar(one) else one for one in cast("list[Any]", v)]
        elif k == "citation" and isinstance(v, Mapping):
            # The quote is the line the value was read from, so the value stands in it among other words.
            cited = cast("dict[Any, Any]", _walk(v, str(k), frozenset(), text, hidden))
            if isinstance(cited.get("quote"), str):
                cited["quote"] = _inside(cited["quote"], real, shown)
            out[k] = _quoted(cited, real, shown)
        elif k == "fields" and isinstance(v, Mapping):
            out[k] = _whole(v, shown, key, text, hidden)
        elif k == "rows" and isinstance(v, list):
            out[k] = _listed(cast(list[Any], v), shown, key, text, hidden)
        else:
            out[k] = _quoted(_walk(v, str(k), frozenset(), text, hidden), real, shown)
    return out


def _quoted(value: Any, real: set[str], shown: str) -> Any:
    """`value` with every text in it that is one of `real` alone replaced by `shown`."""
    if isinstance(value, str):
        return shown if value.strip() in real else value
    if isinstance(value, list):
        return [_quoted(v, real, shown) for v in cast(list[Any], value)]
    if isinstance(value, dict):
        return {k: _quoted(v, real, shown) for k, v in cast(dict[Any, Any], value).items()}
    return value


# Everything `mask` writes in place of a pattern.
PLACEHOLDERS = ("[email]", "[SSN]", "[card]", "[phone]", "[account]", "[tax ID]", "••••")


def holds_placeholder(text: str) -> bool:
    """Whether `text` has a placeholder where `mask` took personal data out: the real value is not in it."""
    return any(p in text for p in PLACEHOLDERS)


def only_placeholder(value: Any) -> bool:
    """Whether `value`, or a value anywhere inside it, is nothing but a placeholder: it stands for data that is not
    there, unlike text that mentions one."""
    if isinstance(value, str):
        return value.strip() in PLACEHOLDERS
    if isinstance(value, dict):
        return any(only_placeholder(v) for v in cast(dict[Any, Any], value).values())
    return isinstance(value, list) and any(only_placeholder(v) for v in cast(list[Any], value))


def _opened(released: str) -> int | None:
    """Where text about to be released ends on a word or field name still waiting for its value, else None: the
    earliest such start, so a quote or a bracket before a name is held with it."""
    starts = [
        m.start() for m in (_OPEN_TAIL.search(released), _OPEN_RECORD.search(released)) if m is not None
    ]  # fmt: skip
    if (label := _OPEN_LABELLED.search(released)) is not None and _may_label(label.group(1)):
        starts.append(label.start())
    if (quote := _OPEN_QUOTE.search(released)) is not None:
        starts.append(quote.start())
    named = ((_OPEN_KEYED, (2, 4)), (_OPEN_QUOTED, (2, 4)), (_OPEN_XML, (1,)), (_OPEN_NAME, (1, 2)))
    for pattern, groups in named:
        m = pattern.search(released)
        if m is not None and field_kind(next((g for g in (m.group(i) for i in groups) if g), "")) is not None:
            starts.append(m.start())
    return min(starts, default=None)


class StreamMasker:
    """Masks streamed text without ever showing part of a pattern. Text is released up to the last cut that is at least
    HOLD characters back from the end, before anything still open, and where the two halves read as the whole does; the
    rest at `flush`. A cut that fails is not tried again, so the work grows with the length of the text."""

    def __init__(self) -> None:
        self.reset()

    def push(self, delta: str) -> str:
        at = len(self.pending)
        self.pending += delta
        self.cuts += [m.start() for m in _CUTS.finditer(self.pending, at)]
        fits = bisect_right(self.cuts, len(self.pending) - HOLD)
        if fits == 0 or self.cuts[fits - 1] <= self.tried:
            return ""
        if (opened := _opened(self.pending[: self.cuts[-1]])) is not None:
            fits = bisect_right(self.cuts, opened, hi=fits)
        if fits == 0 or (cut := self.cuts[fits - 1]) <= self.tried:
            return ""
        out, rest = mask(self.pending[:cut]), self.pending[cut:]
        if out + mask(rest) != mask(self.pending):
            self.tried = cut
            return ""
        self.pending, self.cuts, self.tried = rest, [c - cut for c in self.cuts[fits:]], 0
        return out

    def flush(self) -> str:
        out = mask(self.pending)
        self.reset()
        return out

    def reset(self) -> None:
        self.pending = ""
        self.cuts: list[int] = []
        self.tried = 0
