@sanity @model
Feature: Chat answers
  A person asks the team's assistant a question in chat and gets an answer.

  Scenario: Rohan asks the assistant a question and gets a reply
    When Rohan asks the assistant "What can you help me with?"
    Then Rohan gets a reply that is not empty
