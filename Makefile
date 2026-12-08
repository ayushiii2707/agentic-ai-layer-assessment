PYTHON ?= python3

.PHONY: help install test test-contracts test-diagrams test-verification diagrams capacity pdf

help: ## List targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

install: ## Install dev dependencies
	$(PYTHON) -m pip install -r requirements-dev.txt

test: test-contracts test-diagrams test-verification ## Run every test suite

test-contracts: ## Validate schemas, examples, AsyncAPI and OpenAPI documents
	$(PYTHON) -m unittest discover -s contracts/tests -v

test-diagrams: ## Check generated diagrams match their spec and are well-formed
	$(PYTHON) -m unittest discover -s diagrams -v

test-verification: ## Run the reference-model scenarios (mandatory C123, burst, outage, crash, hot tenant)
	$(PYTHON) -m unittest discover -s verification -v

diagrams: ## Regenerate the sequence diagrams from diagrams/src/flows.py
	$(PYTHON) diagrams/src/flows.py

capacity: ## Print every capacity figure with its derivation
	$(PYTHON) verification/capacity.py

pdf: ## Render docs/design.pdf (max two pages, enforced) and docs/submission.pdf with headless Chrome
	$(PYTHON) docs/src/build_pdf.py
