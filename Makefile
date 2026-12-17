.DEFAULT_GOAL := help
COMPOSE := docker compose
COMPOSE_PROD := docker compose -f docker-compose.yml -f docker-compose.prod.yml
UV := docker run --rm --user $(shell id -u):$(shell id -g) -e UV_CACHE_DIR=/tmp/uv-cache -e HOME=/tmp -v $(CURDIR)/backend:/app -w /app -e UV_PROJECT_ENVIRONMENT=/tmp/venv ghcr.io/astral-sh/uv:0.9-python3.13-bookworm-slim uv

.PHONY: help env up down logs ps test lint fmt typecheck lock fe-build prod-up

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

env: ## Create .env from .env.example with random secrets
	@test -f .env && echo ".env already exists" || ( \
	  cp .env.example .env && \
	  sed -i "s|^JWT_SECRET=.*|JWT_SECRET=$$(openssl rand -hex 32)|" .env && \
	  sed -i "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$$(openssl rand -hex 24)|" .env && \
	  sed -i "s|^REDIS_PASSWORD=.*|REDIS_PASSWORD=$$(openssl rand -hex 24)|" .env && \
	  echo ".env created with random secrets" )

up: ## Build and start the dev stack, wait until healthy
	$(COMPOSE) up -d --build --wait

down: ## Stop the stack (volumes kept)
	$(COMPOSE) down

logs: ## Follow logs
	$(COMPOSE) logs -f --tail=100

ps: ## Service status
	$(COMPOSE) ps

test: ## Backend tests
	$(UV) run pytest -q

lint: ## Ruff lint + format check
	$(UV) run ruff check . && $(UV) run ruff format --check .

fmt: ## Auto-format backend
	$(UV) run ruff check --fix . && $(UV) run ruff format .

typecheck: ## mypy (backend) + tsc (frontend)
	$(UV) run mypy app && cd frontend && npm run typecheck

lock: ## Refresh backend/uv.lock
	$(UV) lock

fe-build: ## Build the frontend locally
	cd frontend && npm ci && npm run build

prod-up: ## Start with the HTTPS production overlay
	$(COMPOSE_PROD) up -d --build --wait
