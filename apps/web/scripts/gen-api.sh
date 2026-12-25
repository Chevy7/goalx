#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/../../.." && pwd -P)"

cd -- "$REPO_ROOT"
# Input/output paths come from the `apis.goalx@v1` entry in redocly.yaml.
# Bridge openapi-typescript@7.13.0 to `@typescript/typescript6` while the repo runs TS 7 (`tsgo`).
exec node --import ./tooling/contracts/openapi-typescript-compat-loader.mjs ./node_modules/openapi-typescript/bin/cli.js "$@"
