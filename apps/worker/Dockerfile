# Smart Vanga Reader — ML worker image.
#
# Build context is the REPO ROOT (needs src/, apps/api, apps/worker):
#
#     docker build -f apps/worker/Dockerfile -t svr-worker .
#
# The one thing in here that really matters is the torch install. PyPI's
# default `torch` wheel bundles the CUDA runtime and weighs several GB —
# on a deployment that is CPU-only by design (CLAUDE.md invariant 4) that
# is pure image bloat and slow cold starts. Installing from PyTorch's
# CPU index first pins the CPU build; the [detect] extra afterwards then
# sees torch already satisfied and leaves it alone.

FROM python:3.12-slim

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

# CPU-only torch, before anything that would otherwise pull the CUDA build.
RUN pip install --no-cache-dir \
      --index-url https://download.pytorch.org/whl/cpu \
      torch torchvision

# LICENSE is required: pyproject declares license = { file = "LICENSE" },
# so hatchling fails metadata generation without it.
COPY pyproject.toml README.md LICENSE ./
COPY apps/api/pyproject.toml apps/api/
COPY apps/worker/pyproject.toml apps/worker/
COPY src/ src/
COPY apps/api/svr_api/ apps/api/svr_api/
COPY apps/worker/svr_worker/ apps/worker/svr_worker/

# `.[detect]` finds torch/torchvision already present and keeps the CPU
# builds. svr-api comes along for the shared schemas + storage.
RUN pip install --no-cache-dir '.[detect]' ./apps/api ./apps/worker

# HF_HOME keeps the hub cache (magi_v2's weights) on a predictable path.
# Note it is inside the container: App Platform disks are ephemeral, so
# this is a per-instance cache, not persistence.
ENV HF_HOME=/app/data/hf

# Every writable path is created *in the image* and chowned. This is not
# just tidiness: a named volume mounted over a path that doesn't exist in
# the image is created root-owned, and a non-root process then cannot
# write to its own cache directory.
RUN useradd --create-home --uid 10001 svr \
    && mkdir -p /app/data/models /app/data/scratch /app/data/hf \
    && chown -R svr:svr /app/data
USER svr

# No ingress: App Platform Worker components have no HTTP port. The
# worker reaches the API, never the other way round.
CMD ["python", "-m", "svr_worker.main"]
