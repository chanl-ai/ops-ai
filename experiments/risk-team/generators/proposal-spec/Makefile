# One-liners for the proposal-spec prototype. Run from this folder.
#   make validate        check proposal.yaml (YAML, data references, clause ids)
#   make preview         write out/forest/proposal.html           (BRAND=harbor for the other brand)
#   make export          html, pdf, deck, letter, workbook for the spec's brand, each with PDF and PNG pages
#   make export-both     the same for forest and harbor
#   make errors          the five deliberately wrong specs and what the validator says about each
#   make prove           validator checks, output structure, cross-output numbers (the check that fails on purpose)
PY    ?= python3
SPEC  ?= proposal.yaml
BRAND ?=
# Folder with <Family>-Regular.ttf and -Bold.ttf for the brand fonts (Public Sans, IBM Plex Mono, Lato, Fira Mono; all OFL)
FONTS ?= $(CURDIR)/../fonts/blocks-container
export DECK_FONTS_DIR := $(FONTS)
B = $(if $(BRAND),--brand $(BRAND),)

validate:
	$(PY) -B proposal.py validate $(SPEC)

preview:
	$(PY) -B proposal.py preview $(SPEC) $(B)

export:
	$(PY) -B proposal.py export $(SPEC) $(B)

export-both:
	$(PY) -B proposal.py export $(SPEC) --brand forest
	$(PY) -B proposal.py export $(SPEC) --brand harbor

schema:
	$(PY) -B proposal.py schema

prompt:
	$(PY) -B proposal.py prompt

errors:
	@for f in bad/*.yaml; do echo "=== $$f"; $(PY) -B proposal.py validate $$f; done; true

prove:
	$(PY) -B prove.py

prove-quick:
	$(PY) -B prove.py --quick

# The product's converter image has no Calc; this adds it so an .xlsx can be recalculated and checked.
calc-image:
	docker build -f Dockerfile.calc -t proposal-spec-converter-calc:tmp .

clean:
	rm -rf out
