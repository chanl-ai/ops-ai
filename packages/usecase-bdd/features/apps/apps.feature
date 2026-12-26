@sanity @readonly
Feature: The apps a team can connect
  The Connected apps page lists the apps the team can connect, each with whether it is connected.

  Scenario: James sees the apps his team can connect
    When James opens Connected apps
    Then James sees at least one app
    And each app says whether it is connected
