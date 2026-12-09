PYTHON ?= python3
BASE ?= origin/main

.PHONY: help install test test-contracts test-diagrams test-verification diagrams capacity pdf check check-repo check-commits

help: ## List targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

install: ## Install dev dependencies
	$(PYTHON) -m pip install -r requirements-dev.txt

test: test-contracts test-diagrams test-verification ## Run every test suite

test-contracts: ## Validate schemas, examples, AsyncAPI and OpenAPI documents
	$(PYTHON) -m unittest discover -s contracts/tests -v

test-diagrams: ## Check generated diagrams match their spec and are well-formed
	$(PYTHON) -m unittest discover -s diagrams -v

test-verification: ## Run the reference-model scenarios, property-based tests, verifier and capacity checks
	$(PYTHON) -m unittest discover -s verification -v

diagrams: ## Regenerate the sequence and state diagrams, and the backlog charts from the model
	$(PYTHON) diagrams/src/flows.py
	$(PYTHON) diagrams/src/charts.py

capacity: ## Print every capacity figure with its derivation
	$(PYTHON) verification/capacity.py

pdf: ## Render docs/design.pdf (max two pages, enforced) and docs/submission.pdf with headless Chrome
	$(PYTHON) docs/src/build_pdf.py

check: test check-repo ## Every guardrail in AGENTS.md: suites, diagram sync, links, attribution, commit messages
	$(PYTHON) diagrams/src/flows.py --check

check-repo: ## Links, attribution text, design page count, and commit messages in BASE..HEAD
	$(PYTHON) scripts/check_repo.py --range $(BASE)..HEAD

check-commits: ## Replay `make check` at every commit in BASE..HEAD
	PYTHON=$(PYTHON) sh scripts/check_commits.sh $(BASE)
