# Smart Vanga Reader — API image.
#
# Build context is the REPO ROOT, not this directory: the API depends on
# the `svr` library in src/, so both have to be in the context.
#
#     docker build -f apps/api/Dockerfile -t svr-api .
#
# Deliberately installs `smart-vanga-reader` with **no extras**, which is
# what keeps torch out of this image (CLAUDE.md invariant 2). Inference
# lives in apps/worker. Expect a few hundred MB here, not gigabytes — and
# a redeploy of the API that never touches the ML environment.

FROM python:3.12-slim

# - PYTHONUNBUFFERED so structlog's JSON lines reach the platform log
#   collector immediately rather than sitting in a pipe buffer.
# - PIP_NO_CACHE_DIR because the wheel cache is dead weight in a layer.
# SVR_REPO_ROOT anchors relative SVR_* paths. Without it, svr.core.paths
# infers the root from the package location — correct for a checkout,
# but in site-packages it resolves to the Python prefix and a relative
# `data` becomes /usr/local/lib/python3.12/data.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    SVR_REPO_ROOT=/app

WORKDIR /app

# Dependency metadata first, so a source-only change reuses the install
# layer instead of re-resolving every dependency.
# LICENSE is required: pyproject declares license = { file = "LICENSE" },
# so hatchling fails metadata generation without it.
COPY pyproject.toml README.md LICENSE ./
COPY apps/api/pyproject.toml apps/api/
COPY src/ src/
COPY apps/api/svr_api/ apps/api/svr_api/

RUN pip install --no-cache-dir . ./apps/api

# App Platform injects $PORT and routes to it; 8080 is its default and the
# value the .do/app.yaml http_port declares.
ENV PORT=8080
EXPOSE 8080

# Non-root: this process needs no write access anywhere. Job artifacts go
# to Spaces, and the API keeps no scratch directory since the worker split.
RUN useradd --create-home --uid 10001 svr
USER svr

# One worker process on purpose. The job queue lives in this process's
# memory (svr_api/jobs/queue.py), so a second worker would own a second
# queue and workers would claim from whichever they happened to reach.
# Scaling past one instance is what a ValkeyQueue unlocks.
CMD ["sh", "-c", "uvicorn svr_api.main:app --host 0.0.0.0 --port ${PORT} --workers 1"]
