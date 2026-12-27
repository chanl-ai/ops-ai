# Document generation

Fills a Word loan agreement and a PowerPoint deck from structured JSON. A prototype in the risk team lab; no product code imports it.

Full write-up: [docs/background/risk-team-lab/doc-generation.md](../../../../docs/background/risk-team-lab/doc-generation.md).

Run from this folder:

    python3 -B generate_loan_agreement.py loan.json --standard-terms --pdf
    python3 -B prove.py
