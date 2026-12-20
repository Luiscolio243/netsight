# NetSight developer commands. Recipes are single commands so they run under any shell
# (sh on Linux/CI, cmd or Git Bash on Windows).

UV ?= uv
COMPOSE ?= docker compose

.DEFAULT_GOAL := help
.PHONY: help install lint fmt typecheck test cov cov-backend test-integration check \
        up down clean logs ps migrate bench-ingest agent-config

help: ## List the available targets
	@$(UV) run python scripts/make_help.py Makefile

install: ## Install every workspace package and the git hooks
	$(UV) sync --all-packages
	$(UV) run pre-commit install

lint: ## Lint and check formatting
	$(UV) run ruff check .
	$(UV) run ruff format --check .

fmt: ## Auto-fix lint findings and format the code
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

typecheck: ## Static type checking (mypy --strict)
	$(UV) run mypy

test: ## Unit tests (DB/Redis tests run when NETSIGHT_TEST_* URLs are set)
	$(UV) run pytest

cov: ## Unit tests with coverage report for all packages
	$(UV) run pytest --cov --cov-report=term-missing

cov-backend: ## Coverage gate for backend/ (>= 70 %)
	$(UV) run pytest backend/tests --cov=netsight_backend --cov-fail-under=70

check: lint typecheck test ## Everything CI runs before building images

test-integration: ## End-to-end test against the docker compose stack
	$(UV) run pytest -m compose tests/integration -v -s

up: ## Build and start the full local stack
	$(COMPOSE) up -d --build --wait

down: ## Stop the stack (keeps data volumes)
	$(COMPOSE) down

clean: ## Stop the stack and delete its data volumes
	$(COMPOSE) down -v

logs: ## Follow the logs of every service
	$(COMPOSE) logs -f --tail=100

ps: ## Show service status
	$(COMPOSE) ps

migrate: ## Apply database migrations inside the stack
	$(COMPOSE) run --rm migrate

bench-ingest: ## Measure the maximum sustained ingestion rate (stack must be up)
	$(UV) run python scripts/bench_ingest.py

agent-config: ## Regenerate the agent config for the simulated fleet
	$(UV) run netsight-simulator agent-config --output deploy/config/agent.sim.yaml
