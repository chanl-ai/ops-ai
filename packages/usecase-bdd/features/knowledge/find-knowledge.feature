Feature: Finding what the team knows
  The team's knowledge bases are listed for the people who may read them, and a question finds the page that answers it.

  @sanity @readonly
  Scenario: James sees the team's knowledge bases
    When James opens Knowledge
    Then James sees at least one knowledge base

  @sanity @model
  Scenario: Maya finds a written page by asking about it
    Given James has written the page "Refund window" saying "Refunds are accepted within 30 days of delivery."
    When Maya searches the knowledge for "how long do customers have to ask for a refund"
    Then the first passage Maya gets is from "Refund window"
