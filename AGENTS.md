# AGENTS.md

Guidance for coding agents working in this repository.

## Project

**goalx** — FastAPI backend + React web monorepo under `Chevy7`
(remote: `git@github.com:Chevy7/goalx.git`), MIT licensed. Organized into
domain packages under `apps/backend/src/goalx_backend/` (see ADR-0008).

## Layout

- `apps/backend/` — Python package `goalx_backend` (root `pyproject.toml`,
  `hatchling` src layout) with domain packages `data/` (`data/ingest/`),
  `modelling/`, `evaluation/`, `betting/`, `cli/` (13-module flat subpackage),
  plus `api/`, `main.py`, `schedules.py`, `storage_*.py`. Each domain package
  owns its tables' SQL — no raw SQL outside the owning package (ADR-0008),
  enforced by `tach check`.
- `apps/web/` — `@goalx/web` React 19 app (Node 24 + pnpm 10 workspace member,
  `onlyBuiltDependencies: []`, strict FSD via `dependency-cruiser`).
- `contracts/openapi/v1.json` — reviewed OpenAPI contract, single source of truth.
- `tooling/agent_harness/` — lean stdlib-only harness (`policy`, `impact_scope`,
  `lease`, `validate`, `runner`).
- `tooling/contracts/` — `openapi-typescript` TS 6 compatibility loader under `tsgo`.
- `tooling/quality/` — frontend architecture and OKLCH token gates.
- `.agents/skills/` — domain skills (`goalx-pit-salestop`, `goalx-contract-pipeline`,
  `goalx-corpus-identity`).
- `docs/` — authoritative docs indexed by [`docs/README.md`](docs/README.md).

## Commands

All development goes through go-task (`brew install go-task`):

- `task bootstrap` — `uv sync` + `pnpm install --frozen-lockfile` + Playwright chromium + pre-commit hooks
- `task check` — full local gate (harness + backend + web + contract + build + e2e)
- `task harness-validate` / `task harness-test` — knowledge policy, skills, links/anchors, LOC cap
- `task check-changed` / `task verify-push` — scoped changed-file check / fail-closed push gate
- `task fmt` / `task fmt-check` / `task lint` — ruff format + ruff lint + `tach check`
- `task type` — Astral `ty` strict check (`src` + `tests`)
- `task test` (coverage gate ≥90%) / `task test-fast` — backend pytest
- `task web-lint` / `task web-type` (`tsgo`) / `task web-arch` / `task web-coverage` / `task web-build` / `task web-e2e` — web
- `task contract-export` / `task contract-codegen` / `task check-contract` — OpenAPI contract pipeline
- `task server` — single-process `Granian --workers 1` with embedded `APScheduler 3.11`

## Conventions

- Python: ruff strict + Astral `ty` (`pyproject.toml` + `ty.tests.toml`); `tach.toml`
  enforces module boundaries. Line length 88, double quotes.
- TypeScript/Biome: tabs, width 120, double quotes, semicolons; `noExplicitAny`
  is an error; `src/api/generated/**` is lint-exempt. Type-checking uses TypeScript 7 (`tsgo`).
- shadcn/ui (Base UI): copy-in source under `apps/web/src/components/ui/**`;
  run `pnpm --dir apps/web run lint:fix` after every `shadcn add` and inspect the diff.
- Commits: Conventional Commits, enforced by commit-msg hook; `main` is protected
  by `no-commit-to-branch`.
- Agent commit protocol: `git add` intended files explicitly and confirm
  `git status` shows no unrelated WIP before committing; after committing,
  verify landing with `git log --oneline -1`.
- API changes flow contract-first: FastAPI → `task contract-export` → review
  `contracts/openapi/v1.json` → `task contract-codegen` → commit both together.
- Never run bare `pnpm run test` (Vitest watch mode hangs); use `task web-test`
  or `task web-coverage`.

## Gotchas

- `uv` is version-pinned (`required-version` in `pyproject.toml`) and Python is
  uv-managed (`only-managed`); use `task python-install`, never `pip`.
- Don't re-add `orjson`/`ORJSONResponse` (deprecated in FastAPI 0.13x). Direct
  pydantic-core serialization is ~15× faster on typed responses.
- Frontend uses `Node 24 + pnpm 10` with strict isolated linking and
  `onlyBuiltDependencies: []`. Same-origin `/api` routing only — never add
  `VITE_API_BASE_URL`.
- `openapi-typescript@7.13.0` runs via `tooling/contracts/openapi-typescript-compat-loader.mjs`
  (`@typescript/typescript6@6.0.2`) while the repo type-checks with `typescript@7.0.2` (`tsgo`).
- Scheduler is embedded single-process `APScheduler 3.11` inside `Granian --workers 1`
  (`D-5`); Prefect has been fully removed.
- Storage uses the five-domain Schema `v2` layout (`D-6`, `PRAGMA user_version = 2`):
  `workstation.sqlite` (RPO=0, integer-cent `*_cents` ledger), `reference.sqlite`
  (RPO=0, includes `venues`), `catalog.sqlite` (rebuildable), `lake/` (immutable
  Bronze/Parquet/raw with monthly `srct`/`jc` shards and `Polars` historical Silver
  compaction), `runtime/` (transient locks & `serve.lock`). Never touch live
  `~/goalx-data` or `data/goalx.db` in dev/tests.
- Branching: **PR always targets `base=main`** (`pr-base-guard` enforces this).
  Ruleset `goalx-main` requires both `CI gate` and `Deep CI gate` plus `base-must-be-main`.
- Python's `sqlite3` default opens a write transaction at the first DML statement
  and holds the lock until `commit()`. Never run slow work (model inference, network)
  inside an open write transaction.
- `.gitignore` covers Python/Node/coverage artifacts and `.scratch/` (working memory only).
  Never commit `.scratch/`.

## Anti-overengineering red lines (7 rules)

1. Freeze plural active SQLite table names (`fixtures`, `bets`, `bet_legs`, etc.) and existing OpenAPI DTO suffixes — no churn renames.
2. Keep DuckDB + `Polars` coexistence: use `Polars` for Silver compaction and columnar exports; never rewrite working DuckDB query modules.
3. Zero external databases, caches, or message brokers (no PostgreSQL, ClickHouse, Redis, Kafka, Celery).
4. Zero heavy IoC/DI containers (no `dishka` or single-impl `Port` boilerplate); decompose monoliths into flat, cohesive modules.
5. Keep the fixed `4+1` workstation, ECharts 6, and `useSyncExternalStore`; no Redux, AG-Grid, or free-form docking layout engines.
6. Stay within `<= $50/mo` data budget and the offline physical sports-lottery shop receipt boundary (no automated real-money wagering).
7. Never touch sealed holdout `G3` or live `Bankroll` during dev/calibration; keep `tooling/agent_harness` stdlib-only and `<= 5000` LOC.

## Agent skills

- Domain skills live under `.agents/skills/` (registered in `.agents/skills/registry.toml`):
  `goalx-pit-salestop`, `goalx-contract-pipeline`, `goalx-corpus-identity`.
- Issue tracker: `.scratch/<feature-slug>/`, see [docs/agents/issue-tracker.md](docs/agents/issue-tracker.md).
- Triage labels: [docs/agents/triage-labels.md](docs/agents/triage-labels.md).
- Domain docs: single-context `CONTEXT.md` + `docs/adr/`, see [docs/agents/domain.md](docs/agents/domain.md).
