---
name: goalx-contract-pipeline
description: Use for GoalX API changes, OpenAPI schema export, Redocly strict linting, TypeScript 7 (tsgo) codegen compatibility via @typescript/typescript6, FSD boundary rules, and zero-drift contract checks.
---

# GoalX Contract Pipeline & FSD Boundaries

`contracts/openapi/v1.json` is the single source of truth shared between FastAPI (`goalx_backend`) and React (`@goalx/web`). Every API change flows contract-first with zero committed drift.

## Authoritative references

- Architecture overview: [ARCHITECTURE.md](../../../docs/ARCHITECTURE.md)
- Product & Design specs: [PRODUCT.md](../../../apps/web/PRODUCT.md) · [DESIGN.md](../../../apps/web/DESIGN.md)
- Repository rules: [AGENTS.md](../../../AGENTS.md)

## Required contract-first workflow

1. Edit the FastAPI route and typed Pydantic response/request models under `apps/backend/src/goalx_backend/api/`.
2. Export the reviewed OpenAPI spec: `task contract-export`.
3. Validate with Redocly strict lint: `task contract-lint`.
4. Regenerate Web TypeScript types: `task contract-codegen`.
   - `apps/web/scripts/gen-api.sh` runs `openapi-typescript@7.13.0` through `tooling/contracts/openapi-typescript-compat-loader.mjs`, which bridges `specifier === "typescript"` to `@typescript/typescript6@6.0.2` while the repository type-checks with TypeScript 7 (`tsgo`).
5. Run the full gate: `task check-contract` (export + lint + codegen + conformance pytest + `git diff --exit-code`).
6. Commit `contracts/openapi/v1.json`, `apps/web/src/api/generated/schema.d.ts`, backend changes, and web changes together.

## Frontend FSD & transport rules

- Package manager is **Node 24 + pnpm 10** (`onlyBuiltDependencies: []`); never add `bun.lock`, `package-lock.json`, or `yarn.lock`.
- Production API routing stays **same-origin** (no `VITE_API_BASE_URL`).
- Layering is enforced by `apps/web/dependency-cruiser.config.mjs` and `tooling/quality/frontend_gates.mjs`:
  - `src/lib/` stays pure (no imports from `components`, `features`, `workflows`, or `pages`).
  - `src/components/` stays presentational (no `@tanstack/react-query`).
  - Pages and router import features only through `src/features/<name>/index.ts` barrels; feature barrels must not re-export raw wire DTOs or `export *`.
  - Direct `fetch` / `openapi-fetch` / generated schema imports stay inside `src/api/` and test scaffolding.
- All raw color primitives live exclusively in `apps/web/src/styles/design-tokens/*.css` (except `src/lib/oklch.ts`, which bridges `oklch()` → `rgb()` for ZRender 6.1).
- Production bundle budgets are enforced by `apps/web/scripts/check-build-budget.mjs` (`initial JS gzip ≤ 300 KiB`, `largest raw chunk ≤ 500 KiB`).

## Verification

- Run `task check-contract && task check-web && task web-build`.
- Remember: never run bare `pnpm run test` (Vitest watch mode hangs); always use `task web-test` or `task web-coverage`.
