# NetSight developer commands. Recipes are single commands so they run under any shell
# (sh on Linux/CI, cmd or Git Bash on Windows).

UV ?= uv
COMPOSE ?= docker compose
PROMETHEUS_IMAGE ?= prom/prometheus:v3.17.0

.DEFAULT_GOAL := help
.PHONY: help install lint fmt typecheck test cov cov-backend cov-ml test-integration check \
        up down clean logs ps migrate bench-ingest bench-api agent-config seed-demo-anomalies \
        api-types web-install web-dev web-test web-lint train evaluate nab-download \
        live-detection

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

cov-ml: ## Coverage gate for ml/ (>= 70 %)
	$(UV) run pytest ml/tests --cov=netsight_ml --cov-fail-under=70

train: ## Train the detectors and write the model bundle to ml/.cache/model
	$(UV) run netsight-ml train --out ml/.cache/model

evaluate: ## Reproduce docs/evaluation.md: synthetic test set, NAB, inference latency
	$(UV) run netsight-ml evaluate

nab-download: ## Fetch and verify the NAB data (pinned commit, SHA-256 manifest)
	$(UV) run netsight-ml nab-download

check: lint typecheck test ## Everything CI runs before building images

test-integration: ## End-to-end test against the docker compose stack
	$(UV) run pytest -m compose tests/integration -v -s

# Paths relative to the image's working directory: Git Bash rewrites the ones that start with /.
test-rules: ## Check and test the Prometheus alert rules (needs Docker)
	docker run --rm -v "$(CURDIR)/deploy/prometheus:/work:ro" --entrypoint promtool $(PROMETHEUS_IMAGE) check rules ../work/rules/redis.yml
	docker run --rm -v "$(CURDIR)/deploy/prometheus:/work:ro" --entrypoint promtool $(PROMETHEUS_IMAGE) test rules ../work/tests/redis_test.yml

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

.PHONY: test-rules bench-bus
bench-bus: ## Measure how long the writer can be down before metrics are lost (needs Docker)
	$(UV) run python scripts/bench_bus.py

bench-ingest: ## Measure the maximum sustained ingestion rate (stack must be up)
	$(UV) run python scripts/bench_ingest.py

bench-api: ## Measure API latency and live push lag (stack must be up)
	$(UV) run python scripts/bench_api.py

HOURS ?= 1
live-detection: ## Score the running detector against the simulator's fault log (HOURS=1)
	$(UV) run python scripts/live_detection.py --hours $(HOURS)

seed-demo-anomalies: ## Load the simulator's faults as ground-truth anomalies (demo only)
	$(COMPOSE) run --rm --no-deps api netsight-seed-demo

agent-config: ## Regenerate the agent config for the simulated fleet
	$(UV) run netsight-simulator agent-config --output deploy/config/agent.sim.yaml

api-types: ## Regenerate the OpenAPI schema and the frontend's TypeScript types
	$(UV) run python scripts/export_openapi.py frontend/openapi.json
	npm --prefix frontend run api-types

web-install: ## Install the frontend dependencies (npm ci)
	npm --prefix frontend ci

web-dev: ## Frontend dev server on http://localhost:5173 (proxies /api to the API on :8000)
	npm --prefix frontend run dev

web-test: ## Frontend unit tests (vitest)
	npm --prefix frontend run test

web-lint: ## Frontend lint, format check and type check
	npm --prefix frontend run lint
	npm --prefix frontend run typecheck
