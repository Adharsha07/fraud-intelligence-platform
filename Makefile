# Fraud Intelligence Platform - local developer commands (all free, all local).
# Run `make help` for the list.

SHELL := /bin/bash
.DEFAULT_GOAL := help

VENV   := .venv
PY     := $(VENV)/bin/python
CLI    := $(PY) -m fraudintel.cli

N          ?= 20000
FRAUD_RATE ?= 0.03
SEED       ?= 42
CSV        ?= data/raw/transactions.csv

TF_DIR := infra/aws

.PHONY: help setup generate ingest train retrain score index demo api ui test test-all cov lint format tf-fmt clean

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

setup: ## Create .venv, install pinned deps, editable install, create .env with random API key
	@bash scripts/setup.sh

generate: ## Generate synthetic transactions CSV (N, FRAUD_RATE, SEED, CSV overridable)
	$(CLI) generate --n $(N) --fraud-rate $(FRAUD_RATE) --seed $(SEED) --out $(CSV)

ingest: ## Validate + load the CSV into data/app.db
	$(CLI) ingest $(CSV)

train: ## Train the first/next model version
	$(CLI) train

retrain: ## Train a new version; promote only if better (old versions kept)
	$(CLI) retrain

score: ## Batch-score all ingested transactions (fills the flagged queue)
	$(CLI) score-all

index: ## Chunk + embed data/policies/*.md (Ollama nomic-embed-text, else hashing fallback)
	$(CLI) index-policies

demo: ## Full pipeline: generate -> ingest -> train -> score-all -> index-policies
	@bash scripts/demo.sh

api: ## Run the FastAPI server on 127.0.0.1:8000
	@bash scripts/run_api.sh

ui: ## Run the Streamlit UI on 127.0.0.1:8501
	@bash scripts/run_ui.sh

test: ## Offline test suite (excludes tests that need a live Ollama)
	$(VENV)/bin/pytest -m "not ollama"

test-all: ## All tests including live-Ollama ones (Ollama must be running)
	$(VENV)/bin/pytest

cov: ## Offline tests with coverage report
	$(VENV)/bin/pytest -m "not ollama" --cov --cov-report=term-missing

lint: ## Ruff lint + format check
	$(VENV)/bin/ruff check .
	$(VENV)/bin/ruff format --check .

format: ## Apply ruff formatting and safe fixes
	$(VENV)/bin/ruff check --fix .
	$(VENV)/bin/ruff format .

tf-fmt: ## terraform fmt -check on infra/aws (only if terraform is installed; never plan/apply)
	@if command -v terraform >/dev/null 2>&1; then \
		terraform -chdir=$(TF_DIR) fmt -check -recursive; \
	else \
		echo "terraform not installed - skipping (design-only IaC, see infra/aws/README.md)"; \
	fi

clean: ## Delete GENERATED data only (CSV, SQLite DBs, models, reports, caches). Keeps data/policies and .env
	rm -rf data/raw/*.csv data/app.db data/app.db-* data/checkpoints.db data/checkpoints.db-* data/vectorstore
	rm -rf artifacts/models reports/generated
	rm -rf .pytest_cache .ruff_cache .coverage htmlcov
	find . -path ./.venv -prune -o -type d -name __pycache__ -exec rm -rf {} +
