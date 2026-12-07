# sessionplatform - Makefile. `make` lists the targets; each line with ## is one.

.DEFAULT_GOAL := help
SHELL := /usr/bin/env bash
.PHONY: help test lint format check build

help:  ## this list
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-12s %s\n", $$1, $$2}'

test:  ## the pytest suite
	@uv run pytest -q

lint:  ## ruff check
	@uv run ruff check .

format:  ## ruff format
	@uv run ruff format .

check: lint test  ## lint, then test

build:  ## wheel + sdist into dist/
	@uv build
