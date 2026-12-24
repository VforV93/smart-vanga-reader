# Smart Vanga Reader — dev orchestration.
#
# One-shot commands the humans use most:
#   make setup      # first run on a fresh clone: venv, deps, .env files
#   make install    # bring every app to a runnable state
#   make dev        # start api + worker + web together (Ctrl+C stops all)
#   make test       # run every test suite in the repo
#   make lint       # ruff over every Python file in the repo
#   make codegen    # regenerate frontend types from FastAPI's OpenAPI schema
#
# Fine-grained targets exist for the per-app case (dev-api, dev-web,
# test-api, test-svr, build-web, etc.).

.PHONY: help setup install install-python install-web \
        dev dev-api dev-worker dev-web labeler \
        test test-svr test-api test-worker test-labeler lint build-web \
        images images-push deploy-spec \
        deploy deploy-api deploy-web deploy-worker deploy-status \
        registry-prune \
        codegen fmt clean

PY := .venv/bin/python
PIP := .venv/bin/pip
# Only used by `make setup` to create .venv; override for a non-default
# interpreter, e.g. PYTHON="$(uv python find --system 3.12)".
PYTHON ?= python3

help:  ## Print available targets.
	@awk 'BEGIN {FS=":.*##"} /^[a-zA-Z_-]+:.*##/ {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ── Setup ────────────────────────────────────────────────────────────────

# CPU torch goes in first, from its own index, for the same reason as in
# apps/worker/Dockerfile: PyPI's default wheel on Linux bundles CUDA and
# weighs several GB, and `.[detect]` keeps whichever torch it finds.
setup:  ## First run on a fresh clone: create .venv, install everything, write both .env files.
	@test -x $(PY) || $(PYTHON) -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { \
	  echo "make setup needs Python 3.10+, and $(PYTHON) is $$($(PYTHON) --version 2>&1)."; \
	  echo "Point it at a newer one:  make setup PYTHON=python3.12"; \
	  exit 1; }
	test -x $(PY) || $(PYTHON) -m venv .venv
	$(PIP) install --upgrade pip
	$(PIP) install --index-url https://download.pytorch.org/whl/cpu torch torchvision
	$(MAKE) --no-print-directory install
	./scripts/init-env.sh

install: install-python install-web  ## Install everything needed to run and test.

install-python:  ## Install the svr + api + worker + labeler Python packages (editable) into .venv.
	$(PIP) install -e '.[detect]'
	$(PIP) install -e apps/api
	$(PIP) install -e apps/worker
	$(PIP) install -e apps/labeler

install-web:  ## Install frontend deps (npm-compatible; bun install also works).
	cd apps/web && npm install

# ── Dev servers ──────────────────────────────────────────────────────────

dev:  ## Run api + worker + web together. Ctrl+C stops all three.
	@bash -c ' \
	  trap "kill 0" SIGINT SIGTERM EXIT; \
	  $(MAKE) --no-print-directory dev-api & \
	  $(MAKE) --no-print-directory dev-worker & \
	  $(MAKE) --no-print-directory dev-web & \
	  wait \
	'

dev-api:  ## uvicorn on :8000 with autoreload.
	cd apps/api && ../../$(PY) -m uvicorn svr_api.main:app --reload --port 8000

dev-worker:  ## ML worker: claims jobs from the api on :8000.
	cd apps/worker && ../../$(PY) -m svr_worker.main

dev-web:  ## Vite dev server on :5173.
	cd apps/web && npm run dev

labeler:  ## Label pages with Claude + SAM on :8100 (local tool, uses your Claude plan).
	$(PY) -m svr_labeler.cli serve

# ── Tests ────────────────────────────────────────────────────────────────

# The four suites can NEVER share one pytest invocation: each app has its
# own tests/ package, and same-named packages collide during collection.
test: test-svr test-api test-worker test-labeler  ## Run every test suite (separately).

test-svr:  ## Root-level svr tests (schema, order, metrics, reader manifest).
	$(PY) -m pytest tests -q

test-api:  ## FastAPI service tests (registry, storage, endpoints, SSE, queue).
	$(PY) -m pytest apps/api/tests -q

test-worker:  ## ML worker tests (api client, claim loop).
	$(PY) -m pytest apps/worker/tests -q

test-labeler:  ## Labeler tests (no network, no GPU).
	$(PY) -m pytest apps/labeler/tests -q

# ── Lint ─────────────────────────────────────────────────────────────────

