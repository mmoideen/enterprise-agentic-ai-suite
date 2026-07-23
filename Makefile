.PHONY: setup lint format typecheck test ci serve-mcp mint-token demo approve deny dashboard forecast check-secrets clean

# ---- environment -----------------------------------------------------------

setup:
	uv sync
	@test -f .env || (cp .env.example .env && echo "Created .env from .env.example")

# ---- quality gates ---------------------------------------------------------

lint:
	uv run ruff check src tests
	uv run ruff format --check src tests

format:
	uv run ruff format src tests
	uv run ruff check --fix src tests

typecheck:
	uv run pyright

test:
	uv run pytest

ci: lint typecheck test check-secrets

check-secrets:
	@./scripts/check_secrets.sh

# ---- module 1: governed MCP server ----------------------------------------

serve-mcp:
	uv run suite serve-mcp --port 8765

ROLE ?= hr_partner
SUB ?= EMP-1002
mint-token:
	uv run suite mint-token --role $(ROLE) --sub $(SUB)

# ---- module 2: multi-agent workflow (live) ---------------------------------

GOAL ?= Hire a Staff Engineer in Q3 for $$190k
demo:
	uv run suite demo "$(GOAL)"

approve:
	uv run suite approve $(RUN)

deny:
	uv run suite deny $(RUN) --reason "$(REASON)"

dashboard:
	uv run suite dashboard $(RUN)

# ---- module 3: cost forecast -----------------------------------------------

forecast:
	uv run suite forecast --runs data/sample_runs --seats 100 --seats 10000 --mode production

# ---- housekeeping ----------------------------------------------------------

clean:
	rm -rf .pytest_cache .ruff_cache dist build
	find . -type d -name __pycache__ -not -path "./.venv/*" -exec rm -rf {} +
