@sanity @readonly
Feature: Signing in
  A person signs in with their work email and lands in their own team.

  Scenario: James signs in and is in his team
    When James signs in
    Then James is signed in as himself
    And James is a member of his team
