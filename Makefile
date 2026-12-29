UV ?= uv

.PHONY: help install lint format test check build clean head schema env-example demo docs

help:  ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install:  ## Create venv and install with test extras
	$(UV) venv --python 3.13
	$(UV) pip install -e ".[dev,server,cli]"

lint:  ## Ruff check + format check
	$(UV)x ruff@0.15.16 check src/ tests/ demo/
	$(UV)x ruff@0.15.16 check a2f/ lam/ bake/
	$(UV)x ruff@0.15.16 format --check src/ tests/ demo/

format:  ## Ruff autoformat + autofix
	$(UV)x ruff@0.15.16 format src/ tests/ demo/
	$(UV)x ruff@0.15.16 check --fix src/ tests/ demo/

check: lint test  ## Run before pushing: the lint and tests CI runs

# pytest processes; TEST_WORKERS=0 runs one, for a debugger
TEST_WORKERS ?= 4
test:  ## Run the test suite
	$(UV) run --no-sync pytest --tb=short -q -n $(TEST_WORKERS)

head:  ## Download the stock head into assets/ (checked against its lock file)
	python3 scripts/fetch_stock_head.py

demo:  ## Build the hosted demo into demo/out (stock heads from assets/ if checked there, else fetched)
	python3 demo/build.py --faces-from assets

docs:  ## Regenerate docs/cli.md from the Typer CLI (CI fails if it drifts)
	$(UV) run --no-sync python -m typer argus_mask.cli utils docs --name argus-mask --output docs/cli.md

schema:  ## Regenerate the committed wire schema and the editor's API
	$(UV) run --no-sync argus-mask schema

env-example:  ## Regenerate .env.example from argus_mask.declared (CI fails if it drifts)
	$(UV) run --no-sync python -m argus_cortex.settings --env-example argus_mask.declared:SETTINGS

build:  ## Build sdist + wheel
	$(UV) build

clean:  ## Remove build + cache artifacts
	rm -rf dist build .venv *.egg-info .pytest_cache .ruff_cache src/argus_mask/_version.py
