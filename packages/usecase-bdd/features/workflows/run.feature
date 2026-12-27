@sanity
Feature: Running a workflow
  A published workflow runs from start to end when someone starts it.

  Scenario: James starts a published workflow and it finishes
    Given James has published a workflow that ends as soon as it starts
    When James starts a run of it
    Then the run succeeds
