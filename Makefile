PYTHON ?= python3

.PHONY: help install test test-contracts

help: ## List targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

install: ## Install dev dependencies
	$(PYTHON) -m pip install -r requirements-dev.txt

test: test-contracts ## Run every test suite

test-contracts: ## Validate schemas, examples, AsyncAPI and OpenAPI documents
	$(PYTHON) -m unittest discover -s contracts/tests -v
