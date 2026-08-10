# Smart Vanga Reader — dev orchestration.
#
# One-shot commands the humans use most:
#   make install    # bring both apps to a runnable state
#   make dev        # start api + web together (Ctrl+C stops both)
#   make test       # run every test suite in the repo
#   make codegen    # regenerate frontend types from FastAPI's OpenAPI schema
#
# Fine-grained targets exist for the per-app case (dev-api, dev-web,
# test-api, test-svr, build-web, etc.).

.PHONY: help install install-python install-web \
        dev dev-api dev-web \
        test test-svr test-api build-web \
        codegen fmt clean

PY := .venv/bin/python
PIP := .venv/bin/pip

help:  ## Print available targets.
	@awk 'BEGIN {FS=":.*##"} /^[a-zA-Z_-]+:.*##/ {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ── Setup ────────────────────────────────────────────────────────────────

install: install-python install-web  ## Install everything needed to run and test.

install-python:  ## Install the svr + api Python packages (editable) into .venv.
	$(PIP) install -e '.[detect]'
	$(PIP) install -e apps/api

install-web:  ## Install frontend deps (npm-compatible; bun install also works).
	cd apps/web && npm install

# ── Dev servers ──────────────────────────────────────────────────────────

dev:  ## Run api + web together. Ctrl+C stops both.
	@bash -c ' \
	  trap "kill 0" SIGINT SIGTERM EXIT; \
	  $(MAKE) --no-print-directory dev-api & \
	  $(MAKE) --no-print-directory dev-web & \
	  wait \
	'

dev-api:  ## uvicorn on :8000 with autoreload.
	cd apps/api && ../../$(PY) -m uvicorn svr_api.main:app --reload --port 8000

dev-web:  ## Vite dev server on :5173.
	cd apps/web && npm run dev

# ── Tests ────────────────────────────────────────────────────────────────

test: test-svr test-api  ## Run every test suite.

test-svr:  ## Root-level svr tests (labels, reader, mangakatana connector).
	$(PY) -m pytest tests -q

test-api:  ## FastAPI service tests (registry, endpoints, SSE).
	$(PY) -m pytest apps/api/tests -q

# ── Frontend ─────────────────────────────────────────────────────────────

build-web:  ## Type-check + production build of apps/web.
	cd apps/web && npm run build

# ── Codegen ──────────────────────────────────────────────────────────────

codegen:  ## Dump OpenAPI schema and regenerate TS types.
	$(PY) apps/api/scripts/dump_openapi.py
	cd apps/web && npm run codegen

# ── Housekeeping ─────────────────────────────────────────────────────────

clean:  ## Remove build artefacts.
	rm -rf apps/web/dist apps/web/node_modules/.cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
