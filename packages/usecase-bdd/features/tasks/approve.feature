@sanity
Feature: Approving a task
  A workflow that needs a person waits on a task; the approver's decision lets it go on.

  Scenario: Maya approves a task and the run goes on
    Given James has published a workflow that asks an approver before it ends
    And James has started a run of it
    When Maya approves the task
    Then the run succeeds with the outcome "approved"
    And the task shows it was decided by Maya
