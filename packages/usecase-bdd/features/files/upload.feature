@sanity
Feature: Keeping a file
  A person uploads a file; it is checked for malware and listed for the team.

  Scenario: James uploads a note and it is listed as clean
    When James uploads a text file named "visit notes.txt"
    Then the team's files list "visit notes.txt"
    And "visit notes.txt" is marked clean
