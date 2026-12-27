@uc-224 @model
Feature: A person corrects a document read
  A notice arrives with a name the reader got wrong. The person checking the read types the right name over it
  and approves. The correction is kept on the read, with who made it, and the case opens under the typed name.

  Background:
    Given James has published a copy of the mailed document workflow that sends every read to a person to check
    And James has sent in the faxed levy notice

  Scenario: Maya types the right name over a misread one and approves
    Given the read shows the name "Anna Exempel" and the amount "100.00"
    When Maya types "Ana Example" over the name and approves
    Then the read shows a correction of the name to "Ana Example" by Maya
    And a levy case opens for "Ana Example"
    And the amount stays "100.00"
