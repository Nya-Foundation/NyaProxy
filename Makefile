# NyaProxy developer tasks.
# Run `make` or `make help` to see available targets.

.DEFAULT_GOAL := help
.PHONY: help install check test test-unit test-e2e coverage lint typecheck format schema clean build

PYTHON ?= python

help:  ## Show this help
	@grep -hE '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "} {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install:  ## Install the package with dev dependencies
	$(PYTHON) -m pip install -e ".[dev,lint]"

check: lint typecheck test  ## Run the same quality checks as CI

test:  ## Run the full test suite
	$(PYTHON) -m pytest

test-unit:  ## Run unit tests only
	$(PYTHON) -m pytest tests/unit

test-e2e:  ## Run end-to-end tests only
	$(PYTHON) -m pytest tests/e2e -m e2e

coverage:  ## Run tests and write an HTML coverage report to reports/htmlcov
	$(PYTHON) -m pytest --cov-report=html
	@echo "Coverage report: reports/htmlcov/index.html"

lint:  ## Check Python lint rules and formatting without modifying files
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .

typecheck:  ## Run mypy on the nya package
	$(PYTHON) -m mypy

format:  ## Auto-fix and format Python code with Ruff
	$(PYTHON) -m ruff check --fix .
	$(PYTHON) -m ruff format .

schema:  ## Regenerate nya/schema.json from the settings models
	$(PYTHON) -c "import json; from nya.config.settings import json_schema; print(json.dumps(json_schema(), indent=2))" > nya/schema.json

clean:  ## Remove build artifacts, caches, and generated reports
	rm -rf build dist reports *.egg-info .pytest_cache .mypy_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

build:  ## Build the distributable package into dist/
	$(PYTHON) -m build
