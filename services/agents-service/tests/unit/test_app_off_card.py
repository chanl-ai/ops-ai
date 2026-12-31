"""An app the team has off, or two accounts that fit, in chat, by failure mode: the assistant has no way to draw a
card for it, so it answers in a sentence with nothing to press; the card names an app that is on, or one the install
does not have; and the model reads the gateway's code, or a line telling it to send the person elsewhere, instead of one
sentence about the card."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from ops_agents.activities.gateway import carded
from ops_agents.api.auth import Principal
from ops_agents.api.error_words import worded
from ops_agents.api.ops_tools import REQUEST_APP, OpsReads
from ops_agents.domain.turn_person import TURN_PERSON

SAM = Principal(name="Sam Adeyemi", email="s.adeyemi@harborpine.example", team_id="team_security", tenant_id="local")


class Line:
    """The apps line's cards for the turn's team and person."""

    async def cards(self, team: str, email: str, now: float | None = None) -> list[dict[str, Any]]:
        assert (team, email) == (SAM.team_id, SAM.email)
        return [
            {"id": "plugin:opsai.salesforce", "name": "Salesforce", "appState": "off", "appGroup": "needs_admin"},
            {"id": "plugin:opsai.github", "name": "GitHub", "appState": "connected", "appGroup": "on"},
        ]


async def _run(app: str) -> Any:
    reads = OpsReads(SimpleNamespace(apps_line=Line(), app_states=object()))  # type: ignore[arg-type]
    token = TURN_PERSON.set(SAM)
    try:
        return await reads.run(REQUEST_APP, {"app": app})
    finally:
        TURN_PERSON.reset(token)


async def test_an_app_the_team_has_off_comes_back_as_the_gateways_refusal_with_its_app_and_team() -> None:
    out = await _run("salesforce")
    assert out.ok is False
    error = out.output["error"]
    assert error["code"] == "APP_OFF_FOR_TEAM", error
    assert error["details"] == {"app": "Salesforce", "appId": "plugin:opsai.salesforce", "teamId": "team_security"}
    said = str(out.for_model)
    assert "card above" in said and "APP_OFF_FOR_TEAM" not in said and "Connectors" not in said, said


async def test_an_app_that_is_on_or_unknown_draws_no_card() -> None:
    for app in ("GitHub", "Core banking"):
        out = await _run(app)
        assert out.ok is False and "code" not in out.output["error"], out.output


def test_the_gateways_own_refusal_reads_as_the_same_card_line_and_words() -> None:
    refused = {"error": {"code": "APP_OFF_FOR_TEAM", "message": "x", "details": {"app": "Salesforce"}}}
    assert "Salesforce is installed but off for this team" in str(carded(refused))
    words = worded("salesforce_query", refused)
    assert words is not None and words["what"] == "Salesforce is off for this team" and words["retryable"] is False


def test_two_accounts_and_no_default_read_as_one_sentence_about_the_card() -> None:
    refused = {
        "error": {
            "code": "ACCOUNT_CHOICE_NEEDED",
            "message": "x",
            "details": {"app": "GitHub", "accounts": [{"connectionId": "a"}, {"connectionId": "b"}]},
        }
    }
    said = str(carded(refused))
    assert "2 GitHub accounts" in said and "card above" in said and "ACCOUNT_CHOICE_NEEDED" not in said, said
    words = worded("github_list_issues", refused)
    assert words is not None and words["what"] == "Two of your GitHub accounts fit", words


def test_a_team_account_not_signed_in_yet_reads_as_a_card_naming_the_app() -> None:
    refused = {"error": {"code": "NOT_SIGNED_IN", "message": "x", "details": {"app": "Desk", "appId": "plugin:desk"}}}
    said = str(carded(refused))
    assert "Desk is on for this team" in said and "team admin connects it" in said and "NOT_SIGNED_IN" not in said, said


def test_a_team_account_whose_sign_in_ended_reads_as_the_sign_in_card_and_any_other_auth_failure_does_not() -> None:
    """Failure mode: an account a chat or agent names lost its team sign-in, and the model reads the raw refusal
    (and may offer another account) instead of pointing to the card that signs that account in again."""
    details = {"app": "EU org", "connection": "EU org", "account": "team", "state": "refused",
               "connectedEvent": {"name": "app_account.connected", "key": "con_eu:team"}}  # fmt: skip
    ended = {"error": {"code": "AUTH_FAILED", "message": "EU org needs reconnecting.", "details": details}}
    said = str(carded(ended))
    assert "EU org" in said and "card above" in said and "AUTH_FAILED" not in said, said
    other = {"error": {"code": "AUTH_FAILED", "message": "The signing certificate expired."}}
    assert carded(other) is None


def test_a_tool_the_team_turned_off_is_told_as_a_card_naming_the_tool() -> None:
    # Without the card the model read a bare refusal and the person never saw Turn on <tool> or Ask an admin.
    details = {"app": "Desk", "appId": "plugin:test.desk", "tool": "desk_close", "toolTitle": "Close a ticket"}
    refused = {"error": {"code": "TOOL_NOT_ADDED", "message": "Desk's Close a ticket is not added", "details": details}}
    said = str(carded(refused))
    assert "Desk's Close a ticket is turned off" in said and "card above" in said, said
