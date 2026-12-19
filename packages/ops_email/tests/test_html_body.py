"""An email read from a mailbox reaches the run with the text a person would read, whatever parts it was sent in. Every
screen that shows the email (the task page, the case, the chat card, the run page) and every step that reads it takes
`InboundMessage.body`, so the text is drawn here, once. These tests need no mail server: they parse raw messages."""

from __future__ import annotations

from email.message import EmailMessage

from ops_email.graph import parse_item as graph_parse
from ops_email.html_text import BODY_LIMIT
from ops_email.imap import parse_message
from ops_service_kit.http import Json

HTML = (
    "<html><head><style>p{color:red}</style></head><body>"
    "<p>Dear Levy team,</p>"
    "<p>Please freeze the account for <b>J. Doe</b> &amp; reply by 5&nbsp;pm.</p>"
    "<ul><li>Order 4471</li><li>Order 4472</li></ul>"
    "<script>track('open')</script></body></html>"
)
TEXT_LINES = ["Dear Levy team,", "Please freeze the account for J. Doe & reply by 5 pm.", "Order 4471", "Order 4472"]


def raw(plain: str | None, html: str | None) -> bytes:
    m = EmailMessage()
    m["From"] = "Ada Moreno <ada@harborpine.example>"
    m["To"] = "levy@harborpine.example"
    m["Subject"] = "Account freeze"
    m["Message-ID"] = "<one@harborpine.example>"
    if plain is not None:
        m.set_content(plain)
    if html is not None:
        if plain is None:
            m.set_content(html, subtype="html")
        else:
            m.add_alternative(html, subtype="html")
    return m.as_bytes()


def lines(body: str) -> list[str]:
    return [line.strip() for line in body.splitlines() if line.strip()]


def test_an_email_with_only_an_html_body_reaches_the_run_as_its_text() -> None:
    body = parse_message(raw(None, HTML)).body
    assert lines(body) == TEXT_LINES
    assert "<" not in body and "color:red" not in body and "track(" not in body


def test_a_blank_plain_part_beside_an_html_part_reads_as_the_html_text() -> None:
    assert lines(parse_message(raw("", HTML)).body) == TEXT_LINES


def test_a_real_plain_part_stays_as_it_was_written() -> None:
    assert parse_message(raw("Please freeze it.", HTML)).body == "Please freeze it."


def test_a_graph_message_sent_as_html_reaches_the_run_as_text_and_one_sent_as_text_is_untouched() -> None:
    item: Json = {"id": "AAMk1", "subject": "Account freeze", "body": {"contentType": "html", "content": HTML}}
    assert lines(graph_parse(item).body) == TEXT_LINES
    assert graph_parse({**item, "body": {"contentType": "text", "content": "a < b"}}).body == "a < b"


def test_an_html_body_with_no_text_in_it_has_no_body() -> None:
    assert parse_message(raw(None, "<html><body><img src='cid:logo'><script>x()</script></body></html>")).body == ""


def test_an_html_body_that_never_closes_its_head_still_reads_as_its_text() -> None:
    # `</head>` and `</html>` may be left out of HTML; the body after the head is still the email's text.
    html = "<html><head><title>Notice</title><body><p>Please freeze it.</p>"
    assert parse_message(raw(None, html)).body == "Please freeze it."


def test_a_body_longer_than_the_limit_is_cut_and_says_so_whichever_part_it_came_from() -> None:
    long_text = "word " * BODY_LIMIT
    for plain, html in ((long_text, None), (None, f"<p>{long_text}</p>")):
        body = parse_message(raw(plain, html)).body
        assert len(body) < BODY_LIMIT + 200 and body.startswith("word word") and "cut" in body[-200:], len(body)