lint:  ## Ruff over the whole repo (make lint ARGS=--fix to auto-fix).
	$(PY) -m ruff check . $(ARGS)

# ── Frontend ─────────────────────────────────────────────────────────────

build-web:  ## Type-check + production build of apps/web.
	cd apps/web && npm run build

# ── Codegen ──────────────────────────────────────────────────────────────

codegen:  ## Dump OpenAPI schema and regenerate TS types.
	$(PY) apps/api/scripts/dump_openapi.py
	cd apps/web && npm run codegen

# ── Deployment images ────────────────────────────────────────────────────
# App Platform runs linux/amd64. Building on Apple silicon therefore needs
# an explicit --platform; the emulation cost is small here because nothing
# compiles from source (measured: api 35s, worker 83s).
#
# Tags are main-<short-sha> so a running app is traceable to a commit, and
# a rollback is `doctl apps update` pointing at an earlier tag. `latest`
# moves alongside but the app spec never points at it.

REGISTRY ?= registry.digitalocean.com/smart-vanga-reader
IMAGE_TAG ?= main-$(shell git rev-parse --short HEAD)

images:  ## Build linux/amd64 images for all three deployables.
	docker buildx build --platform linux/amd64 -f apps/api/Dockerfile \
	  -t $(REGISTRY)/api:$(IMAGE_TAG) -t $(REGISTRY)/api:latest --load .
	docker buildx build --platform linux/amd64 -f apps/worker/Dockerfile \
	  -t $(REGISTRY)/worker:$(IMAGE_TAG) -t $(REGISTRY)/worker:latest --load .
	docker buildx build --platform linux/amd64 -f apps/web/Dockerfile \
	  -t $(REGISTRY)/web:$(IMAGE_TAG) -t $(REGISTRY)/web:latest --load .

images-push: images  ## Build and push all three images to DOCR (does NOT deploy).
	doctl registry login
	docker push $(REGISTRY)/api:$(IMAGE_TAG)
	docker push $(REGISTRY)/api:latest
	docker push $(REGISTRY)/worker:$(IMAGE_TAG)
	docker push $(REGISTRY)/worker:latest
	docker push $(REGISTRY)/web:$(IMAGE_TAG)
	docker push $(REGISTRY)/web:latest
	@echo ""
	@echo "Pushed $(IMAGE_TAG) to DOCR. Nothing is deployed yet — the app spec"
	@echo "still pins its previous tag. Roll it out with:  make deploy"
	@echo ""
	@echo "Do NOT run 'doctl apps update --spec .do/app.yaml' against the live"
	@echo "app: that file carries REPLACE_ME placeholders and would overwrite"
	@echo "the three secrets. 'make deploy' patches the live spec instead."

# ── Deployment ───────────────────────────────────────────────────────────
# scripts/deploy.sh builds, pushes, and repoints the live App Platform spec
# in one step. Pass extra flags through ARGS:
#
#   make deploy-api ARGS=--yes
#   make deploy-web ARGS="--tag main-bacf8a4"     # rollback, no rebuild
#   make deploy     ARGS=--dry-run

ARGS ?=

deploy: ## Build, push, and roll out all three components (one rollout).
	./scripts/deploy.sh all $(ARGS)

deploy-api: ## Build, push, and roll out the API only.
	./scripts/deploy.sh api $(ARGS)

deploy-web: ## Build, push, and roll out the frontend only.
	./scripts/deploy.sh web $(ARGS)

deploy-worker: ## Build, push, and roll out the ML worker only.
	./scripts/deploy.sh worker $(ARGS)

deploy-status: ## Show the tags the live app is running and its last deployments.
	@./scripts/deploy-status.sh

# Registry retention. Dry run unless ARGS carries --apply; live tags and
# `latest` are protected at any --keep value.
#
#   make registry-prune                            # report only, keep 3
#   make registry-prune ARGS="--apply --gc"        # prune to 3 and reclaim
#   make registry-prune ARGS="--keep 1 --apply --gc"
registry-prune: ## Keep the last 3 versions per DOCR repo (dry run by default).
	@./scripts/registry-prune.sh $(ARGS)

deploy-spec:  ## Validate the committed App Platform spec (create-time only).
	doctl apps spec validate .do/app.yaml

# ── Housekeeping ─────────────────────────────────────────────────────────

clean:  ## Remove build artefacts.
	rm -rf apps/web/dist apps/web/node_modules/.cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
