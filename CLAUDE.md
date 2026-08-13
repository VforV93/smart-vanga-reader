# smart-vanga-reader

Smart online manga reader: parse pages into panels + text regions, render intelligently.
Three parts: the `svr` Python library (`src/svr`), a FastAPI service (`apps/api`, package
`svr_api`), and a React webapp (`apps/web`) that embeds a vanilla-JS reader
(`apps/web/public/reader/`, no build step — also served standalone by `svr-reader serve`).

## Commands

```bash
make dev                                        # api (:8000) + web (:5173, proxies to api)
.venv/bin/python -m pytest tests -q             # svr suite (~89 tests, torch-free, fast)
.venv/bin/python -m pytest apps/api/tests -q    # API suite (~40 tests)
make codegen                                    # OpenAPI dump → apps/web TS types
cd apps/web && npm run build                    # tsc -b + vite build (the FE's only gate)
git diff --name-only main...HEAD -- '*.py' | xargs .venv/bin/ruff check   # lint changed files
```

- The two pytest suites can NEVER run in one invocation — both `tests/__init__.py` files
  make two packages named `tests` and collection collides. Always run them separately.
- Ruff is configured in pyproject.toml but `main` carries pre-existing violations — lint
  only the files you touched.
- Frontend package manager is **npm** (`package-lock.json` is committed).

## Architecture invariants

1. **`svr.core` is torch-free** (schema, order, geometry, paths). CI installs with no
   extras and imports it. Device/dtype helpers live in `svr.detect.device` for this reason.
2. **Heavy imports (torch/transformers/peft) are lazy** — inside function bodies or CLI
   subcommand branches (see `svr/detect/cli.py`, `svr_api/main.py::_build_predictor`).
3. Detectors implement the `Predictor` Protocol (`src/svr/detect/base.py`); prediction
   serialization goes only through `svr/detect/io.py`; the training-time eval hook
   (`svr/eval/detection_eval.py`) never imports a detector.
4. **Deployment target is CPU.** `magi_v2` is the API default, `magi_v2_ultra` the richer
   CPU-fast option, `magi_v3` offline-only (autoregressive decode too slow for reads).
5. **`svr.core.order` and `svr.eval.*` move CI metrics.** `.github/workflows/eval.yml`
   enforces regression floors against committed prediction sets in `data/predictions/`.
   If you touch these modules (or those committed predictions), run `svr-eval` locally and
   report metric deltas.
6. **Wire-contract chain:** `svr_api/schemas.py` → `make codegen` →
   `apps/web/src/types/api.generated.ts` (never hand-edit) → hand-written re-exports in
   `apps/web/src/types/api.ts` (needs manual update when schemas are added). Config changes
   touch `svr_api/config.py` + `apps/api/.env.example` + usually codegen.
   `apps/api/openapi.json` is gitignored — always regenerate.
7. No `Path(__file__).parents[N]` chains — use `svr.core.paths` or an `SVR_` env var.
8. The design doc is `docs/webapp-architecture.md`; API code cites its § numbers inline.

## Style rules

- Don't add features, refactor, or introduce abstractions beyond what the task requires.
  No "optional for older callers" kwargs, no back-compat shims, no try/except around
  in-repo imports — design for the callers that exist.
- No cross-module private imports (`from svr.foo import _bar` outside svr.foo). Promote to
  a public name or extract a shared module (`svr.core.*` if torch-free, else `svr.detect.*`).
- Conventional commits: `feat(detect):`, `fix(api):`, `feat(web):`, `refactor(finetune):`.
- New public surface needs tests before PR. Frontend has no test/lint infra — verify in
  the browser or state plainly that you didn't.

## Agent team (`.claude/agents/`)

- `architect` — read-only design reasoning before non-trivial work; returns a
  recommendation + implementation sketch.
- `be-expert` / `fe-expert` — implementation workers for Python (svr + api) and apps/web.
- `tester` — writes/audits tests; diagnoses failures and routes production fixes back.
- `cleanup-check` — read-only branch hygiene audit before PR; findings carry
  `[BE]`/`[FE]`/`[TEST]` owner tags for dispatch to the workers.

## Never

- Run training jobs, large downloads, or touch in-flight training branches as verification.
- Run the two pytest suites together, hand-edit `api.generated.ts`, or add a second
  lockfile/package manager to apps/web.
