@uc-1013
Feature: A version lists what really changed
  Each version on the Versions tab lists the changes since the version before it, however many times the draft was
  saved. A change that was undone is not listed, an empty save adds nothing, and a version that was never published
  has nothing before it, so it reads only "Created". A publish request lists the same changes to the approver, against
  the live version.

  Scenario: James changes an agent, saves it again with nothing changed, then undoes the change
    Given James has an agent "Card desk" that is not published yet
    When James saves "Card desk" with the role "Answers card questions"
    Then the Versions tab of "Card desk" lists v1 as "Created"
    When James asks for "Card desk" to go live and Maya approves
    And James saves "Card desk" with the temperature 0.7
    Then the Versions tab of "Card desk" lists v2 as "Changed model settings"
    When James saves "Card desk" again with nothing changed
    Then the Versions tab of "Card desk" lists v2 as "Changed model settings"
    When James takes the temperature off "Card desk" again
    Then the Versions tab of "Card desk" lists v2 as "No changes"

  Scenario: James changes a skill twice and saves it once more with nothing changed
    Given James has a skill "Refund policy" with v1 live
    When James saves "Refund policy" with the instructions "Refund within 30 days."
    Then the Versions tab of "Refund policy" lists v2 as "Changed instructions"
    When James saves "Refund policy" with the guardrail "Never refund twice"
    And James saves "Refund policy" again with nothing changed
    Then the Versions tab of "Refund policy" lists v2 as "Changed instructions" and "Changed guardrails"

  Scenario: Maya sees both changes when a request follows a rejected one
    Given Priya has turned review on for every agent publish in the team
    And James has an agent "Refund checker" with v1 live
    When James saves "Refund checker" with the instructions "Refuse refunds over 500."
    And James asks for the newest version of "Refund checker" to go live
    Then Maya sees "Changed instructions" on the request for "Refund checker"
    When Maya rejects it saying "Say what it refuses"
    And James saves "Refund checker" with the role "Checks refunds"
    And James asks for the newest version of "Refund checker" to go live
    Then Maya sees "Changed instructions" and "Changed role" on the request for "Refund checker"
